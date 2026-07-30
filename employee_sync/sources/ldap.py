"""Read mirror records from LDAP using the official ldap3 client.

The connection is always encrypted: either LDAPS (`ldaps://` URI) or StartTLS on a plain
connection, with certificate validation delegated to the standard-library ssl module
through ldap3's Tls wrapper. Which entries are read, and which attributes map to which
mirror column, comes from the criteria file rather than from this module.
"""

from __future__ import annotations

import ssl
from collections.abc import Iterator
from typing import Any

from ldap3 import SIMPLE, Connection, Server, Tls

from employee_sync.config import LdapConfig
from employee_sync.criteria import LdapSearch
from employee_sync.models import Record


class LdapSource:
    """One configured directory search, yielding records of a single mirror table."""

    name = "ldap"

    def __init__(self, config: LdapConfig, search: LdapSearch, record: type[Record]) -> None:
        if not search.base_dn:
            raise ValueError(f"LDAP search for {record.__name__} has no base_dn")
        self._config = config
        self._search = search
        self._record = record
        self._key = record.field_names()[0]

    def fetch(self) -> Iterator[Record]:
        connection = self._open()
        try:
            entries = connection.extend.standard.paged_search(
                search_base=self._search.base_dn,
                search_filter=self._search.search_filter,
                attributes=list(self._search.attributes),
                paged_size=self._search.page_size,
                generator=True,
            )
            for entry in entries:
                record = self._to_record(entry)
                if record is not None:
                    yield record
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

    def _to_record(self, entry: dict[str, Any]) -> Record | None:
        if entry.get("type") != "searchResEntry":
            return None
        attributes = entry.get("attributes", {})
        row = {
            column: _single(attributes.get(attribute))
            for attribute, column in self._search.attributes.items()
        }
        if not row.get(self._key):
            return None
        return self._record.from_mapping(row)


def _single(value: Any) -> str | None:
    """LDAP attributes are multi-valued; keep the first non-empty value."""
    if isinstance(value, (list, tuple)):
        value = value[0] if value else None
    if value is None:
        return None
    text = value.decode("utf-8") if isinstance(value, bytes) else str(value)
    return text.strip() or None
