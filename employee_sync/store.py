"""The local SQLite mirror: temporal (valid_from / valid_to) storage of every table."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable, Sequence
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pandas as pd

from employee_sync.models import Record
from employee_sync.schema import (
    AS_OF_PREDICATE,
    CYCLE_QUERY,
    DDL,
    TABLES,
    VALID_FROM,
    VALID_TO,
    TableSpec,
)


@dataclass(frozen=True, slots=True)
class ChangeCounts:
    """What one `apply` did to a table, in versions rather than rows."""

    opened: int = 0
    superseded: int = 0
    closed: int = 0

    def __add__(self, other: ChangeCounts) -> ChangeCounts:
        return ChangeCounts(
            opened=self.opened + other.opened,
            superseded=self.superseded + other.superseded,
            closed=self.closed + other.closed,
        )


def now() -> str:
    """A single timestamp format is used for every temporal bound, UTC and sortable."""
    return datetime.now(UTC).isoformat(timespec="microseconds")


def _stored(value: Any) -> Any:
    if isinstance(value, bool):
        return int(value)
    if value is None or isinstance(value, (int, float, str, bytes)):
        return value
    return str(value)


class SqliteStore:
    """Read/write access to the mirror. Writes never overwrite: they close and reopen."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)

    def connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        return connection

    def initialize(self) -> None:
        with closing(self.connect()) as connection, connection:
            self._add_new_columns(connection)
            connection.executescript(DDL)

    @staticmethod
    def _add_new_columns(connection: sqlite3.Connection) -> None:
        """Bring a mirror created by an older version up to the current column set."""
        for spec in TABLES:
            present = {
                str(row["name"])
                for row in connection.execute(f"PRAGMA table_info({spec.name})")
            }
            if not present:
                continue
            for column in spec.columns:
                if column not in present:
                    connection.execute(
                        f"ALTER TABLE {spec.name} "
                        f"ADD COLUMN {column} {spec.column_type(column)}"
                    )

    def apply(
        self,
        spec: TableSpec,
        incoming: Iterable[Record],
        *,
        close_missing: bool = True,
        timestamp: str | None = None,
    ) -> ChangeCounts:
        """Version `incoming` into `spec`'s table.

        New keys open a version, changed attributes close the old version and open a new
        one at the same instant, unchanged rows are left completely untouched, and keys
        that vanished upstream are closed when `close_missing` is set.
        """
        moment = timestamp or now()
        rows = {self._key_of(spec, record): record for record in incoming}
        with closing(self.connect()) as connection, connection:
            open_versions = self._open_versions(connection, spec)
            to_open: list[Record] = []
            superseded: list[tuple[str, ...]] = []
            for key, record in rows.items():
                stored = open_versions.get(key)
                values = self._attributes_of(spec, record)
                if stored is None:
                    to_open.append(record)
                elif stored != values:
                    superseded.append(key)
                    to_open.append(record)
            vanished = [key for key in open_versions if key not in rows] if close_missing else []

            self._close(connection, spec, superseded + vanished, moment)
            self._open(connection, spec, to_open, moment)
        return ChangeCounts(
            opened=len(to_open), superseded=len(superseded), closed=len(vanished)
        )

    def close_all(self, spec: TableSpec, timestamp: str | None = None) -> int:
        """Close every open version of a table, e.g. when retiring a whole source."""
        with closing(self.connect()) as connection, connection:
            keys = list(self._open_versions(connection, spec))
            self._close(connection, spec, keys, timestamp or now())
        return len(keys)

    def frame(self, spec: TableSpec, as_of: str | None = None) -> pd.DataFrame:
        """The table's state now, or as it was at `as_of`, indexed by business key."""
        columns = ", ".join(spec.columns)
        with closing(self.connect()) as connection:
            if as_of is None:
                frame = pd.read_sql_query(
                    f"SELECT {columns} FROM {spec.current_view}", connection
                )
            else:
                frame = pd.read_sql_query(
                    f"SELECT {columns} FROM {spec.name} WHERE {AS_OF_PREDICATE}",
                    connection,
                    params={"as_of": as_of},
                )
        return normalize(spec, frame)

    def history(self, spec: TableSpec, **key: str) -> pd.DataFrame:
        """Every version of a table, or of one business key, oldest first."""
        columns = ", ".join((*spec.columns, VALID_FROM, VALID_TO))
        where = " AND ".join(f"{column} = :{column}" for column in key)
        query = f"SELECT {columns} FROM {spec.name}"
        if where:
            query += f" WHERE {where}"
        with closing(self.connect()) as connection:
            return pd.read_sql_query(
                f"{query} ORDER BY {', '.join((*spec.key, VALID_FROM))}",
                connection,
                params=dict(key),
            )

    def records(self, spec: TableSpec, as_of: str | None = None) -> list[Record]:
        return [spec.record.from_mapping(row) for row in records(self.frame(spec, as_of))]

    def directory(self) -> pd.DataFrame:
        """The flattened employee/department/manager view over the open versions."""
        with closing(self.connect()) as connection:
            return pd.read_sql_query("SELECT * FROM employee_directory_current", connection)

    def hierarchy_cycles(self) -> list[str]:
        """Departments that are their own ancestor; empty for a well-formed tree."""
        with closing(self.connect()) as connection:
            return [str(row[0]) for row in connection.execute(CYCLE_QUERY)]

    @staticmethod
    def _key_of(spec: TableSpec, record: Record) -> tuple[str, ...]:
        values = record.as_dict()
        return tuple(str(values[column]) for column in spec.key)

    @staticmethod
    def _attributes_of(spec: TableSpec, record: Record) -> tuple[Any, ...]:
        values = record.as_dict()
        return tuple(_stored(values[column]) for column in spec.attributes)

    @staticmethod
    def _open_versions(
        connection: sqlite3.Connection, spec: TableSpec
    ) -> dict[tuple[str, ...], tuple[Any, ...]]:
        cursor = connection.execute(
            f"SELECT {', '.join(spec.columns)} FROM {spec.name} WHERE {VALID_TO} IS NULL"
        )
        key_size = len(spec.key)
        return {
            tuple(str(value) for value in row[:key_size]): tuple(row[key_size:])
            for row in cursor
        }

    @staticmethod
    def _close(
        connection: sqlite3.Connection,
        spec: TableSpec,
        keys: Sequence[tuple[str, ...]],
        moment: str,
    ) -> None:
        if not keys:
            return
        predicate = " AND ".join(f"{column} = ?" for column in spec.key)
        connection.executemany(
            f"UPDATE {spec.name} SET {VALID_TO} = ? "
            f"WHERE {VALID_TO} IS NULL AND {predicate}",
            [(moment, *key) for key in keys],
        )

    @staticmethod
    def _open(
        connection: sqlite3.Connection,
        spec: TableSpec,
        rows: Sequence[Record],
        moment: str,
    ) -> None:
        if not rows:
            return
        columns = (*spec.columns, VALID_FROM)
        placeholders = ", ".join("?" for _ in columns)
        connection.executemany(
            f"INSERT INTO {spec.name} ({', '.join(columns)}) VALUES ({placeholders})",
            [
                tuple(_stored(row.as_dict()[column]) for column in spec.columns) + (moment,)
                for row in rows
            ],
        )


def normalize(spec: TableSpec, frame: pd.DataFrame) -> pd.DataFrame:
    """Give a frame the table's column set, dtypes and index."""
    for column in spec.columns:
        if column not in frame.columns:
            frame[column] = None
    frame = frame.loc[:, list(spec.columns)].copy()
    booleans = spec.booleans
    for column in spec.columns:
        if column in booleans:
            default = column == "active"
            frame[column] = frame[column].map(
                lambda value, default=default: default if pd.isna(value) else bool(value)
            )
        else:
            frame[column] = frame[column].astype("string")
    return frame.set_index(list(spec.key)).sort_index()


def to_frame(spec: TableSpec, rows: Iterable[Record]) -> pd.DataFrame:
    return normalize(
        spec, pd.DataFrame([row.as_dict() for row in rows], columns=list(spec.columns))
    )


def records(frame: pd.DataFrame) -> list[dict[str, Any]]:
    """Rows as plain dicts, with pandas' missing-value markers turned back into None."""
    return [
        {str(column): None if pd.isna(value) else value for column, value in row.items()}
        for row in frame.reset_index().to_dict(orient="records")
    ]


__all__ = [
    "ChangeCounts",
    "SqliteStore",
    "TABLES",
    "normalize",
    "now",
    "records",
    "to_frame",
]
