"""マスターの OAuth のトークンを OS のキーチェーンに保存する。

サービス名 `bswitch`、アカウント名 `<space>` の項目に、アクセストークン・リフレッシュトークン・
アクセストークンの期限を JSON で1件保存する。トークンは config・state.json・環境変数・標準出力に書かない。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field

import keyring
import keyring.errors

#: キーチェーンの項目のサービス名。
SERVICE_NAME = "bswitch"


@dataclass(frozen=True)
class Tokens:
    """マスターのトークン。repr / str にトークンの値を出さない。"""

    access_token: str = field(repr=False)
    refresh_token: str | None = field(repr=False)
    #: アクセストークンの期限 (UNIX 時刻の秒)。
    expires_at: float


def load_tokens(space: str) -> Tokens | None:
    """保存したトークンを読む。項目がない・壊れているときは None (トークンなし) を返す。"""
    raw = keyring.get_password(SERVICE_NAME, space)
    if raw is None:
        return None
    try:
        data = json.loads(raw)
        refresh_token = data.get("refresh_token")
        return Tokens(
            access_token=str(data["access_token"]),
            refresh_token=str(refresh_token) if refresh_token is not None else None,
            expires_at=float(data["expires_at"]),
        )
    except (ValueError, KeyError, TypeError, AttributeError):
        # 壊れた項目は、認可し直せば上書きされるため、トークンなしとして扱う。
        return None


def save_tokens(space: str, tokens: Tokens) -> None:
    """トークンを保存する (前の項目は上書きする)。"""
    data = {
        "access_token": tokens.access_token,
        "refresh_token": tokens.refresh_token,
        "expires_at": tokens.expires_at,
    }
    keyring.set_password(SERVICE_NAME, space, json.dumps(data))


def delete_tokens(space: str) -> None:
    """保存したトークンを消す。項目がなくてもエラーにしない。"""
    try:
        keyring.delete_password(SERVICE_NAME, space)
    except keyring.errors.PasswordDeleteError:
        pass
