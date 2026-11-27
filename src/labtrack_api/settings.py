"""Settings, read once from the environment when the API starts.

LABTRACK_DSN             PostgreSQL connection string (the same variable the `labtrack` command uses)
LABTRACK_API_KEYS        name:scope:key, separated by commas; scope is read or write
LABTRACK_API_AUTH        on (default) or off: "off" lets everyone do everything, for local experiments only
LABTRACK_API_READ_ROLE   database role the read path runs as   (default labtrack_reader; empty = no SET ROLE)
LABTRACK_API_WRITE_ROLE  database role the write path runs as  (default labtrack_writer; empty = no SET ROLE)
LABTRACK_API_POOL_MAX    most connections each of the two pools opens (default 8)
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping
from dataclasses import dataclass

DEFAULT_DSN = "postgresql://labtrack:labtrack@localhost:5432/labtrack"
DEFAULT_READ_ROLE = "labtrack_reader"
DEFAULT_WRITE_ROLE = "labtrack_writer"
MIN_KEY_LENGTH = 16

_NAME = re.compile(r"^[a-z0-9_-]{1,30}$")
_ROLE = re.compile(r"^[a-z_][a-z0-9_]{0,62}$")


class SettingsError(Exception):
    """The configuration is wrong; the message says which variable and what to do."""


@dataclass(frozen=True)
class ApiKey:
    """A key that may call the API. Only its SHA-256 is kept, never the key itself."""

    name: str
    scope: str  # "read" or "write" (write includes read)
    digest: bytes


@dataclass(frozen=True)
class Settings:
    dsn: str = DEFAULT_DSN
    keys: tuple[ApiKey, ...] = ()
    auth: bool = True
    read_role: str | None = DEFAULT_READ_ROLE
    write_role: str | None = DEFAULT_WRITE_ROLE
    pool_max: int = 8

    def __post_init__(self) -> None:
        if self.auth and not self.keys:
            raise SettingsError(
                "no API key is configured. Set LABTRACK_API_KEYS=name:scope:key (scope: read or write; a key has at "
                f"least {MIN_KEY_LENGTH} characters). To make a key:\n"
                '  python -c "import secrets; print(secrets.token_urlsafe(24))"      (Windows: py -c ...)\n'
                "or set LABTRACK_API_AUTH=off to run without authentication on your own computer."
            )
        if self.pool_max < 1:
            raise SettingsError("LABTRACK_API_POOL_MAX must be at least 1")

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> Settings:
        auth_text = env.get("LABTRACK_API_AUTH", "on").strip().lower()
        if auth_text not in ("on", "off"):
            raise SettingsError(f"LABTRACK_API_AUTH must be on or off, not {auth_text!r}")
        try:
            pool_max = int(env.get("LABTRACK_API_POOL_MAX", "8"))
        except ValueError:
            raise SettingsError("LABTRACK_API_POOL_MAX must be a whole number") from None
        return cls(
            dsn=env.get("LABTRACK_DSN") or DEFAULT_DSN,
            keys=parse_keys(env.get("LABTRACK_API_KEYS", "")),
            auth=auth_text == "on",
            read_role=_role(env, "LABTRACK_API_READ_ROLE", DEFAULT_READ_ROLE),
            write_role=_role(env, "LABTRACK_API_WRITE_ROLE", DEFAULT_WRITE_ROLE),
            pool_max=pool_max,
        )


def _role(env: Mapping[str, str], variable: str, default: str) -> str | None:
    """A role name, None when the variable is set to nothing (then the API does not switch roles)."""
    if variable not in env:
        return default
    value = env[variable].strip()
    if not value:
        return None
    if not _ROLE.match(value):
        raise SettingsError(f"{variable}={value!r} is not a plain role name (letters, digits and underscores)")
    return value


def parse_keys(text: str) -> tuple[ApiKey, ...]:
    """Parse 'name:scope:key,name:scope:key'. A key may contain colons but not commas."""
    keys: list[ApiKey] = []
    for position, item in enumerate((part.strip() for part in text.split(",")), start=1):
        if not item:
            continue
        pieces = item.split(":", 2)
        if len(pieces) != 3:
            # The entry itself is not quoted: it may be a key that lost its "name:scope:" prefix.
            raise SettingsError(f"LABTRACK_API_KEYS: entry {position} is not name:scope:key")
        name, scope, secret = pieces
        if not _NAME.match(name):
            raise SettingsError(f"LABTRACK_API_KEYS: the name {name!r} must be 1 to 30 of a-z, 0-9, _ or -")
        if scope not in ("read", "write"):
            raise SettingsError(f"LABTRACK_API_KEYS: the scope of {name!r} must be read or write, not {scope!r}")
        if len(secret) < MIN_KEY_LENGTH:
            raise SettingsError(f"LABTRACK_API_KEYS: the key of {name!r} is shorter than {MIN_KEY_LENGTH} characters")
        digest = hashlib.sha256(secret.encode()).digest()
        if any(k.name == name for k in keys):
            raise SettingsError(f"LABTRACK_API_KEYS: the name {name!r} appears twice")
        if any(k.digest == digest for k in keys):
            raise SettingsError(f"LABTRACK_API_KEYS: {name!r} has the same key as another entry")
        keys.append(ApiKey(name, scope, digest))
    return tuple(keys)
