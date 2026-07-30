"""Connection configuration, read from the environment (optionally from a .env file).

Only endpoints and secrets live here; *what* to read from LDAP and MSSQL is declared in
the criteria file (see `employee_sync.criteria`).
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

DEFAULT_CRITERIA_FILE = "sync.toml"


class ConfigError(RuntimeError):
    """A required configuration value is missing or malformed."""


def load_dotenv(path: str | Path = ".env") -> None:
    """Populate os.environ from a KEY=VALUE file, without overriding real env vars."""
    file = Path(path)
    if not file.is_file():
        return
    for raw in file.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        os.environ.setdefault(key.strip(), value.strip().strip("\"'"))


def _required(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise ConfigError(f"missing required environment variable {name}")
    return value


@dataclass(frozen=True, slots=True)
class LdapConfig:
    """Where and how to bind; searches themselves come from the criteria file."""

    uri: str
    bind_dn: str
    password: str
    base_dn: str
    ca_certs_file: str | None = None

    @classmethod
    def from_env(cls) -> LdapConfig:
        return cls(
            uri=_required("LDAP_URI"),
            bind_dn=_required("LDAP_BIND_DN"),
            password=_required("LDAP_PASSWORD"),
            base_dn=_required("LDAP_BASE_DN"),
            ca_certs_file=os.environ.get("LDAP_CA_CERTS") or None,
        )


@dataclass(frozen=True, slots=True)
class HrConfig:
    odbc_dsn: str
    user: str | None = None
    password: str | None = None

    @classmethod
    def from_env(cls) -> HrConfig:
        dsn = _required("HR_ODBC_DSN")
        if "encrypt=yes" not in dsn.lower():
            raise ConfigError("HR_ODBC_DSN must request an encrypted connection (Encrypt=yes)")
        return cls(
            odbc_dsn=dsn,
            user=os.environ.get("HR_USER") or None,
            password=os.environ.get("HR_PASSWORD") or None,
        )


@dataclass(frozen=True, slots=True)
class GraphQLConfig:
    url: str
    token: str | None = None
    timeout: float = 30.0

    @classmethod
    def from_env(cls) -> GraphQLConfig:
        return cls(
            url=_required("GRAPHQL_URL"),
            token=os.environ.get("GRAPHQL_TOKEN") or None,
            timeout=float(os.environ.get("GRAPHQL_TIMEOUT", "30")),
        )


@dataclass(frozen=True, slots=True)
class Config:
    sqlite_path: Path
    criteria_path: Path
    ldap: LdapConfig | None
    hr: HrConfig | None
    graphql: GraphQLConfig | None

    @classmethod
    def from_env(
        cls,
        *,
        need_ldap: bool,
        need_hr: bool,
        need_graphql: bool,
        criteria_path: str | Path | None = None,
    ) -> Config:
        return cls(
            sqlite_path=Path(os.environ.get("SQLITE_PATH", "employees.db")),
            criteria_path=Path(
                criteria_path or os.environ.get("CRITERIA_FILE", DEFAULT_CRITERIA_FILE)
            ),
            ldap=LdapConfig.from_env() if need_ldap else None,
            hr=HrConfig.from_env() if need_hr else None,
            graphql=GraphQLConfig.from_env() if need_graphql else None,
        )
