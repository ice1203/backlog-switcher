"""マスターの OAuth 2.0 認証。

- アクセストークンとリフレッシュトークンを OS のキーチェーンに保存し (`token_store`)、
  アクセストークンの期限が近ければリフレッシュトークンで更新する
- 更新できないときは、対話のコマンドだけがブラウザでの認可に進む。定期実行の `enforce` はエラーにする
- ブラウザでの認可は、コマンドの実行中だけ `127.0.0.1:<oauth_callback_port>` でコールバックサーバーを立てて受け取る
- Backlog の OAuth は認可コードグラントだけ (PKCE・スコープなし)。認可 URL とトークンエンドポイントへの POST は
  RFC 6749 4.1 / 6 に沿って組み立て、乱数・URL エンコード・HTTP は標準ライブラリと httpx に任せる
- トークンの読み込み〜更新〜保存・削除は、スペースごとのロックファイル (`token_lock_path`) で排他にする
  (定期実行の `enforce` と手動のコマンドが同時に更新して、片方のリフレッシュトークンが無効になるのを防ぐため。
  キーチェーンの項目はスペース単位で共有されるため、ロックも config の場所によらずスペース単位にする)

トークンとクライアントシークレットの値は、例外のメッセージ・標準出力に含めない。
"""

from __future__ import annotations

import fcntl
import re
import secrets
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx

from bswitch import token_store
from bswitch.config import DEFAULT_CONFIG_PATH
from bswitch.models import DefaultConfig
from bswitch.token_store import Tokens

#: Backlog の認可エンドポイントとトークンエンドポイントのパス (docs/api.md「OAuth 2.0」)。
AUTHORIZE_PATH = "/OAuth2AccessRequest.action"
TOKEN_PATH = "/api/v2/oauth2/token"

#: アクセストークンの期限までの残りがこの秒数以下なら、更新してから使う。
EXPIRY_LEEWAY_SECONDS = 60

#: ブラウザでの認可を待つ秒数。
CALLBACK_TIMEOUT_SECONDS = 300

#: コールバックサーバーが受け付けた接続から、リクエストを読み終えるまで待つ秒数。
#: 接続したまま何も送らないクライアントで待ち受けが止まり、認可の待ち時間が効かなくなるのを防ぐ。
CALLBACK_CONNECTION_TIMEOUT_SECONDS = 5

#: トークンのロックファイルを置くディレクトリ (config の場所によらず固定)。
TOKEN_LOCK_DIR = DEFAULT_CONFIG_PATH.parent

#: 応答に `expires_in` がないときに使う、アクセストークンの有効期間 (docs/api.md)。
DEFAULT_EXPIRES_IN_SECONDS = 3600

#: 定期実行の `enforce` で、ブラウザでの認可が必要になったときの案内。
REAUTHORIZE_HINT = "ターミナルで `bswitch status` などを実行し、ブラウザでマスターの認可をし直してください"


class AuthError(Exception):
    """マスターの認証に失敗したときの例外。トークン・シークレットの値は含めない。"""


class _RefreshFailedError(Exception):
    """リフレッシュトークンでの更新に失敗した (ブラウザでの認可に進むか、エラーにする)。"""


def read_op_ref(ref: str, item: str) -> str:
    """`op read <ref>` で 1Password から値を読む。失敗したら値を含まない AuthError を送出する。"""
    try:
        result = subprocess.run(["op", "read", ref], capture_output=True, text=True, check=False)
    except FileNotFoundError as exc:
        raise AuthError(f"{item} を読めませんでした: 1Password CLI (op) が見つかりません") from exc
    value = result.stdout.strip()
    if result.returncode != 0 or not value:
        raise AuthError(
            f"{item} を 1Password から読めませんでした (op read の終了コード {result.returncode})。"
            "1Password のロックの解除と、config の参照先を確認してください"
        )
    return value


def open_in_default_browser(url: str) -> None:
    """URL を既定のブラウザで開く。"""
    subprocess.run(["open", url], check=False)


def token_lock_path(space: str) -> Path:
    """スペースのトークンを排他にするロックファイルのパス。ファイル名に使えない文字は `_` にする。"""
    return TOKEN_LOCK_DIR / f"token-{re.sub(r'[^A-Za-z0-9.-]', '_', space)}.lock"


def state_matches(received: str, expected: str) -> bool:
    """コールバックの state が期待値と一致するか。非 ASCII の文字を含んでいても例外にしない。"""
    return secrets.compare_digest(received.encode(), expected.encode())


@contextmanager
def file_lock(path: Path) -> Iterator[None]:
    """ロックファイルで排他にする (同じファイルをロックするほかのプロセスは、解除まで待つ)。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as fp:
        fcntl.flock(fp, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fp, fcntl.LOCK_UN)


# -- コールバックサーバー -------------------------------------------------------


class _CallbackServerLike(Protocol):
    callback_path: str | None
    timeout: float | None

    def handle_request(self) -> None: ...

    def server_close(self) -> None: ...


class _CallbackHandler(BaseHTTPRequestHandler):
    #: 受け付けた接続の読み取りの期限 (StreamRequestHandler がソケットに設定する)。
    timeout = CALLBACK_CONNECTION_TIMEOUT_SECONDS

    def do_GET(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler の名前
        parts = urlsplit(self.path)
        if parts.path != "/callback":
            self.send_error(404)
            return
        # state が一致しない要求 (ほかのページ・プロセスからの要求) は退け、正しいコールバックを待ち続ける。
        received_state = parse_qs(parts.query).get("state", [""])[0]
        if not state_matches(received_state, self.server.expected_state):  # type: ignore[attr-defined]
            self.send_error(400)
            return
        self.server.callback_path = self.path  # type: ignore[attr-defined]
        body = "bswitch: 認可の結果を受け取りました。このタブを閉じてターミナルに戻ってください。".encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002 - 親クラスの引数名
        # 認可コードを含む URL を stderr に出さない。
        return


class _CallbackServer(HTTPServer):
    def __init__(self, address: tuple[str, int], expected_state: str) -> None:
        self.callback_path: str | None = None
        self.expected_state = expected_state
        super().__init__(address, _CallbackHandler)


def wait_for_callback(
    port: int,
    timeout: float,
    on_ready: Callable[[], None],
    expected_state: str,
    *,
    server_factory: Callable[[tuple[str, int], str], _CallbackServerLike] = _CallbackServer,
    clock: Callable[[], float] = time.monotonic,
) -> str:
    """`127.0.0.1:<port>` で待ち受け、state が `expected_state` と一致する `/callback` へのリクエストのパス
    (クエリを含む) を返す。

    待ち受けを始めてから `on_ready` を呼ぶ (ブラウザを開く)。サーバーは戻る前に必ず閉じる。
    """
    try:
        server = server_factory(("127.0.0.1", port), expected_state)
    except OSError as exc:
        raise AuthError(
            f"ポート {port} で認可の結果を待ち受けられません。"
            "ほかのプログラムが使っている場合は、config の oauth_callback_port と開発アプリの Redirect URI を"
            "別のポートにしてください"
        ) from exc
    try:
        on_ready()
        deadline = clock() + timeout
        while server.callback_path is None:
            remaining = deadline - clock()
            if remaining <= 0:
                raise AuthError(f"認可を待つ時間 ({timeout:g} 秒) を過ぎました。もう一度実行してください")
            server.timeout = min(remaining, 1.0)
            server.handle_request()
        return server.callback_path
    finally:
        server.server_close()


# -- マスターの認証 -------------------------------------------------------------


class MasterAuth:
    """マスターのアクセストークンを返す。`BacklogClient` に渡して使う。"""

    def __init__(
        self,
        config: DefaultConfig,
        *,
        lock_path: Path,
        interactive: bool,
        now: Callable[[], float] = time.time,
        read_secret: Callable[[str, str], str] = read_op_ref,
        open_url: Callable[[str], None] = open_in_default_browser,
        wait_for_callback: Callable[[int, float, Callable[[], None], str], str] = wait_for_callback,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._config = config
        self._lock_path = lock_path
        self._interactive = interactive
        self._now = now
        self._read_secret = read_secret
        self._open_url = open_url
        self._wait_for_callback = wait_for_callback
        self._transport = transport
        self._credentials: tuple[str, str] | None = None

    def __repr__(self) -> str:
        return "MasterAuth(...)"

    def access_token(self) -> str:
        """期限内のアクセストークンを返す。期限が近ければ更新し、更新できなければ認可し直す。"""
        with file_lock(self._lock_path):
            tokens = token_store.load_tokens(self._config.space)
            if tokens is not None and not self._is_expiring(tokens):
                return tokens.access_token
            return self._renew_locked(tokens)

    def renew(self, rejected_token: str) -> str:
        """API に拒否された (401) アクセストークンの代わりを返す。

        ほかのプロセスがすでに更新していれば、そのトークンを返す。
        """
        with file_lock(self._lock_path):
            tokens = token_store.load_tokens(self._config.space)
            if tokens is not None and tokens.access_token != rejected_token and not self._is_expiring(tokens):
                return tokens.access_token
            return self._renew_locked(tokens)

    # -- 内部 ---------------------------------------------------------------

    def _is_expiring(self, tokens: Tokens) -> bool:
        return tokens.expires_at - self._now() <= EXPIRY_LEEWAY_SECONDS

    def _renew_locked(self, tokens: Tokens | None) -> str:
        if tokens is not None and tokens.refresh_token:
            try:
                new_tokens = self._refresh(tokens.refresh_token)
            except _RefreshFailedError:
                pass
            else:
                token_store.save_tokens(self._config.space, new_tokens)
                return new_tokens.access_token
        if not self._interactive:
            raise AuthError(f"マスターのトークンを更新できません。{REAUTHORIZE_HINT}")
        new_tokens = self._authorize_in_browser()
        token_store.save_tokens(self._config.space, new_tokens)
        return new_tokens.access_token

    def _client_credentials(self) -> tuple[str, str]:
        if self._credentials is None:
            id_ref = self._config.oauth_client_id_ref
            secret_ref = self._config.oauth_client_secret_ref
            if id_ref is None or secret_ref is None:
                raise AuthError(
                    "マスターの認証に使う開発アプリの設定がありません。"
                    "config の [default] に oauth_client_id_ref と oauth_client_secret_ref を設定してください"
                )
            self._credentials = (
                self._read_secret(id_ref, "oauth_client_id_ref"),
                self._read_secret(secret_ref, "oauth_client_secret_ref"),
            )
        return self._credentials

    def _redirect_uri(self) -> str:
        # RFC 8252 8.3 は IP リテラル (127.0.0.1) を推奨するが、開発アプリに登録して実機で確かめたのは
        # localhost のため localhost を使う。待ち受けは 127.0.0.1 だけ
        # (ブラウザは ::1 に失敗しても 127.0.0.1 に切り替える)。
        # 認可コードを横取りされても、交換にはクライアントシークレットが要る。
        return f"http://localhost:{self._config.oauth_callback_port}/callback"

    def _request_token(self, form: dict[str, str], previous_refresh_token: str | None) -> Tokens:
        """トークンエンドポイントにフォームを POST し、応答をトークンにする (RFC 6749 5.1 / 5.2)。

        200 で `access_token` が文字列のときだけ成功とし、それ以外は ValueError / httpx.HTTPError を送出する。
        応答の内容 (シークレットを含み得る) は例外に含めない。
        """
        client_id, client_secret = self._client_credentials()
        body = {**form, "client_id": client_id, "client_secret": client_secret}
        with httpx.Client(transport=self._transport, timeout=10.0) as client:
            response = client.post(f"https://{self._config.space}{TOKEN_PATH}", data=body)
        if response.status_code != 200:
            raise ValueError(f"トークンエンドポイントが HTTP {response.status_code} を返した")
        token = response.json()
        if not isinstance(token, dict) or not isinstance(token.get("access_token"), str) or not token["access_token"]:
            raise ValueError("応答に access_token がない")
        # 更新の応答に refresh_token がなければ、前のリフレッシュトークンを使い続ける (RFC 6749 6)。
        refresh_token = token.get("refresh_token") or previous_refresh_token
        expires_in = token.get("expires_in")
        if not isinstance(expires_in, int | float) or expires_in <= 0:
            expires_in = DEFAULT_EXPIRES_IN_SECONDS
        return Tokens(
            access_token=token["access_token"],
            refresh_token=str(refresh_token) if refresh_token else None,
            expires_at=self._now() + float(expires_in),
        )

    def _refresh(self, refresh_token: str) -> Tokens:
        """リフレッシュトークンで更新する (RFC 6749 6)。"""
        # 1Password が読めない (AuthError) ときは、ブラウザに進まずそのまま失敗させる。
        self._client_credentials()
        try:
            return self._request_token({"grant_type": "refresh_token", "refresh_token": refresh_token}, refresh_token)
        except (ValueError, httpx.HTTPError) as exc:
            raise _RefreshFailedError from exc

    def _authorize_in_browser(self) -> Tokens:
        """ブラウザで認可し、認可コードをトークンに交換する (RFC 6749 4.1)。"""
        client_id, _secret = self._client_credentials()
        # CSRF 対策の state は、標準ライブラリの暗号用の乱数で作る (RFC 6749 10.12)。
        state = secrets.token_urlsafe(32)
        query = urlencode(
            {"response_type": "code", "client_id": client_id, "redirect_uri": self._redirect_uri(), "state": state}
        )
        url = f"https://{self._config.space}{AUTHORIZE_PATH}?{query}"

        def on_ready() -> None:
            print(f"ブラウザでマスターユーザーとして認可してください: {url}", file=sys.stderr)
            # Backlog は拒否されても Redirect URI に戻さないため、拒否は bswitch に伝わらない（docs/api.md）。
            print("許可しない場合は Ctrl+C で中断してください（拒否しても bswitch には伝わりません）", file=sys.stderr)
            self._open_url(url)

        callback_path = self._wait_for_callback(
            self._config.oauth_callback_port, CALLBACK_TIMEOUT_SECONDS, on_ready, state
        )
        params = {key: values[0] for key, values in parse_qs(urlsplit(callback_path).query).items()}
        if not state_matches(params.get("state", ""), state):
            raise AuthError("認可の応答の state が一致しません。もう一度実行してください")
        if "error" in params:
            raise AuthError(f"認可が拒否されました ({params['error']})")
        if not params.get("code"):
            raise AuthError("認可の応答に認可コードがありません。もう一度実行してください")
        try:
            return self._request_token(
                {"grant_type": "authorization_code", "code": params["code"], "redirect_uri": self._redirect_uri()},
                None,
            )
        except (ValueError, httpx.HTTPError) as exc:
            raise AuthError("認可コードからトークンを取得できませんでした。もう一度実行してください") from exc
