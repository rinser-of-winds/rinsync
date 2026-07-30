"""The local SQLite mirror of employee data."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable
from contextlib import closing
from pathlib import Path
from typing import Any

import pandas as pd

from employee_sync.models import Employee

TABLE = "employees"

SCHEMA = f"""
CREATE TABLE IF NOT EXISTS {TABLE} (
    employee_id  TEXT PRIMARY KEY,
    username     TEXT,
    email        TEXT,
    display_name TEXT,
    department   TEXT,
    title        TEXT,
    manager_id   TEXT,
    cost_center  TEXT,
    active       INTEGER NOT NULL DEFAULT 1,
    updated_at   TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS employees_username_idx ON {TABLE} (username);
"""

COLUMNS = Employee.field_names()


class SqliteStore:
    """Read/write access to the mirror; every write is a single transaction."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)

    def connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        return connection

    def initialize(self) -> None:
        with closing(self.connect()) as connection, connection:
            connection.executescript(SCHEMA)

    def upsert(self, employees: Iterable[Employee]) -> int:
        """Insert or update employees, keyed on employee_id. Returns rows written."""
        rows = [
            tuple(
                int(value) if isinstance(value, bool) else value
                for value in (employee.as_dict()[column] for column in COLUMNS)
            )
            for employee in employees
        ]
        if not rows:
            return 0
        placeholders = ", ".join("?" for _ in COLUMNS)
        assignments = ", ".join(f"{column} = excluded.{column}" for column in COLUMNS[1:])
        statement = (
            f"INSERT INTO {TABLE} ({', '.join(COLUMNS)}) VALUES ({placeholders}) "
            f"ON CONFLICT(employee_id) DO UPDATE SET {assignments}, "
            "updated_at = datetime('now')"
        )
        with closing(self.connect()) as connection, connection:
            connection.executemany(statement, rows)
        return len(rows)

    def deactivate_missing(self, seen_ids: Iterable[str]) -> int:
        """Mark employees absent from the upstream systems as inactive."""
        ids = list(dict.fromkeys(seen_ids))
        if not ids:
            return 0
        placeholders = ", ".join("?" for _ in ids)
        with closing(self.connect()) as connection, connection:
            cursor = connection.execute(
                f"UPDATE {TABLE} SET active = 0, updated_at = datetime('now') "
                f"WHERE active = 1 AND employee_id NOT IN ({placeholders})",
                ids,
            )
            return cursor.rowcount

    def frame(self) -> pd.DataFrame:
        """The whole mirror as a DataFrame indexed by employee_id."""
        with closing(self.connect()) as connection:
            frame = pd.read_sql_query(
                f"SELECT {', '.join(COLUMNS)} FROM {TABLE}", connection
            )
        return normalize(frame)

    def employees(self) -> list[Employee]:
        return [Employee.from_mapping(row) for row in records(self.frame())]


def normalize(frame: pd.DataFrame) -> pd.DataFrame:
    """Give a frame the canonical column set, dtypes and index."""
    for column in COLUMNS:
        if column not in frame.columns:
            frame[column] = None
    frame = frame.loc[:, COLUMNS].copy()
    frame["active"] = frame["active"].map(lambda value: True if pd.isna(value) else bool(value))
    for column in COLUMNS:
        if column != "active":
            frame[column] = frame[column].astype("string")
    return frame.set_index("employee_id").sort_index()


def records(frame: pd.DataFrame) -> list[dict[str, Any]]:
    """Rows as plain dicts, with pandas' missing-value markers turned back into None."""
    return [
        {str(column): None if pd.isna(value) else value for column, value in row.items()}
        for row in frame.reset_index().to_dict(orient="records")
    ]


def to_frame(employees: Iterable[Employee]) -> pd.DataFrame:
    return normalize(pd.DataFrame([employee.as_dict() for employee in employees], columns=COLUMNS))
