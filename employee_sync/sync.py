"""The sync engine: LDAP + HR -> temporal SQLite mirror -> GraphQL.

HR is the system of record for employment and org facts, LDAP for identity attributes,
so records are merged with HR first and LDAP only filling fields HR left empty. Tables
are processed parents-first (departments, employees, positions) and every write goes
through the mirror's temporal versioning, which is also what the GraphQL push diffs
against -- so a push only carries genuine changes.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field

import pandas as pd

from employee_sync.graphql import GraphQLClient
from employee_sync.models import Record
from employee_sync.schema import TABLES, TableSpec
from employee_sync.sources.base import RecordSource
from employee_sync.store import ChangeCounts, SqliteStore, normalize, records, to_frame


@dataclass(frozen=True, slots=True)
class PullResult:
    fetched: int = 0
    changes: ChangeCounts = field(default_factory=ChangeCounts)


@dataclass(frozen=True, slots=True)
class PushResult:
    changed: int = 0
    pushed: int = 0


def merge(spec: TableSpec, ranked: Sequence[Iterable[Record]]) -> list[Record]:
    """Combine sources of one table; earlier sources win, later ones fill gaps only."""
    frames = [to_frame(spec, rows) for rows in ranked]
    if not frames:
        return []
    combined = frames[0]
    for fill in frames[1:]:
        index = combined.index.union(fill.index)
        combined = combined.reindex(index).combine_first(fill.reindex(index))
    return to_records(spec, normalize(spec, combined.reset_index()))


def diff(spec: TableSpec, local: pd.DataFrame, remote: pd.DataFrame) -> list[Record]:
    """Records that are new or differ remotely, taking the local mirror as truth."""
    aligned = remote.reindex(local.index)
    # A comparison against a missing value yields NA; that means "only one side has a
    # value", which is a difference -- while two missing values are already equal.
    unequal = (local.ne(aligned) & ~(local.isna() & aligned.isna())).fillna(True)
    return to_records(spec, local.loc[unequal.any(axis=1)])


def to_records(spec: TableSpec, frame: pd.DataFrame) -> list[Record]:
    return [spec.record.from_mapping(row) for row in records(frame)]


class Synchronizer:
    """Coordinates the two halves of a sync run over all mirror tables."""

    def __init__(
        self,
        store: SqliteStore,
        sources: dict[str, Sequence[RecordSource]] | None = None,
        graphql: GraphQLClient | None = None,
    ) -> None:
        self._store = store
        self._sources = sources or {}
        self._graphql = graphql

    def tables(self, only: str | None = None) -> list[TableSpec]:
        return [spec for spec in TABLES if only is None or spec.name == only]

    def pull(
        self, *, close_missing: bool = True, only: str | None = None
    ) -> dict[str, PullResult]:
        """Refresh the mirror from LDAP and the HR database, one table at a time."""
        self._store.initialize()
        results: dict[str, PullResult] = {}
        for spec in self.tables(only):
            sources = self._sources.get(spec.name, ())
            if not sources:
                continue
            ranked = [list(source.fetch()) for source in sources]
            merged = merge(spec, ranked)
            results[spec.name] = PullResult(
                fetched=sum(len(rows) for rows in ranked),
                changes=self._store.apply(spec, merged, close_missing=close_missing),
            )
        return results

    def push(self, *, dry_run: bool = False, only: str | None = None) -> dict[str, PushResult]:
        """Send everything the remote GraphQL interface does not already agree with."""
        if self._graphql is None:
            raise ValueError("push requires a configured GraphQL client")
        results: dict[str, PushResult] = {}
        for spec in self.tables(only):
            local = self._store.frame(spec)
            remote = to_frame(spec, self._graphql.fetch(spec))
            changed = diff(spec, local, remote)
            pushed = 0
            if changed and not dry_run:
                pushed = self._graphql.upsert(spec, changed)
            results[spec.name] = PushResult(changed=len(changed), pushed=pushed)
        return results
