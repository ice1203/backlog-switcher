"""bswitch CLIエントリポイント（argparse）。

出力の分離（docs/design.md「シェル統合の仕組み」の厳守事項）:
  - 対話UIメッセージ・警告・エラー・list/statusの表示結果はすべてstderrへ。
  - stdoutには `switch`/`restore`/`release` のexport/unset行のみを出力する
    （シェル関数 `bswitch()` がこれを丸ごと `eval` するため、他の文字列が混じると壊れる）。
    期限内の付与がない `restore` も、unset行を出力してから exit 1 にする
    （シェル関数は終了コードに関係なく出力を eval する）。

マスターの認証（docs/adr の ADR-010 を置き換える ADR）:
  - Backlog API を呼ぶときだけ、キーチェーンに保存したマスターの OAuth のトークンを使う（`bswitch.auth.MasterAuth`）。
  - 定期実行の `enforce` だけはブラウザでの認可に進まず、トークンを更新できなければエラーにする。

環境変数の入出力分離（docs/design.md「環境変数設計」の厳守事項）:
  - bswitchが読む入力は `BSWITCH_CONFIG`（任意）のみ。
  - `BSWITCH_MCP_URL` は出力専用であり、bswitch自身は読まない。`BACKLOG_API_KEY` などは unset だけする。
"""

from __future__ import annotations

import argparse
import json
import sys

import httpx

from bswitch import shell, switcher, token_store, ui
from bswitch.api import BacklogApiError, BacklogClient
from bswitch.auth import AuthError, MasterAuth, file_lock, token_lock_path
from bswitch.config import Config, ConfigError, load_config
from bswitch.models import Profile, State
from bswitch.state import load_state, save_state
from bswitch.switcher import SwitcherError
from bswitch.token_store import TokenStoreError

#: cli層で一律に捕捉し「エラー: <message>」として終了するアプリケーションレベルの例外群。
#: いずれもトークン・シークレットの値を含まないことをそれぞれのモジュールで確認済み。
_APP_ERRORS: tuple[type[Exception], ...] = (
    ConfigError,
    AuthError,
    TokenStoreError,
    BacklogApiError,
    SwitcherError,
    ValueError,
)


def build_parser() -> argparse.ArgumentParser:
    """CLI引数パーサーを構築する。"""
    parser = argparse.ArgumentParser(
        prog="bswitch",
        description="Backlog権限スイッチャーCLI: 仮想ユーザーを必要な時だけ最小権限でプロジェクトへ参加させる",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    switch_parser = subparsers.add_parser("switch", help="仮想ユーザーを対象プロジェクトへ参加させる（排他動作）")
    switch_parser.add_argument(
        "profiles",
        nargs="*",
        help="プロファイル名（0個の場合はインタラクティブ選択UIを起動）",
    )
    switch_parser.add_argument(
        "--multi",
        action="store_true",
        help="インタラクティブ選択時にチェックボックス式の複数選択UIを使う",
    )
    switch_parser.add_argument(
        "--duration",
        default=None,
        metavar="DURATION",
        help="有効期限（例: 30s / 30m / 2h / 8h）。未指定時はconfigのdefault_durationを使用",
    )

    release_parser = subparsers.add_parser(
        "release", help="仮想ユーザーを除名する（既定はstate.jsonに記録された参加中プロジェクトのみ）"
    )
    release_parser.add_argument(
        "--all",
        action="store_true",
        help="config定義済みの全プロジェクトを走査して除名する（state.json消失時などの回復用）",
    )
    subparsers.add_parser("status", help="各プロファイルの参加状況・有効期限を表示する")
    subparsers.add_parser("list", help="configのプロファイル一覧を表示する")
    subparsers.add_parser("enforce", help="期限切れの付与だけを解除する（定期実行用。ブラウザでの認可はしない）")
    subparsers.add_parser("logout", help="キーチェーンに保存したマスターのトークンを削除する")

    subparsers.add_parser(
        "restore",
        aliases=["r"],
        help="付与中の権限に合わせた環境変数だけを現在のシェルにセットする（Backlog APIを呼ばない）",
    )

    subparsers.add_parser(
        "check",
        help="期限内の付与を JSON で出力する（hook・ステータスライン用。Backlog APIを呼ばない）",
    )

    shell_init_parser = subparsers.add_parser("shell-init", help="シェル統合用の関数定義を出力する")
    shell_init_parser.add_argument("shell", choices=list(shell.SUPPORTED_SHELLS), help="対象シェル（zshのみ対応）")

    return parser


def _handle_shell_init(shell_name: str) -> None:
    try:
        script = shell.shell_init(shell_name)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        sys.exit(1)
    # eval対象のためstdoutへ。
    print(script)


def _handle_list(config: Config) -> None:
    if not config.profiles:
        print("プロファイルが定義されていません", file=sys.stderr)
        return
    header = ("NAME", "PROJECT", "PERMISSION")
    rows = [(p.name, p.project, p.permission) for p in config.profiles.values()]
    widths = [max(len(row[i]) for row in [header, *rows]) for i in range(3)]
    print("  ".join(header[i].ljust(widths[i]) for i in range(3)), file=sys.stderr)
    print("  ".join("-" * widths[i] for i in range(3)), file=sys.stderr)
    for row in rows:
        print("  ".join(row[i].ljust(widths[i]) for i in range(3)), file=sys.stderr)


def _handle_check(state: State) -> None:
    """期限内の付与を JSON で stderr に出す（hook・ステータスラインが読む。キーの順は消費側との契約）。"""
    results = [
        {
            "profile": grant.profile,
            "project": grant.project,
            "permission": grant.permission,
            "expires_at": grant.expires_at,
        }
        for grant in switcher.active_grants(state)
    ]
    print(json.dumps(results, ensure_ascii=False), file=sys.stderr)


def _resolve_selected_profiles(args: argparse.Namespace, config: Config, all_profiles: list[Profile]) -> list[Profile]:
    if args.profiles:
        return [config.get_profile(name) for name in args.profiles]
    if args.multi:
        return ui.select_profiles_multi(all_profiles)
    return [ui.select_profile(all_profiles)]


def _print_export_lines(lines: list[str]) -> None:
    """export/unset行をstdoutへ出す。ターミナル直結（evalされない）ときは警告も出す。"""
    if sys.stdout.isatty():
        # シェル関数（`eval "$(command bswitch shell-init zsh)"`）経由ではなく、
        # ターミナルへ直接出力されている＝evalされない。
        print(
            "警告: シェル統合が設定されていないため、環境変数は現在のシェルにエクスポートされません。"
            '.zshrcに `eval "$(command bswitch shell-init zsh)"` を追記してください。',
            file=sys.stderr,
        )
    for line in lines:
        print(line)


def _handle_restore(config: Config) -> None:
    grants = switcher.active_grants(load_state(config.state_path))
    if not grants:
        # 期限切れの BSWITCH_MCP_URL などをシェルに残さないため、unset行を出してから失敗する。
        print(f"エラー: {switcher.NO_ACTIVE_GRANT_MESSAGE}", file=sys.stderr)
        _print_export_lines(shell.make_unset_lines())
        sys.exit(1)
    _print_export_lines(switcher.restore(config.default))


def _handle_switch(args: argparse.Namespace, config: Config, client: BacklogClient, state: State) -> None:
    all_profiles = list(config.profiles.values())
    selected = _resolve_selected_profiles(args, config, all_profiles)
    if not selected:
        # ui.py側で0件はexit(0)される想定だが、防御的にここでも扱う。
        sys.exit(0)

    lines, _permission = switcher.switch(
        selected,
        all_profiles,
        config.default,
        args.duration,
        client,
        state,
        save=lambda: save_state(config.state_path, state),
    )
    save_state(config.state_path, state)
    _print_export_lines(lines)


def _handle_release(args: argparse.Namespace, config: Config, client: BacklogClient, state: State) -> None:
    all_profiles = list(config.profiles.values())
    had_grants = bool(state.grants)
    lines = switcher.release(
        config.default,
        all_profiles,
        client,
        state,
        save=lambda: save_state(config.state_path, state),
        all_projects=args.all,
    )
    save_state(config.state_path, state)
    if args.all:
        print("config定義済みの全プロジェクトから仮想ユーザーを除名しました", file=sys.stderr)
    elif had_grants:
        print("state.jsonに記録された参加中プロジェクトから仮想ユーザーを除名しました", file=sys.stderr)
    else:
        print("参加中の付与記録はありません（環境変数のunsetのみ行います）", file=sys.stderr)
    for line in lines:
        print(line)


def _handle_status(config: Config, client: BacklogClient, state: State) -> None:
    all_profiles = list(config.profiles.values())
    text = switcher.get_status(all_profiles, config.default, client, state)
    # get_status()内でメール解決が起きた場合に備えキャッシュを永続化する。
    save_state(config.state_path, state)
    print(text, file=sys.stderr)


def main() -> None:
    """CLIエントリポイント（`pyproject.toml` の `project.scripts` から呼ばれる）。"""
    if len(sys.argv) == 1:
        sys.argv.append("switch")
    args = build_parser().parse_args()

    if args.command == "shell-init":
        _handle_shell_init(args.shell)
        return

    try:
        config = load_config()
    except ConfigError as exc:
        print(f"エラー: {exc}", file=sys.stderr)
        sys.exit(1)

    if args.command == "list":
        _handle_list(config)
        return

    if args.command == "check":
        state = load_state(config.state_path)
        _handle_check(state)
        return

    if args.command in ("restore", "r"):
        _handle_restore(config)
        return

    lock_path = token_lock_path(config.default.space)

    if args.command == "logout":
        try:
            # 更新中のほかのプロセスが、削除したトークンを保存し直さないよう、更新と同じロックの中で消す。
            with file_lock(lock_path):
                token_store.delete_tokens(config.default.space)
        except _APP_ERRORS as exc:
            print(f"エラー: {exc}", file=sys.stderr)
            sys.exit(1)
        print(f"{config.default.space} のマスターのトークンをキーチェーンから削除しました", file=sys.stderr)
        return

    state = load_state(config.state_path)
    # トークンは API を呼ぶときに初めて読む（期限切れの付与がない enforce などはトークンに触れない）。
    auth = MasterAuth(
        config.default,
        lock_path=lock_path,
        interactive=args.command != "enforce",
    )

    try:
        with BacklogClient(config.default.space, auth) as client:
            all_profiles = list(config.profiles.values())

            # 遅延強制: list/shell-init以外の全サブコマンド冒頭で期限切れGrantを解除する。
            removed = switcher.enforce_expired(
                config.default,
                all_profiles,
                client,
                state,
                save=lambda: save_state(config.state_path, state),
            )
            save_state(config.state_path, state)
            if removed:
                print(f"期限切れの付与を{removed}件解除しました", file=sys.stderr)

            if args.command == "switch":
                _handle_switch(args, config, client, state)
            elif args.command == "release":
                _handle_release(args, config, client, state)
            elif args.command == "status":
                _handle_status(config, client, state)
            elif args.command == "enforce":
                pass  # 遅延強制の呼び出しで既に処理済み。
    except _APP_ERRORS as exc:
        print(f"エラー: {exc}", file=sys.stderr)
        sys.exit(1)
    except httpx.HTTPError:
        # httpxの例外メッセージに通信の内容が含まれ得るため、
        # str(exc) を一切表示せず固定の安全なメッセージのみを出す。
        print("エラー: Backlogとの通信に失敗しました（ネットワーク接続を確認してください）", file=sys.stderr)
        sys.exit(1)
    except KeyboardInterrupt:
        print("中断しました", file=sys.stderr)
        sys.exit(130)


if __name__ == "__main__":
    main()
