"""tests/e2e 共通フィクスチャ。

「10. E2Eテスト仕様」および「禁止事項」に従う。特に以下を厳守する:

- **E2Eが操作してよいのは環境変数 `BSWITCH_E2E_SPACE` で指定したスペースの、
  環境変数 `BSWITCH_E2E_PROJECT` で指定したプロジェクトのみ**。それ以外のスペースへは一切アクセスしない。
- 環境変数 `BSWITCH_E2E=1` が未設定なら全テストをスキップする
  （テストモジュール側で `pytest.mark.skipif` を使う。加えてこのファイルの各フィクスチャでも
  防御的に同じチェックを行い、将来追加されるテストファイルが誤ってフラグを見落としても
  実APIを呼ばないようにする）。
- 対象スペース・writer/readerのメールアドレス・bswitch 用の開発アプリの 1Password の参照は環境変数
  （`BSWITCH_E2E_SPACE` / `BSWITCH_E2E_PROJECT` / `BSWITCH_E2E_WRITER_EMAIL` / `BSWITCH_E2E_READER_EMAIL` /
  `BSWITCH_E2E_OAUTH_CLIENT_ID_REF` / `BSWITCH_E2E_OAUTH_CLIENT_SECRET_REF`、
  いずれもデフォルトなし・必須）から取得する。実スペース名・実プロジェクト名・実メールアドレスをコードに
  ハードコードしないため。未設定時は `pytest.fail` で即座に停止する。
- マスターのトークンは、bswitch 本体と同じくキーチェーンから読む。実行前に、対象スペースの config で
  `bswitch status` を実行してブラウザでマスターの認可をしておく（E2E はブラウザを開かない）。
- 対象スペースが `BSWITCH_E2E_SPACE` の値と一致しなければ **即失敗**（スキップではなく
  `pytest.fail`）させる。
- トークン・シークレットはログ・ファイル・テストコードに一切書き出さない。
- テスト用configは環境変数から組み立てた内容を毎回 `$TMPDIR/bswitch-e2e-config` に書き出して使う。
"""

from __future__ import annotations

import os
import tempfile
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from bswitch.api import BacklogClient
from bswitch.auth import MasterAuth, token_lock_path
from bswitch.config import Config, load_config

#: E2Eが操作してよい唯一のプロジェクトのキーを渡す環境変数。
ENV_E2E_PROJECT = "BSWITCH_E2E_PROJECT"


def e2e_enabled() -> bool:
    """`BSWITCH_E2E=1` が明示的にセットされているかどうか。"""
    return os.environ.get("BSWITCH_E2E") == "1"


def _tmpdir() -> Path:
    return Path(os.environ.get("TMPDIR") or tempfile.gettempdir())


def _guard_e2e_enabled() -> None:
    """個々のフィクスチャからも呼べる防御的ガード（多重防御）。"""
    if not e2e_enabled():
        pytest.skip("BSWITCH_E2E=1 が設定されていないためE2Eテストをスキップします")


def _required_env(name: str) -> str:
    """必須環境変数を読む。未設定なら pytest.fail する（E2E実行の前提条件エラー）。"""
    value = os.environ.get(name)
    if not value:
        pytest.fail(
            f"環境変数 '{name}' が設定されていません（E2Eの前提条件）。"
            "BSWITCH_E2E_SPACE / BSWITCH_E2E_PROJECT / BSWITCH_E2E_WRITER_EMAIL / BSWITCH_E2E_READER_EMAIL / "
            "BSWITCH_E2E_OAUTH_CLIENT_ID_REF / BSWITCH_E2E_OAUTH_CLIENT_SECRET_REF を"
            "すべて設定してから実行してください。",
            pytrace=False,
        )
    return value


def allowed_project() -> str:
    """E2Eが操作してよい唯一のプロジェクトのキー（`BSWITCH_E2E_PROJECT`、デフォルトなし・必須）。"""
    return _required_env(ENV_E2E_PROJECT)


def _build_e2e_config_content(space: str, writer_email: str, reader_email: str) -> str:
    """E2Eテスト用configの内容を組み立てる。

    space・プロジェクト・writer_user・reader_user・開発アプリの参照は環境変数から注入する
    （実スペース名・実プロジェクト名・実メールアドレスをコードにハードコードしないため）。
    """
    client_id_ref = _required_env("BSWITCH_E2E_OAUTH_CLIENT_ID_REF")
    client_secret_ref = _required_env("BSWITCH_E2E_OAUTH_CLIENT_SECRET_REF")
    project = allowed_project()
    return f"""\
[default]
space = {space}
writer_user = {writer_email}
reader_user = {reader_email}
oauth_client_id_ref = {client_id_ref}
oauth_client_secret_ref = {client_secret_ref}

[profile test-read]
project = {project}
permission = read

[profile test-write]
project = {project}
permission = write

[profile test-admin]
project = {project}
permission = admin
"""


@pytest.fixture(scope="session")
def e2e_space() -> str:
    """E2Eの対象スペースホスト名（`BSWITCH_E2E_SPACE`、デフォルトなし・必須）。"""
    _guard_e2e_enabled()
    return _required_env("BSWITCH_E2E_SPACE")


@pytest.fixture(scope="session")
def e2e_writer_email() -> str:
    """writer仮想ユーザーのメールアドレス（`BSWITCH_E2E_WRITER_EMAIL`、デフォルトなし・必須）。"""
    _guard_e2e_enabled()
    return _required_env("BSWITCH_E2E_WRITER_EMAIL")


@pytest.fixture(scope="session")
def e2e_reader_email() -> str:
    """reader仮想ユーザーのメールアドレス（`BSWITCH_E2E_READER_EMAIL`、デフォルトなし・必須）。"""
    _guard_e2e_enabled()
    return _required_env("BSWITCH_E2E_READER_EMAIL")


@pytest.fixture(scope="session")
def e2e_config_path(e2e_space: str, e2e_writer_email: str, e2e_reader_email: str) -> Path:
    """テスト用configファイルを `$TMPDIR/bswitch-e2e-config` に生成する。

    実行のたびに内容を上書きするため、前回実行の残骸に影響されない。
    """
    path = _tmpdir() / "bswitch-e2e-config"
    path.write_text(_build_e2e_config_content(e2e_space, e2e_writer_email, e2e_reader_email), encoding="utf-8")
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return path


@pytest.fixture(scope="session")
def e2e_config(e2e_config_path: Path, e2e_space: str) -> Config:
    """テスト用configを読み込み、対象スペース・対象プロジェクトの安全チェックを行う。

    - space が `e2e_space`（`BSWITCH_E2E_SPACE`）と一致しなければ即失敗（`pytest.fail`）させる。
    - 定義済み全プロファイルの project が `BSWITCH_E2E_PROJECT` 以外を指していないか確認する
      （config定義外のプロジェクトを誤って操作しないための安全装置）。
    """
    _guard_e2e_enabled()
    config = load_config(e2e_config_path)

    if config.default.space != e2e_space:
        pytest.fail(
            f"E2Eの対象スペースが '{e2e_space}' ではありません（実際: '{config.default.space}'）。"
            "意図しないスペースへの誤操作を防ぐためテストを拒否します。",
            pytrace=False,
        )
    for profile in config.profiles.values():
        if profile.project != allowed_project():
            pytest.fail(
                f"E2Eが操作してよいのは '{allowed_project()}' のみです"
                f"（プロファイル '{profile.name}' が '{profile.project}' を参照しています）。",
                pytrace=False,
            )
    return config


def _master_auth(config: Config) -> MasterAuth:
    """キーチェーンのマスターのトークンを使う認証（E2E はブラウザを開かない）。"""
    return MasterAuth(config.default, lock_path=token_lock_path(config.default.space), interactive=False)


@pytest.fixture(scope="session")
def master_client(e2e_config: Config) -> Iterator[BacklogClient]:
    """マスターのトークンで呼び出す BacklogClient（`BSWITCH_E2E_SPACE` で指定したスペース専用）。

    `BacklogClient` / `MasterAuth` の repr はトークンを含めないため、
    このフィクスチャ自体はテスト関数の引数として直接requestしてよい。
    """
    with BacklogClient(e2e_config.default.space, _master_auth(e2e_config)) as client:
        yield client


@pytest.fixture(autouse=True)
def _pace_requests() -> Iterator[None]:
    """対象スペースのレート制限に配慮し、テスト間隔を空ける。

    8ステップを無間隔で連続実行すると `HTTP 429 Too Many Requests` を受け、
    `release` のexclusive-remove（エラーを無視する設計）が見かけ上成功して
    後片付け漏れを起こすおそれがあるための対策。
    """
    yield
    if e2e_enabled():
        time.sleep(2.0)


@pytest.fixture(scope="session", autouse=True)
def _cleanup_after_session(e2e_config_path: Path, e2e_space: str) -> Iterator[None]:
    """セッション終了時、テスト内容にかかわらず必ず対象プロジェクトから両仮想ユーザーを除名する後片付け。

    テスト途中で失敗しても後片付けが漏れないようにするための安全網
    （「E2E終了後、テストプロジェクトから仮想ユーザーが除名されている」ことを保証する）。
    E2E無効時・configが `BSWITCH_E2E_SPACE` 以外を指す異常時は何もしない。
    """
    yield
    if not e2e_enabled():
        return
    try:
        config = load_config(e2e_config_path)
    except Exception:
        return
    if config.default.space != e2e_space:
        return

    from bswitch import switcher
    from bswitch.state import load_state, save_state

    all_profiles = list(config.profiles.values())
    state = load_state(config.state_path)
    try:
        with BacklogClient(config.default.space, _master_auth(config)) as client:
            switcher.release(config.default, all_profiles, client, state)
    except Exception:
        # 後片付け自体の失敗はテスト結果に影響させない（best-effort）。
        return
    save_state(config.state_path, state)
