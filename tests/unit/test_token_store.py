"""token_store.py の単体テスト (テストケース 4〜6)。"""

from __future__ import annotations

from collections.abc import Callable

import keyring
import pytest

from bswitch import token_store
from bswitch.token_store import Tokens

from .conftest import LockedKeyring, MemoryKeyring

SPACE = "test-space.backlog.com"
TOKENS = Tokens(access_token="access-AAA", refresh_token="refresh-RRR", expires_at=1_900_000_000.0)


def test_saved_tokens_can_be_loaded_back() -> None:
    token_store.save_tokens(SPACE, TOKENS)

    assert token_store.load_tokens(SPACE) == TOKENS


def test_tokens_of_another_space_are_not_returned() -> None:
    token_store.save_tokens("other-space.backlog.jp", TOKENS)

    assert token_store.load_tokens(SPACE) is None


def test_tokens_are_saved_under_bswitch_service_and_space_account(memory_keyring: MemoryKeyring) -> None:
    token_store.save_tokens(SPACE, TOKENS)

    assert list(memory_keyring.items) == [("bswitch", SPACE)]


def test_missing_item_is_treated_as_no_tokens() -> None:
    assert token_store.load_tokens(SPACE) is None


def test_broken_item_is_treated_as_no_tokens(memory_keyring: MemoryKeyring) -> None:
    memory_keyring.items[("bswitch", SPACE)] = "{not json"
    assert token_store.load_tokens(SPACE) is None

    memory_keyring.items[("bswitch", SPACE)] = '{"access_token": "x"}'
    assert token_store.load_tokens(SPACE) is None


def test_delete_tokens_removes_item_and_is_idempotent() -> None:
    token_store.save_tokens(SPACE, TOKENS)

    token_store.delete_tokens(SPACE)
    token_store.delete_tokens(SPACE)

    assert token_store.load_tokens(SPACE) is None


@pytest.mark.parametrize(
    ("operation", "message"),
    [
        (lambda: token_store.load_tokens(SPACE), "読めませんでした"),
        (lambda: token_store.save_tokens(SPACE, TOKENS), "保存できませんでした"),
        (lambda: token_store.delete_tokens(SPACE), "削除できませんでした"),
    ],
)
def test_keyring_errors_become_token_store_error_without_details(operation: Callable[[], object], message: str) -> None:
    keyring.set_keyring(LockedKeyring())

    with pytest.raises(token_store.TokenStoreError, match=message) as exc_info:
        operation()

    assert "backend-detail-should-not-leak" not in str(exc_info.value)
    assert "access-AAA" not in str(exc_info.value)


def test_tokens_repr_does_not_contain_token_values() -> None:
    text = repr(TOKENS) + str(TOKENS)

    assert "access-AAA" not in text
    assert "refresh-RRR" not in text
