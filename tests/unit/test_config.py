"""config.py の単体テスト（INIパース・必須項目バリデーション・パス解決）。"""

from __future__ import annotations

from pathlib import Path

import pytest

from bswitch.config import DEFAULT_CONFIG_PATH, ConfigError, get_config_path, load_config

VALID_INI = """\
[default]
space = test-space.backlog.com
writer_user = svc-writer@example.com
reader_user = svc-reader@example.com
default_duration = 8h

[profile test-read]
project = MY_PROJECT
permission = read

[profile test-write]
project = MY_PROJECT
permission = write
"""


def _write(tmp_path: Path, content: str) -> Path:
    path = tmp_path / "config"
    path.write_text(content, encoding="utf-8")
    return path


def test_load_valid_config(tmp_path: Path) -> None:
    path = _write(tmp_path, VALID_INI)
    config = load_config(path)

    assert config.default.space == "test-space.backlog.com"
    assert config.default.writer_user == "svc-writer@example.com"
    assert config.default.reader_user == "svc-reader@example.com"
    assert config.default.default_duration == "8h"
    assert set(config.profiles) == {"test-read", "test-write"}
    assert config.profiles["test-read"].project == "MY_PROJECT"
    assert config.profiles["test-read"].permission == "read"
    assert config.profiles["test-write"].permission == "write"
    assert config.all_projects() == ["MY_PROJECT"]
    assert config.state_path == path.parent / "state.json"


def test_default_duration_is_optional(tmp_path: Path) -> None:
    content = VALID_INI.replace("default_duration = 8h\n", "")
    path = _write(tmp_path, content)

    config = load_config(path)

    assert config.default.default_duration is None


def test_missing_space_raises_configerror(tmp_path: Path) -> None:
    lines = [line for line in VALID_INI.splitlines() if not line.startswith("space ")]
    path = _write(tmp_path, "\n".join(lines))

    with pytest.raises(ConfigError):
        load_config(path)


def test_neither_writer_nor_reader_raises_configerror(tmp_path: Path) -> None:
    """テストケース2: writer_user も reader_user もないとエラーになる。"""
    lines = [line for line in VALID_INI.splitlines() if not line.startswith(("writer_user ", "reader_user "))]
    path = _write(tmp_path, "\n".join(lines))

    with pytest.raises(ConfigError, match="少なくとも一方"):
        load_config(path)


def test_writer_only_config_is_valid(tmp_path: Path) -> None:
    """テストケース1: writer_user だけ (キーの参照なし) の config を読める。"""
    lines = [line for line in VALID_INI.splitlines() if not line.startswith("reader_user ")]
    path = _write(tmp_path, "\n".join(lines))

    config = load_config(path)
    assert config.default.writer_user == "svc-writer@example.com"
    assert config.default.reader_user is None


def test_reader_only_config_is_valid(tmp_path: Path) -> None:
    """テストケース1: reader_user だけでも読める。"""
    lines = [line for line in VALID_INI.splitlines() if not line.startswith("writer_user ")]
    path = _write(tmp_path, "\n".join(lines))

    config = load_config(path)
    assert config.default.reader_user == "svc-reader@example.com"
    assert config.default.writer_user is None


@pytest.mark.parametrize(
    ("key", "value"), [("writer_api_key_ref", "op://MyVault/backlog-svc/credential"), ("reader_api_key_ref", "")]
)
def test_api_key_ref_left_in_config_raises_with_removal_hint(tmp_path: Path, key: str, value: str) -> None:
    """テストケース3: *_api_key_ref が残っていると (値が空でも) 項目名と削除の案内を含むエラーになる。"""
    content = VALID_INI.replace("default_duration = 8h\n", f"default_duration = 8h\n{key} = {value}\n")
    path = _write(tmp_path, content)

    with pytest.raises(ConfigError) as excinfo:
        load_config(path)

    message = str(excinfo.value)
    assert key in message
    assert "削除" in message


def test_mcp_url_defaults_to_localhost(tmp_path: Path) -> None:
    """テストケース4: mcp_url を書かないと http://localhost:3333/mcp になる。"""
    path = _write(tmp_path, VALID_INI)

    config = load_config(path)

    assert config.default.mcp_url == "http://localhost:3333/mcp"


def test_mcp_url_is_used_as_written(tmp_path: Path) -> None:
    """テストケース4: 書いた mcp_url はそのまま使われる。"""
    content = VALID_INI.replace(
        "default_duration = 8h\n", "default_duration = 8h\nmcp_url = https://mcp.example.com:8443/mcp\n"
    )
    path = _write(tmp_path, content)

    config = load_config(path)

    assert config.default.mcp_url == "https://mcp.example.com:8443/mcp"


@pytest.mark.parametrize(
    "value",
    ["ftp://localhost:3333/mcp", "localhost:3333/mcp", "http:///mcp"],
)
def test_invalid_mcp_url_raises_configerror(tmp_path: Path, value: str) -> None:
    """テストケース5: スキームが http / https 以外, スキームがない, ホストがないときはエラーになる。"""
    content = VALID_INI.replace("default_duration = 8h\n", f"default_duration = 8h\nmcp_url = {value}\n")
    path = _write(tmp_path, content)

    with pytest.raises(ConfigError, match="mcp_url"):
        load_config(path)


def test_browser_profile_with_space_is_read_as_is(tmp_path: Path) -> None:
    """テストケース6: スペースを含むプロファイル名をそのまま読める。"""
    content = VALID_INI.replace(
        "default_duration = 8h\n",
        "default_duration = 8h\nwriter_browser_profile = Profile 2\nreader_browser_profile = Profile 3\n",
    )
    path = _write(tmp_path, content)

    config = load_config(path)

    assert config.default.writer_browser_profile == "Profile 2"
    assert config.default.reader_browser_profile == "Profile 3"


def test_browser_profile_is_unset_when_omitted(tmp_path: Path) -> None:
    """テストケース6: 書かないと未設定になる。"""
    path = _write(tmp_path, VALID_INI)

    config = load_config(path)

    assert config.default.writer_browser_profile is None
    assert config.default.reader_browser_profile is None


def test_missing_project_in_profile_raises_configerror(tmp_path: Path) -> None:
    content = VALID_INI.replace("project = MY_PROJECT\npermission = read", "permission = read")
    path = _write(tmp_path, content)

    with pytest.raises(ConfigError):
        load_config(path)


def test_missing_permission_in_profile_raises_configerror(tmp_path: Path) -> None:
    content = VALID_INI.replace("project = MY_PROJECT\npermission = read", "project = MY_PROJECT")
    path = _write(tmp_path, content)

    with pytest.raises(ConfigError):
        load_config(path)


def test_invalid_permission_value_raises_configerror(tmp_path: Path) -> None:
    content = VALID_INI.replace("permission = read", "permission = superadmin")
    path = _write(tmp_path, content)

    with pytest.raises(ConfigError):
        load_config(path)


def test_duplicate_profile_name_raises_configerror(tmp_path: Path) -> None:
    # configparser自体は同一のセクション名文字列の重複しか検出しないため、
    # 正規化後（前後空白除去後）に衝突する別表記のセクション名で検証する。
    content = VALID_INI + "\n[profile  test-read]\nproject = OTHER\npermission = write\n"
    path = _write(tmp_path, content)

    with pytest.raises(ConfigError):
        load_config(path)


def test_empty_profile_name_raises_configerror(tmp_path: Path) -> None:
    content = VALID_INI + "\n[profile ]\nproject = OTHER\npermission = write\n"
    path = _write(tmp_path, content)

    with pytest.raises(ConfigError):
        load_config(path)


def test_config_not_found_exits_with_sample(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    missing_path = tmp_path / "does-not-exist"

    with pytest.raises(SystemExit) as excinfo:
        load_config(missing_path)

    assert excinfo.value.code == 1
    captured = capsys.readouterr()
    assert "設定ファイルが見つかりません" in captured.err
    assert "[default]" in captured.err
    assert "writer_api_key_ref" not in captured.err
    assert "mcp_url" in captured.err
    assert "writer_browser_profile" in captured.err


def test_bswitch_config_env_overrides_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = _write(tmp_path, VALID_INI)
    monkeypatch.setenv("BSWITCH_CONFIG", str(path))

    assert get_config_path() == path
    config = load_config()
    assert config.default.space == "test-space.backlog.com"


def test_get_config_path_defaults_without_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("BSWITCH_CONFIG", raising=False)

    assert get_config_path() == DEFAULT_CONFIG_PATH


def test_get_profile_unknown_raises_configerror(tmp_path: Path) -> None:
    path = _write(tmp_path, VALID_INI)
    config = load_config(path)

    with pytest.raises(ConfigError):
        config.get_profile("nope")


# -- マスターの OAuth の設定 (テストケース 1〜3) -----------------------------


def test_oauth_client_refs_are_optional(tmp_path: Path) -> None:
    config = load_config(_write(tmp_path, VALID_INI))

    assert config.default.oauth_client_id_ref is None
    assert config.default.oauth_client_secret_ref is None


def test_oauth_client_refs_are_read_as_is(tmp_path: Path) -> None:
    content = VALID_INI.replace(
        "default_duration = 8h\n",
        "default_duration = 8h\n"
        "oauth_client_id_ref = op://Vault/bswitch app/client id\n"
        "oauth_client_secret_ref = op://Vault/bswitch app/client secret\n",
    )

    config = load_config(_write(tmp_path, content))

    assert config.default.oauth_client_id_ref == "op://Vault/bswitch app/client id"
    assert config.default.oauth_client_secret_ref == "op://Vault/bswitch app/client secret"


@pytest.mark.parametrize("key", ["oauth_client_id_ref", "oauth_client_secret_ref"])
def test_oauth_client_ref_without_op_scheme_raises_without_value(tmp_path: Path, key: str) -> None:
    content = VALID_INI.replace("default_duration = 8h\n", f"default_duration = 8h\n{key} = raw-secret-value\n")

    with pytest.raises(ConfigError) as exc_info:
        load_config(_write(tmp_path, content))

    message = str(exc_info.value)
    assert key in message
    assert "op://" in message
    assert "raw-secret-value" not in message


def test_oauth_callback_port_defaults_to_5034(tmp_path: Path) -> None:
    config = load_config(_write(tmp_path, VALID_INI))

    assert config.default.oauth_callback_port == 5034


def test_oauth_callback_port_is_used_as_written(tmp_path: Path) -> None:
    content = VALID_INI.replace("default_duration = 8h\n", "default_duration = 8h\noauth_callback_port = 5099\n")

    config = load_config(_write(tmp_path, content))

    assert config.default.oauth_callback_port == 5099


@pytest.mark.parametrize("value", ["abc", "0", "65536", "-1", "50.5"])
def test_invalid_oauth_callback_port_raises_configerror(tmp_path: Path, value: str) -> None:
    content = VALID_INI.replace("default_duration = 8h\n", f"default_duration = 8h\noauth_callback_port = {value}\n")

    with pytest.raises(ConfigError, match="oauth_callback_port"):
        load_config(_write(tmp_path, content))
