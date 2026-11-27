"""Configuration: what the environment may say, and the clear errors when it says something wrong."""

from __future__ import annotations

import pytest

from labtrack_api.settings import DEFAULT_DSN, MIN_KEY_LENGTH, Settings, SettingsError, parse_keys

pytestmark = pytest.mark.no_database

KEY = "k" * MIN_KEY_LENGTH


def test_keys_have_a_name_a_scope_and_a_secret() -> None:
    keys = parse_keys(f"alice:write:{KEY}, bob:read:{'z' * 20}")
    assert [(k.name, k.scope) for k in keys] == [("alice", "write"), ("bob", "read")]


def test_a_key_may_contain_colons_but_not_commas() -> None:
    (key,) = parse_keys("alice:write:abc:def:ghi:0123456789")
    assert key.name == "alice"
    # the digest is of everything after the second colon
    import hashlib

    assert key.digest == hashlib.sha256(b"abc:def:ghi:0123456789").digest()


def test_the_key_itself_is_not_kept() -> None:
    (key,) = parse_keys(f"alice:write:{KEY}")
    assert KEY not in repr(key)


@pytest.mark.parametrize(
    ("text", "complaint"),
    [
        (f"alice{KEY}", "entry 1 is not name:scope:key"),
        (f"alice:admin:{KEY}", "must be read or write"),
        ("alice:write:short", "shorter than"),
        (f"Alice:write:{KEY}", "must be 1 to 30"),
        (f"alice:write:{KEY},alice:read:{'y' * 20}", "appears twice"),
        (f"alice:write:{KEY},bob:read:{KEY}", "same key as another entry"),
    ],
)
def test_bad_keys_are_refused_with_the_reason(text: str, complaint: str) -> None:
    with pytest.raises(SettingsError, match=complaint):
        parse_keys(text)


def test_an_error_never_repeats_the_secret() -> None:
    secret = "do-not-print-this-secret-0123"
    for text in (secret, f"alice:admin:{secret}", f"Alice:write:{secret}", f"alice:write:{secret},bob:read:{secret}"):
        with pytest.raises(SettingsError) as info:
            parse_keys(text)
        assert secret not in str(info.value)


def test_without_a_key_the_api_refuses_to_start_unless_auth_is_off() -> None:
    with pytest.raises(SettingsError, match="LABTRACK_API_KEYS"):
        Settings.from_env({})
    settings = Settings.from_env({"LABTRACK_API_AUTH": "off"})
    assert settings.auth is False
    assert settings.keys == ()


def test_the_defaults() -> None:
    settings = Settings.from_env({"LABTRACK_API_KEYS": f"alice:write:{KEY}"})
    assert settings.dsn == DEFAULT_DSN
    assert (settings.read_role, settings.write_role) == ("labtrack_reader", "labtrack_writer")
    assert settings.pool_max == 8
    assert settings.auth is True


def test_dsn_roles_and_pool_come_from_the_environment() -> None:
    settings = Settings.from_env(
        {
            "LABTRACK_DSN": "postgresql://u:p@db:5432/lab",
            "LABTRACK_API_KEYS": f"alice:write:{KEY}",
            "LABTRACK_API_READ_ROLE": "analyst",
            "LABTRACK_API_WRITE_ROLE": "",
            "LABTRACK_API_POOL_MAX": "3",
        }
    )
    assert settings.dsn == "postgresql://u:p@db:5432/lab"
    assert settings.read_role == "analyst"
    assert settings.write_role is None  # set to nothing: the API does not switch roles
    assert settings.pool_max == 3


@pytest.mark.parametrize(
    ("variable", "value", "complaint"),
    [
        ("LABTRACK_API_AUTH", "maybe", "on or off"),
        ("LABTRACK_API_POOL_MAX", "many", "whole number"),
        ("LABTRACK_API_POOL_MAX", "0", "at least 1"),
        ("LABTRACK_API_READ_ROLE", "bobby; drop table lab.study", "plain role name"),
    ],
)
def test_bad_values_are_refused(variable: str, value: str, complaint: str) -> None:
    with pytest.raises(SettingsError, match=complaint):
        Settings.from_env({"LABTRACK_API_KEYS": f"alice:write:{KEY}", variable: value})
