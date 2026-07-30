"""Read employees from the HR database (MSSQL).

`OdbcHrSource` talks to MSSQL through pyodbc; the generic `HrSource` accepts any
DB-API connection factory, which keeps the sync engine driver-agnostic and testable.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from typing import Any, Protocol

import pyodbc

from employee_sync.config import HrConfig
from employee_sync.models import Employee

QUERY = """
SELECT
    CAST(e.EmployeeNumber AS NVARCHAR(64)) AS employee_id,
    e.LoginName                            AS username,
    e.WorkEmail                            AS email,
    e.FullName                             AS display_name,
    d.Name                                 AS department,
    e.JobTitle                             AS title,
    CAST(e.ManagerNumber AS NVARCHAR(64))  AS manager_id,
    e.CostCenter                           AS cost_center,
    CASE WHEN e.TerminationDate IS NULL THEN 1 ELSE 0 END AS active
FROM dbo.Employee AS e
LEFT JOIN dbo.Department AS d ON d.DepartmentId = e.DepartmentId
"""


class DbapiConnection(Protocol):
    """The slice of PEP 249 this module relies on."""

    def cursor(self) -> Any: ...

    def close(self) -> None: ...


class HrSource:
    """HR facts (employment status, org data) read over any DB-API connection."""

    name = "hr"

    def __init__(
        self,
        connect: Callable[[], DbapiConnection],
        query: str = QUERY,
    ) -> None:
        self._connect = connect
        self._query = query

    def fetch(self) -> Iterator[Employee]:
        connection = self._connect()
        try:
            cursor = connection.cursor()
            cursor.execute(self._query)
            columns = [column[0] for column in cursor.description]
            for row in cursor:
                record = dict(zip(columns, row, strict=True))
                if not record.get("employee_id"):
                    continue
                record["active"] = bool(record.get("active", 1))
                yield Employee.from_mapping(record)
        finally:
            connection.close()


class OdbcHrSource(HrSource):
    """HrSource wired to MSSQL through pyodbc."""

    def __init__(self, config: HrConfig, query: str = QUERY) -> None:
        super().__init__(connect=lambda: _odbc_connect(config), query=query)


def _odbc_connect(config: HrConfig) -> DbapiConnection:
    parts = [config.odbc_dsn.rstrip(";")]
    if config.user:
        parts.append(f"UID={config.user}")
    if config.password:
        parts.append(f"PWD={config.password}")
    connection: DbapiConnection = pyodbc.connect(";".join(parts))
    return connection
