"""Read mirror records from the HR database (MSSQL).

`OdbcHrSource` talks to MSSQL through pyodbc; the generic `HrSource` accepts any DB-API
connection factory, which keeps the sync engine driver-agnostic and testable. The SELECT
and its WHERE criteria come from the criteria file.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from typing import Any, Protocol

import pyodbc

from employee_sync.config import HrConfig
from employee_sync.criteria import HrQuery
from employee_sync.models import Record


class DbapiConnection(Protocol):
    """The slice of PEP 249 this module relies on."""

    def cursor(self) -> Any: ...

    def close(self) -> None: ...


class HrSource:
    """One configured HR query, yielding records of a single mirror table."""

    name = "hr"

    def __init__(
        self,
        connect: Callable[[], DbapiConnection],
        query: HrQuery,
        record: type[Record],
    ) -> None:
        self._connect = connect
        self._query = query
        self._record = record
        self._key = record.field_names()[0]
        self._booleans = record.boolean_fields()

    def fetch(self) -> Iterator[Record]:
        connection = self._connect()
        try:
            cursor = connection.cursor()
            cursor.execute(self._query.statement)
            columns = [column[0] for column in cursor.description]
            for row in cursor:
                values = dict(zip(columns, row, strict=True))
                if not values.get(self._key):
                    continue
                for column in self._booleans.intersection(values):
                    values[column] = bool(values[column])
                yield self._record.from_mapping(values)
        finally:
            connection.close()


class OdbcHrSource(HrSource):
    """HrSource wired to MSSQL through pyodbc."""

    def __init__(self, config: HrConfig, query: HrQuery, record: type[Record]) -> None:
        super().__init__(connect=odbc_connector(config), query=query, record=record)


def odbc_connector(config: HrConfig) -> Callable[[], DbapiConnection]:
    """A connection factory for the configured MSSQL instance."""

    def connect() -> DbapiConnection:
        parts = [config.odbc_dsn.rstrip(";")]
        if config.user:
            parts.append(f"UID={config.user}")
        if config.password:
            parts.append(f"PWD={config.password}")
        connection: DbapiConnection = pyodbc.connect(";".join(parts))
        return connection

    return connect
