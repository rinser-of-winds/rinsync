from __future__ import annotations

from pathlib import Path

from employee_sync.models import Employee
from employee_sync.store import SqliteStore, to_frame
from employee_sync.sync import Synchronizer, diff, merge


class FakeSource:
    def __init__(self, name: str, employees: list[Employee]) -> None:
        self.name = name
        self._employees = employees

    def fetch(self) -> list[Employee]:
        return self._employees


class FakeGraphQL:
    def __init__(self, remote: list[Employee]) -> None:
        self.remote = remote
        self.sent: list[Employee] = []

    def fetch_employees(self) -> list[Employee]:
        return self.remote

    def upsert_employees(self, employees: list[Employee], batch_size: int = 100) -> int:
        self.sent.extend(employees)
        return len(employees)


def test_merge_prefers_primary_and_fills_gaps() -> None:
    hr = [Employee(employee_id="1", display_name="Ada Lovelace", department="R&D")]
    ldap = [
        Employee(employee_id="1", display_name="ada.l", username="ada"),
        Employee(employee_id="2", username="grace"),
    ]

    merged = {employee.employee_id: employee for employee in merge(hr, ldap)}

    assert merged["1"].display_name == "Ada Lovelace"
    assert merged["1"].username == "ada"
    assert merged["1"].department == "R&D"
    assert merged["2"].username == "grace"


def test_diff_reports_only_new_and_changed() -> None:
    local = to_frame(
        [
            Employee(employee_id="1", title="Engineer"),
            Employee(employee_id="2", title="Manager"),
            Employee(employee_id="3", title="Intern"),
        ]
    )
    remote = to_frame(
        [Employee(employee_id="1", title="Engineer"), Employee(employee_id="2", title="Analyst")]
    )

    assert {employee.employee_id for employee in diff(local, remote)} == {"2", "3"}


def test_pull_then_push(tmp_path: Path) -> None:
    store = SqliteStore(tmp_path / "employees.db")
    graphql = FakeGraphQL(remote=[Employee(employee_id="1", username="stale")])
    synchronizer = Synchronizer(
        store=store,
        ldap=FakeSource("ldap", [Employee(employee_id="1", username="ada")]),
        hr=FakeSource("hr", [Employee(employee_id="1", department="R&D")]),
        graphql=graphql,  # type: ignore[arg-type]
    )

    pulled = synchronizer.pull()
    assert (pulled.fetched, pulled.written, pulled.deactivated) == (2, 1, 0)

    assert synchronizer.push(dry_run=True) == synchronizer.push(dry_run=True)
    pushed = synchronizer.push()
    assert (pushed.changed, pushed.pushed) == (1, 1)
    assert graphql.sent[0].username == "ada"
    assert graphql.sent[0].department == "R&D"
