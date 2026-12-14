"""auth.py の単体テスト (テストケース 7〜16)。

トークンエンドポイントは httpx.MockTransport、ブラウザとコールバックサーバーはフェイクに置き換え、
実際の通信・ブラウザ・1Password・キーチェーンは使わない。
ソケットは、コールバックサーバー本体のテストだけが 127.0.0.1 の空きポートで使う。
"""

from __future__ import annotations

import errno
import http.client
import socket
import threading
import time
from collections.abc import Callable
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

from bswitch import auth, token_store
from bswitch.auth import AuthError, MasterAuth
from bswitch.models import DefaultConfig
from bswitch.token_store import Tokens

SPACE = "test-space.backlog.com"
NOW = 1_800_000_000.0
TOKEN_URL = f"https://{SPACE}/api/v2/oauth2/token"

CONFIG = DefaultConfig(
    space=SPACE,
    writer_user="200",
    oauth_client_id_ref="op://Vault/app/client id",
    oauth_client_secret_ref="op://Vault/app/client secret",
    oauth_callback_port=5099,
)


class TokenEndpoint:
    """トークンエンドポイントのフェイク。受け取った要求のフォームを記録する。"""

    def __init__(self, responses: list[httpx.Response] | None = None) -> None:
        self.requests: list[dict[str, list[str]]] = []
        self.responses = responses or []

    def handler(self, request: httpx.Request) -> httpx.Response:
        assert str(request.url) == TOKEN_URL
        self.requests.append(parse_qs(request.content.decode()))
        if self.responses:
            return self.responses.pop(0)
        return httpx.Response(
            200, json={"access_token": "new-access", "refresh_token": "new-refresh", "expires_in": 3600}
        )

    @property
    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handler)


class FakeSecrets:
    def __init__(self, fail: bool = False) -> None:
        self.calls: list[str] = []
        self.fail = fail

    def __call__(self, ref: str, item: str) -> str:
        self.calls.append(item)
        if self.fail:
            raise AuthError(f"{item} を 1Password から読めませんでした")
        return {"oauth_client_id_ref": "client-id-123", "oauth_client_secret_ref": "secret-456"}[item]


class FakeBrowser:
    """open_url と wait_for_callback のフェイク。開いた URL の state を使ってコールバックを返す。"""

    def __init__(self, make_callback: Callable[[dict[str, list[str]]], str] | None = None) -> None:
        self.opened: list[str] = []
        self.waits: list[tuple[int, float]] = []
        self.expected_states: list[str] = []
        self.make_callback = make_callback or (lambda q: f"/callback?code=CODE&state={q['state'][0]}")

    def open_url(self, url: str) -> None:
        self.opened.append(url)

    def wait_for_callback(self, port: int, timeout: float, on_ready: Callable[[], None], expected_state: str) -> str:
        self.waits.append((port, timeout))
        self.expected_states.append(expected_state)
        on_ready()
        return self.make_callback(parse_qs(urlsplit(self.opened[-1]).query))


def _auth(
    tmp_path: Path,
    endpoint: TokenEndpoint,
    *,
    interactive: bool = True,
    secrets: FakeSecrets | None = None,
    browser: FakeBrowser | None = None,
    config: DefaultConfig = CONFIG,
) -> MasterAuth:
    browser = browser or FakeBrowser()
    return MasterAuth(
        config,
        lock_path=tmp_path / "token.lock",
        interactive=interactive,
        now=lambda: NOW,
        read_secret=secrets or FakeSecrets(),
        open_url=browser.open_url,
        wait_for_callback=browser.wait_for_callback,
        transport=endpoint.transport,
    )


def _store(access: str = "old-access", refresh: str | None = "old-refresh", expires_at: float = NOW + 3000) -> None:
    token_store.save_tokens(SPACE, Tokens(access_token=access, refresh_token=refresh, expires_at=expires_at))


# -- 7: 期限内のアクセストークンを使う ----------------------------------------


def test_valid_access_token_is_reused_without_http_or_op(tmp_path: Path) -> None:
    _store(expires_at=NOW + 61)
    endpoint, secrets, browser = TokenEndpoint(), FakeSecrets(), FakeBrowser()

    token = _auth(tmp_path, endpoint, secrets=secrets, browser=browser).access_token()

    assert token == "old-access"
    assert endpoint.requests == []
    assert secrets.calls == []
    assert browser.opened == []


# -- 8: リフレッシュトークンで更新する ----------------------------------------


@pytest.mark.parametrize("expires_at", [NOW + 60, NOW - 1])
def test_expired_access_token_is_refreshed_and_saved(tmp_path: Path, expires_at: float) -> None:
    _store(expires_at=expires_at)
    endpoint, browser = TokenEndpoint(), FakeBrowser()

    token = _auth(tmp_path, endpoint, browser=browser).access_token()

    assert token == "new-access"
    form = endpoint.requests[0]
    assert form["grant_type"] == ["refresh_token"]
    assert form["refresh_token"] == ["old-refresh"]
    assert form["client_id"] == ["client-id-123"]
    assert form["client_secret"] == ["secret-456"]
    assert token_store.load_tokens(SPACE) == Tokens("new-access", "new-refresh", NOW + 3600)
    assert browser.opened == []


def test_refresh_response_without_refresh_token_keeps_previous_one(tmp_path: Path) -> None:
    _store(expires_at=NOW - 1)
    endpoint = TokenEndpoint([httpx.Response(200, json={"access_token": "new-access", "expires_in": 3600})])

    _auth(tmp_path, endpoint).access_token()

    assert token_store.load_tokens(SPACE) == Tokens("new-access", "old-refresh", NOW + 3600)


# -- 9: 更新が失敗したとき ------------------------------------------------------

REFRESH_FAILURES = [
    httpx.Response(400, json={"error": "invalid_grant"}),
    httpx.Response(401, json={"errors": [{"message": "Authentication failure", "code": 11}]}),
    httpx.Response(503, text="unavailable"),
]


@pytest.mark.parametrize("failure", REFRESH_FAILURES)
def test_refresh_failure_in_interactive_command_falls_back_to_browser(tmp_path: Path, failure: httpx.Response) -> None:
    _store(expires_at=NOW - 1)
    endpoint, browser = TokenEndpoint([failure]), FakeBrowser()

    token = _auth(tmp_path, endpoint, browser=browser).access_token()

    assert token == "new-access"
    assert len(browser.opened) == 1
    assert endpoint.requests[1]["grant_type"] == ["authorization_code"]


@pytest.mark.parametrize("failure", REFRESH_FAILURES)
def test_refresh_failure_in_enforce_raises_without_browser(tmp_path: Path, failure: httpx.Response) -> None:
    _store(expires_at=NOW - 1)
    endpoint, browser = TokenEndpoint([failure]), FakeBrowser()

    with pytest.raises(AuthError, match="bswitch status"):
        _auth(tmp_path, endpoint, interactive=False, browser=browser).access_token()

    assert browser.opened == []


def test_no_tokens_in_enforce_raises_without_browser(tmp_path: Path) -> None:
    endpoint, browser = TokenEndpoint(), FakeBrowser()

    with pytest.raises(AuthError, match="bswitch status"):
        _auth(tmp_path, endpoint, interactive=False, browser=browser).access_token()

    assert browser.opened == []
    assert endpoint.requests == []


# -- 10: ブラウザでの認可 -------------------------------------------------------


def test_browser_authorization_url_has_required_parameters(tmp_path: Path) -> None:
    endpoint, browser = TokenEndpoint(), FakeBrowser()

    token = _auth(tmp_path, endpoint, browser=browser).access_token()

    url = urlsplit(browser.opened[0])
    query = parse_qs(url.query)
    assert f"{url.scheme}://{url.netloc}{url.path}" == f"https://{SPACE}/OAuth2AccessRequest.action"
    assert query["response_type"] == ["code"]
    assert query["client_id"] == ["client-id-123"]
    assert query["redirect_uri"] == ["http://localhost:5099/callback"]
    assert query["state"][0]
    assert browser.waits == [(5099, auth.CALLBACK_TIMEOUT_SECONDS)]

    form = endpoint.requests[0]
    assert form["grant_type"] == ["authorization_code"]
    assert form["code"] == ["CODE"]
    assert form["redirect_uri"] == ["http://localhost:5099/callback"]
    assert form["client_secret"] == ["secret-456"]
    assert token == "new-access"
    assert token_store.load_tokens(SPACE) == Tokens("new-access", "new-refresh", NOW + 3600)


def test_waiting_message_shows_url_and_ctrl_c_hint(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Backlog は拒否を Redirect URI に返さないため、待っている間に Ctrl+C で中断できることを案内する。"""
    browser = FakeBrowser()

    _auth(tmp_path, TokenEndpoint(), browser=browser).access_token()

    captured = capsys.readouterr()
    assert captured.out == ""
    assert browser.opened[0] in captured.err
    assert "Ctrl+C" in captured.err


def test_state_is_long_random_value_per_authorization(tmp_path: Path) -> None:
    states = []
    for _ in range(2):
        browser = FakeBrowser()
        _auth(tmp_path, TokenEndpoint(), browser=browser).access_token()
        token_store.delete_tokens(SPACE)
        states.append(parse_qs(urlsplit(browser.opened[0]).query)["state"][0])

    assert states[0] != states[1]
    assert all(len(s) >= 43 for s in states)  # secrets.token_urlsafe(32) は 43 文字


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(400, json={"access_token": "looks-valid", "expires_in": 3600}),
        httpx.Response(200, json={"access_token": 123}),
        httpx.Response(200, json=["access_token"]),
        httpx.Response(200, text="not json"),
    ],
)
def test_only_200_with_string_access_token_is_success(tmp_path: Path, response: httpx.Response) -> None:
    _store(expires_at=NOW - 1)

    with pytest.raises(AuthError):
        _auth(tmp_path, TokenEndpoint([response]), interactive=False).access_token()

    assert token_store.load_tokens(SPACE) == Tokens("old-access", "old-refresh", NOW - 1)


# -- 11: state が一致しない ----------------------------------------------------


def test_mismatched_state_raises_without_exchanging_code(tmp_path: Path) -> None:
    endpoint = TokenEndpoint()
    browser = FakeBrowser(lambda _q: "/callback?code=CODE&state=forged")

    with pytest.raises(AuthError, match="state"):
        _auth(tmp_path, endpoint, browser=browser).access_token()

    assert endpoint.requests == []
    assert token_store.load_tokens(SPACE) is None


def test_non_ascii_state_raises_auth_error_not_type_error(tmp_path: Path) -> None:
    endpoint = TokenEndpoint()
    browser = FakeBrowser(lambda _q: "/callback?code=CODE&state=%E3%81%82")

    with pytest.raises(AuthError, match="state"):
        _auth(tmp_path, endpoint, browser=browser).access_token()

    assert endpoint.requests == []


def test_callback_wait_receives_the_state_of_the_authorization_url(tmp_path: Path) -> None:
    browser = FakeBrowser()

    _auth(tmp_path, TokenEndpoint(), browser=browser).access_token()

    assert browser.expected_states == [parse_qs(urlsplit(browser.opened[0]).query)["state"][0]]


# -- 12: 認可の拒否-------------------------------------------------------------


def test_access_denied_raises_with_denied_message(tmp_path: Path) -> None:
    endpoint = TokenEndpoint()
    browser = FakeBrowser(lambda q: f"/callback?error=access_denied&state={q['state'][0]}")

    with pytest.raises(AuthError, match="拒否"):
        _auth(tmp_path, endpoint, browser=browser).access_token()

    assert endpoint.requests == []


def test_token_exchange_failure_raises_without_details(tmp_path: Path) -> None:
    endpoint = TokenEndpoint([httpx.Response(400, json={"error": "invalid_grant", "error_description": "secret-456"})])

    with pytest.raises(AuthError) as exc_info:
        _auth(tmp_path, endpoint).access_token()

    assert "secret-456" not in str(exc_info.value)
    assert token_store.load_tokens(SPACE) is None


# -- 13・14: コールバックサーバー ----------------------------------------------


class FakeServer:
    """コールバックサーバーのフェイク。handle_request の n 回目でコールバックを受け取ったことにする。"""

    instances: list[FakeServer] = []

    def __init__(self, address: tuple[str, int], expected_state: str, *, respond_on: int | None = 1) -> None:
        self.address = address
        self.expected_state = expected_state
        self.callback_path: str | None = None
        self.timeout: float | None = None
        self.handled = 0
        self.closed = False
        self.respond_on = respond_on
        FakeServer.instances.append(self)

    def handle_request(self) -> None:
        self.handled += 1
        if self.respond_on is not None and self.handled >= self.respond_on:
            self.callback_path = "/callback?code=C&state=S"

    def server_close(self) -> None:
        self.closed = True


def test_callback_server_listens_on_loopback_only_and_closes(tmp_path: Path) -> None:
    ready: list[bool] = []
    servers: list[FakeServer] = []

    def factory(address: tuple[str, int], expected_state: str) -> FakeServer:
        servers.append(FakeServer(address, expected_state, respond_on=2))
        return servers[-1]

    path = auth.wait_for_callback(5099, 300, lambda: ready.append(True), "S", server_factory=factory)

    assert path == "/callback?code=C&state=S"
    assert servers[0].address == ("127.0.0.1", 5099)
    assert servers[0].expected_state == "S"
    assert servers[0].closed
    assert ready == [True]


def test_callback_wait_times_out_and_closes_server(tmp_path: Path) -> None:
    servers: list[FakeServer] = []
    clock = iter([0.0, 0.0, 0.5, 1.2])

    def factory(address: tuple[str, int], expected_state: str) -> FakeServer:
        servers.append(FakeServer(address, expected_state, respond_on=None))
        return servers[-1]

    with pytest.raises(AuthError, match="1 秒"):
        auth.wait_for_callback(5099, 1, lambda: None, "S", server_factory=factory, clock=lambda: next(clock))

    assert servers[0].closed
    assert servers[0].handled == 2


def test_port_in_use_raises_with_config_item_hint() -> None:
    def factory(_address: tuple[str, int], _expected_state: str) -> FakeServer:
        raise OSError(errno.EADDRINUSE, "Address already in use")

    with pytest.raises(AuthError) as exc_info:
        auth.wait_for_callback(5099, 300, lambda: None, "S", server_factory=factory)

    assert "5099" in str(exc_info.value)
    assert "oauth_callback_port" in str(exc_info.value)


def _wait_on_real_server(expected_state: str, client: Callable[[int], None]) -> tuple[list[str], list[BaseException]]:
    """実際のコールバックサーバーを空きポートで立て、`client(port)` を別スレッドで動かして待ち受けの結果を返す。

    待ち受けが戻らない不具合でテストが止まらないよう、待ち受けも別スレッドで動かし 10 秒で打ち切る。
    """
    servers: list[auth._CallbackServer] = []
    results: list[str] = []
    errors: list[BaseException] = []

    def factory(_address: tuple[str, int], state: str) -> auth._CallbackServer:
        servers.append(auth._CallbackServer(("127.0.0.1", 0), state))
        return servers[-1]

    def on_ready() -> None:
        threading.Thread(target=client, args=(servers[0].server_address[1],), daemon=True).start()

    def run() -> None:
        try:
            results.append(auth.wait_for_callback(0, 10, on_ready, expected_state, server_factory=factory))
        except BaseException as exc:  # noqa: BLE001 - テストのスレッドから結果を返すため
            errors.append(exc)

    waiter = threading.Thread(target=run, daemon=True)
    waiter.start()
    waiter.join(timeout=10)
    assert not waiter.is_alive(), "待ち受けが戻らない"
    return results, errors


def _get(port: int, path: str) -> int:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        conn.request("GET", path)
        return conn.getresponse().status
    finally:
        conn.close()


def test_callback_with_wrong_state_gets_400_and_wait_continues() -> None:
    """state が違う要求 (非 ASCII を含む) は 400 で退け、その後の正しいコールバックを受け取る。"""
    statuses: list[int] = []

    def client(port: int) -> None:
        statuses.append(_get(port, "/callback?code=X&state=forged"))
        statuses.append(_get(port, "/callback?code=X&state=%E3%81%82"))
        statuses.append(_get(port, "/callback?code=X"))
        statuses.append(_get(port, "/other?state=EXPECTED"))
        statuses.append(_get(port, "/callback?code=GOOD&state=EXPECTED"))

    results, errors = _wait_on_real_server("EXPECTED", client)

    assert errors == []
    assert results == ["/callback?code=GOOD&state=EXPECTED"]
    assert statuses == [400, 400, 400, 404, 200]


def test_silent_connection_times_out_and_wait_continues(monkeypatch: pytest.MonkeyPatch) -> None:
    """接続したまま何も送らないクライアントがいても、読み取りの期限で切り、正しいコールバックを受け取る。"""
    monkeypatch.setattr(auth._CallbackHandler, "timeout", 0.3)
    statuses: list[int] = []

    def client(port: int) -> None:
        silent = socket.create_connection(("127.0.0.1", port))
        try:
            statuses.append(_get(port, "/callback?code=GOOD&state=EXPECTED"))
        finally:
            silent.close()

    results, errors = _wait_on_real_server("EXPECTED", client)

    assert errors == []
    assert results == ["/callback?code=GOOD&state=EXPECTED"]
    assert statuses == [200]


def test_callback_handler_has_read_timeout() -> None:
    assert auth._CallbackHandler.timeout == auth.CALLBACK_CONNECTION_TIMEOUT_SECONDS > 0


# -- 15: クライアント ID / シークレットの読み込み ------------------------------


def test_missing_client_refs_raise_with_item_names(tmp_path: Path) -> None:
    config = DefaultConfig(space=SPACE, writer_user="200")

    with pytest.raises(AuthError) as exc_info:
        _auth(tmp_path, TokenEndpoint(), config=config).access_token()

    assert "oauth_client_id_ref" in str(exc_info.value)
    assert "oauth_client_secret_ref" in str(exc_info.value)


def test_op_read_failure_raises_and_does_not_open_browser(tmp_path: Path) -> None:
    browser = FakeBrowser()

    with pytest.raises(AuthError, match="1Password"):
        _auth(tmp_path, TokenEndpoint(), secrets=FakeSecrets(fail=True), browser=browser).access_token()

    assert browser.opened == []


def test_read_op_ref_returns_value(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[list[str]] = []

    def fake_run(args: list[str], **_kw: object) -> object:
        calls.append(args)
        return type("R", (), {"returncode": 0, "stdout": "value-789\n", "stderr": ""})()

    monkeypatch.setattr(auth.subprocess, "run", fake_run)

    assert auth.read_op_ref("op://V/I/F", "oauth_client_secret_ref") == "value-789"
    assert calls == [["op", "read", "op://V/I/F"]]


@pytest.mark.parametrize(
    "result",
    [
        {"returncode": 1, "stdout": "", "stderr": "locked"},
        {"returncode": 0, "stdout": "\n", "stderr": ""},
    ],
)
def test_read_op_ref_failure_raises_with_item_name(monkeypatch: pytest.MonkeyPatch, result: dict[str, object]) -> None:
    monkeypatch.setattr(auth.subprocess, "run", lambda *_a, **_kw: type("R", (), result)())

    with pytest.raises(AuthError, match="oauth_client_secret_ref"):
        auth.read_op_ref("op://V/I/F", "oauth_client_secret_ref")


def test_read_op_ref_without_op_command_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_run(*_a: object, **_kw: object) -> object:
        raise FileNotFoundError("op")

    monkeypatch.setattr(auth.subprocess, "run", fake_run)

    with pytest.raises(AuthError, match="op"):
        auth.read_op_ref("op://V/I/F", "oauth_client_id_ref")


# -- 16: 同時の更新 -------------------------------------------------------------


def test_second_process_waits_for_lock_and_reuses_saved_token(tmp_path: Path) -> None:
    _store(expires_at=NOW - 1)
    endpoint = TokenEndpoint()
    master = _auth(tmp_path, endpoint)
    result: list[str] = []

    with auth.file_lock(tmp_path / "token.lock"):
        worker = threading.Thread(target=lambda: result.append(master.access_token()))
        worker.start()
        time.sleep(0.2)
        assert result == []  # ロックを待っている
        _store(access="refreshed-by-other", refresh="r2", expires_at=NOW + 3600)
    worker.join(timeout=5)

    assert result == ["refreshed-by-other"]
    assert endpoint.requests == []


def test_token_lock_path_is_per_space_under_fixed_directory(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """ロックは config の場所によらず、スペースごとに固定のディレクトリに置く。"""
    monkeypatch.setattr(auth, "TOKEN_LOCK_DIR", tmp_path)

    assert auth.token_lock_path(SPACE) == tmp_path / f"token-{SPACE}.lock"
    assert auth.token_lock_path("other.backlog.jp") != auth.token_lock_path(SPACE)
    assert auth.token_lock_path("../evil/space") == tmp_path / "token-.._evil_space.lock"


# -- 401 のときの再取得 (テストケース 18 で使う) ------------------------------


def test_renew_returns_token_saved_by_another_process(tmp_path: Path) -> None:
    _store(access="other-new", expires_at=NOW + 3000)
    endpoint = TokenEndpoint()

    token = _auth(tmp_path, endpoint).renew(rejected_token="rejected")

    assert token == "other-new"
    assert endpoint.requests == []


def test_renew_refreshes_when_saved_token_was_rejected(tmp_path: Path) -> None:
    _store(access="rejected", expires_at=NOW + 3000)
    endpoint = TokenEndpoint()

    token = _auth(tmp_path, endpoint).renew(rejected_token="rejected")

    assert token == "new-access"
    assert endpoint.requests[0]["grant_type"] == ["refresh_token"]
