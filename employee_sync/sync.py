"""The sync engine: LDAP + HR -> SQLite mirror -> GraphQL.

HR is the system of record for employment facts, LDAP for identity attributes; the
merge below therefore lets LDAP fill in (but never overwrite) HR values. The mirror is
the single source the GraphQL push diffs against, so a push only sends real changes.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

import pandas as pd

from employee_sync.graphql import GraphQLClient
from employee_sync.models import Employee
from employee_sync.sources.base import EmployeeSource
from employee_sync.store import SqliteStore, normalize, records, to_frame


@dataclass(frozen=True, slots=True)
class PullResult:
    fetched: int
    written: int
    deactivated: int


@dataclass(frozen=True, slots=True)
class PushResult:
    changed: int
    pushed: int


def merge(primary: Iterable[Employee], secondary: Iterable[Employee]) -> list[Employee]:
    """Combine two sources; `primary` wins, `secondary` only fills empty fields."""
    base = to_frame(primary)
    fill = to_frame(secondary)
    combined = base.reindex(base.index.union(fill.index))
    combined = combined.combine_first(fill.reindex(combined.index))
    combined = normalize(combined.reset_index())
    return _to_employees(combined)


def diff(local: pd.DataFrame, remote: pd.DataFrame) -> list[Employee]:
    """Employees that are new or differ remotely, taking the local mirror as truth."""
    aligned = remote.reindex(local.index)
    unequal = (local != aligned) & ~(local.isna() & aligned.isna())
    return _to_employees(local.loc[unequal.any(axis=1)])


def _to_employees(frame: pd.DataFrame) -> list[Employee]:
    return [Employee.from_mapping(record) for record in records(frame)]


class Synchronizer:
    """Coordinates the two halves of a sync run."""

    def __init__(
        self,
        store: SqliteStore,
        ldap: EmployeeSource | None = None,
        hr: EmployeeSource | None = None,
        graphql: GraphQLClient | None = None,
    ) -> None:
        self._store = store
        self._ldap = ldap
        self._hr = hr
        self._graphql = graphql

    def pull(self, *, deactivate_missing: bool = True) -> PullResult:
        """Refresh the SQLite mirror from LDAP and the HR database."""
        hr_records = list(self._hr.fetch()) if self._hr is not None else []
        ldap_records = list(self._ldap.fetch()) if self._ldap is not None else []
        employees = merge(hr_records, ldap_records)
        self._store.initialize()
        written = self._store.upsert(employees)
        deactivated = 0
        if deactivate_missing and employees:
            deactivated = self._store.deactivate_missing(
                employee.employee_id for employee in employees
            )
        return PullResult(
            fetched=len(hr_records) + len(ldap_records),
            written=written,
            deactivated=deactivated,
        )

    def push(self, *, dry_run: bool = False) -> PushResult:
        """Send everything the remote GraphQL interface does not already agree with."""
        if self._graphql is None:
            raise ValueError("push requires a configured GraphQL client")
        local = self._store.frame()
        remote = to_frame(self._graphql.fetch_employees())
        changed = diff(local, remote)
        if dry_run or not changed:
            return PushResult(changed=len(changed), pushed=0)
        return PushResult(changed=len(changed), pushed=self._graphql.upsert_employees(changed))
