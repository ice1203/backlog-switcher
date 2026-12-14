"""cli.py の単体テスト。

BacklogClientは `cli.BacklogClient` をFakeBacklogClientへ差し替えて実HTTP通信を回避する。
"""

from __future__ import annotations

import json
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from bswitch import auth, cli
from bswitch.models import Grant, State
from bswitch.state import load_state, save_state

from .conftest import FakeBacklogClient, LockedKeyring

MASTER_KEY_ENV = "BSWITCH_MASTER_API_KEY"
MCP_URL_LINE = "export BSWITCH_MCP_URL=http://localhost:3333/mcp"
SWITCH_LINES = ["unset BACKLOG_API_KEY", MCP_URL_LINE]
UNSET_LINE = "unset BACKLOG_API_KEY BACKLOG_SPACE BACKLOG_DOMAIN BACKLOG_PROJECT BSWITCH_MCP_URL"

CONFIG_INI = """\
[default]
space = test-space.backlog.com
writer_user = 200
reader_user = 100

[profile test-read]
project = MY_PROJECT
permission = read

[profile test-write]
project = MY_PROJECT
permission = write
"""


@pytest.fixture
def config_path(tmp_path: Path) -> Path:
    path = tmp_path / "config"
    path.write_text(CONFIG_INI, encoding="utf-8")
    return path


@pytest.fixture(autouse=True)
def _common_env(monkeypatch: pytest.MonkeyPatch, config_path: Path) -> None:
    monkeypatch.setenv("BSWITCH_CONFIG", str(config_path))
    # bswitch は BSWITCH_MASTER_API_KEY を読まない。設定されていない環境で動くことを前提にする。
    monkeypatch.delenv(MASTER_KEY_ENV, raising=False)
    # トークンのロックファイルを実際の ~/.config に作らない。
    monkeypatch.setattr(auth, "TOKEN_LOCK_DIR", config_path.parent / "locks")


class RecordingAuth:
    """cli.MasterAuth の代わり。作られたときの引数と、トークンが読まれた回数を記録する。"""

    instances: list[RecordingAuth] = []

    def __init__(self, config: object, *, lock_path: Path, interactive: bool, error: Exception | None = None) -> None:
        self.lock_path = lock_path
        self.interactive = interactive
        self.error = error
        self.token_reads = 0
        RecordingAuth.instances.append(self)

    def access_token(self) -> str:
        self.token_reads += 1
        if self.error is not None:
            raise self.error
        return "token-should-not-leak"

    def renew(self, rejected_token: str) -> str:
        return self.access_token()


@pytest.fixture
def recording_auth(monkeypatch: pytest.MonkeyPatch) -> type[RecordingAuth]:
    RecordingAuth.instances = []
    monkeypatch.setattr(cli, "MasterAuth", RecordingAuth)
    return RecordingAuth


def test_invalid_config_exits_1_with_error_message(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], config_path: Path
) -> None:
    """config の誤り (ConfigError) は、トレースバックではなく「エラー: <メッセージ>」で exit 1 にする。"""
    config_path.write_text(
        CONFIG_INI.replace("reader_user = 100\n", "reader_user = 100\nwriter_api_key_ref = op://v/i/f\n"),
        encoding="utf-8",
    )
    monkeypatch.setattr(sys, "argv", ["bswitch", "list"])

    with pytest.raises(SystemExit) as excinfo:
        cli.main()

    assert excinfo.value.code == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.startswith("エラー: ")
    assert "writer_api_key_ref の行を削除してください" in captured.err


def test_bswitch_does_not_read_backlog_api_key(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """switch後の同一シェルでBACKLOG_API_KEYが残っていても、bswitchの動作は変化しない。"""

    monkeypatch.delenv("BACKLOG_API_KEY", raising=False)
    monkeypatch.setattr(sys, "argv", ["bswitch", "list"])
    cli.main()
    first_output = capsys.readouterr()

    monkeypatch.setenv("BACKLOG_API_KEY", "leftover-from-previous-switch")
    monkeypatch.setattr(sys, "argv", ["bswitch", "list"])
    cli.main()
    second_output = capsys.readouterr()

    assert first_output.err == second_output.err
    assert first_output.out == second_output.out


def test_list_shows_profiles(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr(sys, "argv", ["bswitch", "list"])

    cli.main()

    captured = capsys.readouterr()
    assert "test-read" in captured.err
    assert "MY_PROJECT" in captured.err
    assert "read" in captured.err
    # eval対象のstdoutには何も出ないこと。
    assert captured.out == ""


def test_shell_init_does_not_require_master_key(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv(MASTER_KEY_ENV, raising=False)
    monkeypatch.setattr(sys, "argv", ["bswitch", "shell-init", "zsh"])

    cli.main()  # 例外なく完了すること

    captured = capsys.readouterr()
    assert "bswitch()" in captured.out


def test_bare_bswitch_defaults_to_switch(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    """引数なしの `bswitch` は `bswitch switch`（対話選択モード）として動作する。"""
    fake = FakeBacklogClient()
    monkeypatch.setattr(cli, "BacklogClient", lambda *_a, **_kw: fake)
    monkeypatch.setattr(sys, "argv", ["bswitch"])

    monkeypatch.setattr(cli.ui, "select_profile", lambda profiles, **_kw: profiles[0])

    cli.main()

    captured = capsys.readouterr()
    assert MCP_URL_LINE in captured.out


def test_switch_end_to_end_with_fake_client(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    fake = FakeBacklogClient()
    monkeypatch.setattr(cli, "BacklogClient", lambda *_a, **_kw: fake)
    monkeypatch.setattr(sys, "argv", ["bswitch", "switch", "test-read"])

    cli.main()

    captured = capsys.readouterr()
    assert "export BACKLOG_API_KEY" not in captured.out
    assert "unset BACKLOG_API_KEY" in captured.out
    assert captured.out.splitlines() == SWITCH_LINES
    assert 100 in fake.members.get("MY_PROJECT", set())


def test_switch_prints_values_unmasked_with_warning_when_stdout_is_a_tty(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """テストケース16: ターミナルに直接出力するときは、警告を出し、値を伏せずに出力する。"""
    fake = FakeBacklogClient()
    monkeypatch.setattr(cli, "BacklogClient", lambda *_a, **_kw: fake)
    monkeypatch.setattr(sys, "argv", ["bswitch", "switch", "test-read"])
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)

    cli.main()

    captured = capsys.readouterr()
    assert captured.out.splitlines() == SWITCH_LINES
    assert "********" not in captured.out
    assert "シェル統合" in captured.err


def test_switch_does_not_warn_when_stdout_is_not_a_tty(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """シェル関数の eval 経由（stdout が tty 以外）では警告を出さない。"""
    fake = FakeBacklogClient()
    monkeypatch.setattr(cli, "BacklogClient", lambda *_a, **_kw: fake)
    monkeypatch.setattr(sys, "argv", ["bswitch", "switch", "test-read"])
    monkeypatch.setattr(sys.stdout, "isatty", lambda: False)

    cli.main()

    captured = capsys.readouterr()
    assert MCP_URL_LINE in captured.out
    assert "シェル統合" not in captured.err


def test_release_end_to_end_with_fake_client(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], config_path: Path
) -> None:
    """既定のreleaseはstate.jsonに記録された参加中プロジェクトから除名する。"""
    state_path = config_path.parent / "state.json"
    initial_state = State(
        grants=[Grant(profile="test-read", project="MY_PROJECT", user_id=100, permission="read", expires_at=None)]
    )
    save_state(state_path, initial_state)

    fake = FakeBacklogClient()
    fake.members["MY_PROJECT"] = {100}
    monkeypatch.setattr(cli, "BacklogClient", lambda *_a, **_kw: fake)
    monkeypatch.setattr(sys, "argv", ["bswitch", "release"])

    cli.main()

    captured = capsys.readouterr()
    assert UNSET_LINE in captured.out
    assert fake.members["MY_PROJECT"] == set()
    assert load_state(state_path).grants == []


def test_release_default_without_grants_does_not_call_api(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """付与記録が0件の既定releaseはAPIを呼ばず、unset行のみ出力する。"""
    fake = FakeBacklogClient()
    fake.members["MY_PROJECT"] = {100}  # 記録なしの残留参加（既定では触らない）
    monkeypatch.setattr(cli, "BacklogClient", lambda *_a, **_kw: fake)
    monkeypatch.setattr(sys, "argv", ["bswitch", "release"])

    cli.main()

    captured = capsys.readouterr()
    assert UNSET_LINE in captured.out
    assert fake.members["MY_PROJECT"] == {100}
    assert fake.call_log == []


def test_release_all_sweeps_config_projects_even_without_grants(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """release --all はstate.jsonに記録がなくてもconfig全プロジェクトを走査する（回復経路）。"""
    fake = FakeBacklogClient()
    fake.members["MY_PROJECT"] = {100}
    monkeypatch.setattr(cli, "BacklogClient", lambda *_a, **_kw: fake)
    monkeypatch.setattr(sys, "argv", ["bswitch", "release", "--all"])

    cli.main()

    captured = capsys.readouterr()
    assert UNSET_LINE in captured.out
    assert fake.members["MY_PROJECT"] == set()


def test_delayed_enforcement_removes_expired_grant_on_enforce_command(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], config_path: Path
) -> None:
    state_path = config_path.parent / "state.json"
    past = (datetime.now(UTC) - timedelta(seconds=5)).isoformat()
    initial_state = State(
        grants=[Grant(profile="test-read", project="MY_PROJECT", user_id=100, permission="read", expires_at=past)]
    )
    save_state(state_path, initial_state)

    fake = FakeBacklogClient()
    fake.members["MY_PROJECT"] = {100}
    monkeypatch.setattr(cli, "BacklogClient", lambda *_a, **_kw: fake)
    monkeypatch.setattr(sys, "argv", ["bswitch", "enforce"])

    cli.main()

    captured = capsys.readouterr()
    assert "期限切れの付与を1件解除しました" in captured.err
    reloaded = load_state(state_path)
    assert reloaded.grants == []
    assert fake.members["MY_PROJECT"] == set()


def test_delayed_enforcement_triggers_on_status_command_too(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], config_path: Path
) -> None:
    """遅延強制は enforce サブコマンド専用ではなく、任意のコマンド実行冒頭で走る。"""
    state_path = config_path.parent / "state.json"
    past = (datetime.now(UTC) - timedelta(seconds=5)).isoformat()
    initial_state = State(
        grants=[Grant(profile="test-read", project="MY_PROJECT", user_id=100, permission="read", expires_at=past)]
    )
    save_state(state_path, initial_state)

    fake = FakeBacklogClient()
    fake.members["MY_PROJECT"] = {100}
    monkeypatch.setattr(cli, "BacklogClient", lambda *_a, **_kw: fake)
    monkeypatch.setattr(sys, "argv", ["bswitch", "status"])

    cli.main()

    captured = capsys.readouterr()
    assert "期限切れの付与を1件解除しました" in captured.err
    assert load_state(state_path).grants == []


# --- bswitch check のテスト (テストケース 23) ---


def test_check_no_grants_returns_empty_array(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(sys, "argv", ["bswitch", "check"])

    cli.main()

    captured = capsys.readouterr()
    assert captured.out == ""
    assert json.loads(captured.err) == []


@pytest.mark.parametrize("backlog_api_key", [None, "leftover-key"])
def test_check_prints_active_grants_without_status(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    config_path: Path,
    backlog_api_key: str | None,
) -> None:
    """期限内の付与だけを profile / project / permission / expires_at の順で出し、BACKLOG_API_KEY に左右されない。"""
    future = (datetime.now(UTC) + timedelta(hours=1)).isoformat()
    past = (datetime.now(UTC) - timedelta(seconds=5)).isoformat()
    save_state(
        config_path.parent / "state.json",
        State(
            grants=[
                Grant(profile="test-read", project="MY_PROJECT", user_id=100, permission="read", expires_at=future),
                Grant(profile="old", project="OLD_PROJECT", user_id=100, permission="read", expires_at=past),
                Grant(profile="test-write", project="OTHER_PROJECT", user_id=200, permission="write", expires_at=None),
            ]
        ),
    )
    if backlog_api_key is None:
        monkeypatch.delenv("BACKLOG_API_KEY", raising=False)
    else:
        monkeypatch.setenv("BACKLOG_API_KEY", backlog_api_key)
    monkeypatch.setattr(sys, "argv", ["bswitch", "check"])

    cli.main()

    captured = capsys.readouterr()
    assert captured.out == ""
    result = json.loads(captured.err)
    assert result == [
        {"profile": "test-read", "project": "MY_PROJECT", "permission": "read", "expires_at": future},
        {"profile": "test-write", "project": "OTHER_PROJECT", "permission": "write", "expires_at": None},
    ]
    for entry in result:
        assert list(entry.keys()) == ["profile", "project", "permission", "expires_at"]


# --- bswitch restore のテスト ---


@pytest.mark.parametrize("command", ["restore", "r"])
def test_restore_exports_without_master_key_or_api_calls(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], config_path: Path, command: str
) -> None:
    """期限内の付与があるとき switch と同じ行を出力する。"""
    state_path = config_path.parent / "state.json"
    save_state(
        state_path,
        State(
            grants=[
                Grant(
                    profile="test-write",
                    project="MY_PROJECT",
                    user_id=200,
                    permission="write",
                    expires_at=None,
                )
            ]
        ),
    )
    monkeypatch.delenv(MASTER_KEY_ENV, raising=False)

    def _no_client(*_a: object, **_kw: object) -> None:
        raise AssertionError("restore はBacklogClientを生成してはならない")

    monkeypatch.setattr(cli, "BacklogClient", _no_client)
    monkeypatch.setattr(sys, "argv", ["bswitch", command])

    cli.main()

    captured = capsys.readouterr()
    assert captured.out.splitlines() == SWITCH_LINES


def test_restore_without_grants_exits_1_and_prints_unset_line(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """テストケース13: 付与が0件のとき exit 1 になり、stdout に BSWITCH_MCP_URL を含む unset 行を出す。"""
    monkeypatch.setattr(sys, "argv", ["bswitch", "restore"])

    with pytest.raises(SystemExit) as excinfo:
        cli.main()

    assert excinfo.value.code == 1
    captured = capsys.readouterr()
    assert captured.out.splitlines() == [UNSET_LINE]
    assert "bswitch switch" in captured.err


# --- マスターの OAuth (テストケース 19〜22) ---


def _save_grant(config_path: Path, expires_at: str | None) -> None:
    save_state(
        config_path.parent / "state.json",
        State(
            grants=[
                Grant(profile="test-read", project="MY_PROJECT", user_id=100, permission="read", expires_at=expires_at)
            ]
        ),
    )


def test_http_error_message_is_fixed_and_has_no_token(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], recording_auth: type[RecordingAuth]
) -> None:
    """テストケース 19: 通信エラーのメッセージにトークンが含まれない。"""
    import httpx

    class FailingClient(FakeBacklogClient):
        def get_project_users(self, project: str) -> list[dict[str, object]]:
            raise httpx.ConnectError("connect failed: Authorization: Bearer token-should-not-leak")

    monkeypatch.setattr(cli, "BacklogClient", lambda *_a, **_kw: FailingClient())
    monkeypatch.setattr(sys, "argv", ["bswitch", "status"])

    with pytest.raises(SystemExit) as excinfo:
        cli.main()

    assert excinfo.value.code == 1
    err = capsys.readouterr().err
    assert "Backlogとの通信に失敗しました" in err
    assert "token-should-not-leak" not in err


@pytest.mark.parametrize("master_key", [None, "leftover-master-key"])
def test_commands_work_the_same_with_or_without_master_api_key(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    recording_auth: type[RecordingAuth],
    master_key: str | None,
) -> None:
    """テストケース 20: BSWITCH_MASTER_API_KEY の有無で動作と出力は変わらない。"""
    if master_key is not None:
        monkeypatch.setenv(MASTER_KEY_ENV, master_key)
    fake = FakeBacklogClient()
    clients: list[tuple[object, ...]] = []

    def make_client(*args: object, **_kw: object) -> FakeBacklogClient:
        clients.append(args)
        return fake

    monkeypatch.setattr(cli, "BacklogClient", make_client)
    outputs = []
    for argv in (["switch", "test-read"], ["status"], ["release"]):
        monkeypatch.setattr(sys, "argv", ["bswitch", *argv])
        cli.main()
        outputs.append(capsys.readouterr())

    assert MCP_URL_LINE in outputs[0].out
    assert UNSET_LINE in outputs[2].out
    assert all(o.err.count("BSWITCH_MASTER_API_KEY") == 0 for o in outputs)
    assert all(args[0] == "test-space.backlog.com" and isinstance(args[1], RecordingAuth) for args in clients)
    assert all(a.interactive for a in recording_auth.instances)
    assert recording_auth.instances[0].lock_path == auth.TOKEN_LOCK_DIR / "token-test-space.backlog.com.lock"


def test_enforce_without_expired_grants_does_not_read_token(
    monkeypatch: pytest.MonkeyPatch, config_path: Path, recording_auth: type[RecordingAuth]
) -> None:
    """テストケース 21: 期限切れの付与がなければトークンを読まずに exit 0。"""
    future = (datetime.now(UTC) + timedelta(hours=1)).isoformat()
    _save_grant(config_path, future)
    monkeypatch.setattr(sys, "argv", ["bswitch", "enforce"])

    cli.main()  # SystemExit を送出しない (exit 0)

    assert recording_auth.instances[0].interactive is False
    assert recording_auth.instances[0].token_reads == 0


def test_enforce_with_expired_grant_uses_non_interactive_auth(
    monkeypatch: pytest.MonkeyPatch, config_path: Path, recording_auth: type[RecordingAuth]
) -> None:
    """テストケース 21: 期限切れの付与があれば、保存したトークン (ブラウザを開かない認証) で除名する。"""
    past = (datetime.now(UTC) - timedelta(seconds=5)).isoformat()
    _save_grant(config_path, past)
    seen: list[str] = []

    def handler(request: object) -> object:
        import httpx

        assert isinstance(request, httpx.Request)
        seen.append(request.headers["Authorization"])
        return httpx.Response(200, json={"id": 100})

    real_client = cli.BacklogClient

    def make_client(space: str, auth: RecordingAuth) -> object:
        import httpx

        client = real_client(space, auth)
        client._client = httpx.Client(  # noqa: SLF001 - テスト用の差し替え
            transport=httpx.MockTransport(handler), base_url=f"https://{space}"
        )
        return client

    monkeypatch.setattr(cli, "BacklogClient", make_client)
    monkeypatch.setattr(sys, "argv", ["bswitch", "enforce"])

    cli.main()

    assert recording_auth.instances[0].interactive is False
    assert seen == ["Bearer token-should-not-leak"]
    assert load_state(config_path.parent / "state.json").grants == []


def test_auth_error_exits_1_with_message(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], config_path: Path
) -> None:
    """マスターの認証の失敗は「エラー: <メッセージ>」で exit 1。"""
    from bswitch.auth import AuthError

    past = (datetime.now(UTC) - timedelta(seconds=5)).isoformat()
    _save_grant(config_path, past)

    def make_auth(config: object, **kwargs: object) -> RecordingAuth:
        return RecordingAuth(config, error=AuthError("マスターのトークンを更新できません"), **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(cli, "MasterAuth", make_auth)
    monkeypatch.setattr(sys, "argv", ["bswitch", "enforce"])

    with pytest.raises(SystemExit) as excinfo:
        cli.main()

    assert excinfo.value.code == 1
    assert "エラー: マスターのトークンを更新できません" in capsys.readouterr().err
    assert len(load_state(config_path.parent / "state.json").grants) == 1


def test_logout_deletes_saved_tokens_and_is_idempotent(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """テストケース 22: logout はキーチェーンのトークンを消す。なくても exit 0。"""
    from bswitch import token_store
    from bswitch.token_store import Tokens

    token_store.save_tokens("test-space.backlog.com", Tokens("a", "r", 1.0))
    token_store.save_tokens("other-space.backlog.jp", Tokens("a2", "r2", 1.0))
    monkeypatch.setattr(sys, "argv", ["bswitch", "logout"])

    cli.main()
    cli.main()

    assert token_store.load_tokens("test-space.backlog.com") is None
    assert token_store.load_tokens("other-space.backlog.jp") is not None
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "削除しました" in captured.err


def test_logout_deletes_tokens_inside_the_token_lock(monkeypatch: pytest.MonkeyPatch) -> None:
    """logout の削除は、トークンの更新と同じスペースごとのロックの中で行う。"""
    from contextlib import contextmanager

    from bswitch import token_store

    events: list[object] = []

    @contextmanager
    def recording_lock(path: Path):  # type: ignore[no-untyped-def]
        events.append(("lock", path))
        yield
        events.append("unlock")

    real_delete = token_store.delete_tokens
    monkeypatch.setattr(cli, "file_lock", recording_lock)
    monkeypatch.setattr(token_store, "delete_tokens", lambda space: (events.append("delete"), real_delete(space)))
    monkeypatch.setattr(sys, "argv", ["bswitch", "logout"])

    cli.main()

    assert events == [("lock", auth.TOKEN_LOCK_DIR / "token-test-space.backlog.com.lock"), "delete", "unlock"]


@pytest.mark.parametrize("command", ["logout", "enforce"])
def test_keychain_error_exits_1_with_message_not_traceback(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], config_path: Path, command: str
) -> None:
    """キーチェーンのロック中・アクセスの拒否は「エラー: <メッセージ>」で exit 1 にする。"""
    import keyring

    past = (datetime.now(UTC) - timedelta(seconds=5)).isoformat()
    _save_grant(config_path, past)
    keyring.set_keyring(LockedKeyring())
    monkeypatch.setattr(sys, "argv", ["bswitch", command])

    with pytest.raises(SystemExit) as excinfo:
        cli.main()

    assert excinfo.value.code == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.startswith("エラー: ")
    assert "キーチェーン" in captured.err
    assert "backend-detail-should-not-leak" not in captured.err
