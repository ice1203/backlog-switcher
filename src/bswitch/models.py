"""bswitch のデータモデル定義。"""

from __future__ import annotations

from dataclasses import dataclass, field

#: 有効な権限レベル。
PERMISSIONS: tuple[str, ...] = ("read", "write", "admin")

#: config の `mcp_url` を省略したときの MCP サーバーの接続先。
DEFAULT_MCP_URL = "http://localhost:3333/mcp"

#: config の `oauth_callback_port` を省略したときの、マスターの認可を受け取るポート。
DEFAULT_OAUTH_CALLBACK_PORT = 5034


@dataclass(frozen=True)
class Profile:
    """configの `[profile <name>]` セクションから構築されるプロファイル。"""

    name: str
    project: str
    permission: str  # "read" | "write" | "admin"


@dataclass(frozen=True)
class DefaultConfig:
    """configの `[default]` セクションから構築される既定設定。"""

    space: str
    writer_user: str | None = None
    reader_user: str | None = None
    default_duration: str | None = None
    #: MCP サーバーの接続先。`BSWITCH_MCP_URL` の値と、認可画面の振り分けに使う。
    mcp_url: str = DEFAULT_MCP_URL
    #: 認可画面を開く Chrome のプロファイル名 (`--profile-directory` の値)。
    writer_browser_profile: str | None = None
    reader_browser_profile: str | None = None
    #: マスターの OAuth に使う bswitch 用の開発アプリのクライアント ID / シークレットの 1Password の参照 (`op://`)。
    oauth_client_id_ref: str | None = None
    oauth_client_secret_ref: str | None = None
    #: マスターの認可を受け取るコールバックサーバーのポート (`http://localhost:<port>/callback`)。
    oauth_callback_port: int = DEFAULT_OAUTH_CALLBACK_PORT


@dataclass
class Grant:
    """state.json内の1件の付与記録。"""

    profile: str
    project: str
    user_id: int
    permission: str  # "read" | "write" | "admin"
    expires_at: str | None = None  # ISO8601 or None（無期限）

    def to_dict(self) -> dict[str, object]:
        return {
            "profile": self.profile,
            "project": self.project,
            "user_id": self.user_id,
            "permission": self.permission,
            "expires_at": self.expires_at,
        }

    @classmethod
    def from_dict(cls, data: dict[str, object]) -> Grant:
        # 知らない項目（v0.1.0 が書いた key_fingerprint など）は読み飛ばす。
        return cls(
            profile=str(data["profile"]),
            project=str(data["project"]),
            user_id=int(data["user_id"]),  # type: ignore[arg-type]
            permission=str(data["permission"]),
            expires_at=(str(data["expires_at"]) if data.get("expires_at") is not None else None),
        )


@dataclass
class State:
    """state.json全体を表すデータモデル。認証情報は含めない。"""

    grants: list[Grant] = field(default_factory=list)
    user_id_cache: dict[str, int] = field(default_factory=dict)

    def to_dict(self) -> dict[str, object]:
        return {
            "grants": [g.to_dict() for g in self.grants],
            "user_id_cache": dict(self.user_id_cache),
        }

    @classmethod
    def from_dict(cls, data: dict[str, object]) -> State:
        grants_raw = data.get("grants", [])
        cache_raw = data.get("user_id_cache", {})
        grants = [Grant.from_dict(g) for g in grants_raw]  # type: ignore[union-attr]
        cache = {str(k): int(v) for k, v in cache_raw.items()}  # type: ignore[union-attr]
        return cls(grants=grants, user_id_cache=cache)
