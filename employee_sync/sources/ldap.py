"""Read employees from LDAP using the official ldap3 client.

The connection is always encrypted: either LDAPS (ldaps:// URI) or StartTLS on a plain
connection, with server certificate validation delegated to the standard-library ssl
module through ldap3's Tls wrapper.
"""

from __future__ import annotations

import ssl
from collections.abc import Iterator
from typing import Any

from ldap3 import SIMPLE, Connection, Server, Tls

from employee_sync.config import LdapConfig
from employee_sync.models import Employee

ATTRIBUTE_MAP: dict[str, str] = {
    "employeeNumber": "employee_id",
    "uid": "username",
    "mail": "email",
    "displayName": "display_name",
    "department": "department",
    "title": "title",
}


class LdapSource:
    """Identity attributes as maintained in the directory."""

    name = "ldap"

    def __init__(self, config: LdapConfig) -> None:
        self._config = config

    def fetch(self) -> Iterator[Employee]:
        connection = self._open()
        try:
            entries = connection.extend.standard.paged_search(
                search_base=self._config.base_dn,
                search_filter=self._config.search_filter,
                attributes=list(ATTRIBUTE_MAP),
                paged_size=self._config.page_size,
                generator=True,
            )
            for entry in entries:
                employee = self._to_employee(entry)
                if employee is not None:
                    yield employee
        finally:
            connection.unbind()

    def _open(self) -> Connection:
        config = self._config
        tls = Tls(
            validate=ssl.CERT_REQUIRED,
            version=ssl.PROTOCOL_TLS_CLIENT,
            ca_certs_file=config.ca_certs_file,
        )
        use_ldaps = config.uri.lower().startswith("ldaps://")
        server = Server(config.uri, use_ssl=use_ldaps, tls=tls, get_info=None)
        connection = Connection(
            server,
            user=config.bind_dn,
            password=config.password,
            authentication=SIMPLE,
            raise_exceptions=True,
        )
        if not use_ldaps:
            connection.open()
            connection.start_tls()
        connection.bind()
        return connection

    @staticmethod
    def _to_employee(entry: dict[str, Any]) -> Employee | None:
        if entry.get("type") != "searchResEntry":
            return None
        attributes = entry.get("attributes", {})
        row = {field: _single(attributes.get(key)) for key, field in ATTRIBUTE_MAP.items()}
        if not row.get("employee_id"):
            return None
        return Employee.from_mapping(row)


def _single(value: Any) -> str | None:
    """LDAP attributes are multi-valued; keep the first non-empty value."""
    if isinstance(value, (list, tuple)):
        value = value[0] if value else None
    if value is None:
        return None
    text = value.decode("utf-8") if isinstance(value, bytes) else str(value)
    return text.strip() or None
