from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path

from employee_sync.models import LEAD, Department, Employee, Position, Record
from employee_sync.schema import DEPARTMENTS, EMPLOYEES, POSITIONS, TableSpec
from employee_sync.store import SqliteStore, to_frame
from employee_sync.sync import Synchronizer, diff, merge


class FakeSource:
    def __init__(self, name: str, rows: list[Record]) -> None:
        self.name = name
        self._rows = rows

    def fetch(self) -> Iterable[Record]:
        return self._rows


class FakeGraphQL:
    def __init__(self, remote: dict[str, list[Record]]) -> None:
        self.remote = remote
        self.sent: dict[str, list[Record]] = {}

    def fetch(self, spec: TableSpec) -> Iterable[Record]:
        return self.remote.get(spec.name, [])

    def upsert(self, spec: TableSpec, rows: list[Record], batch_size: int = 100) -> int:
        self.sent.setdefault(spec.name, []).extend(rows)
        return len(rows)


def test_merge_prefers_the_first_source_and_fills_gaps() -> None:
    hr = [Employee(employee_id="1", display_name="Ada Lovelace", cost_center="CC1")]
    ldap = [
        Employee(employee_id="1", display_name="ada.l", username="ada"),
        Employee(employee_id="2", username="grace"),
    ]

    merged = {record.as_dict()["employee_id"]: record for record in merge(EMPLOYEES, [hr, ldap])}

    assert merged["1"].as_dict()["display_name"] == "Ada Lovelace"
    assert merged["1"].as_dict()["username"] == "ada"
    assert merged["1"].as_dict()["cost_center"] == "CC1"
    assert merged["2"].as_dict()["username"] == "grace"


def test_diff_reports_only_new_and_changed() -> None:
    local = to_frame(
        EMPLOYEES,
        [
            Employee(employee_id="1", title="Engineer"),
            Employee(employee_id="2", title="Manager"),
            Employee(employee_id="3", title="Intern"),
        ],
    )
    remote = to_frame(
        EMPLOYEES,
        [Employee(employee_id="1", title="Engineer"), Employee(employee_id="2", title="Analyst")],
    )

    changed = {record.as_dict()["employee_id"] for record in diff(EMPLOYEES, local, remote)}
    assert changed == {"2", "3"}


def test_pull_then_push_across_tables(tmp_path: Path) -> None:
    store = SqliteStore(tmp_path / "employees.db")
    graphql = FakeGraphQL(remote={EMPLOYEES.name: [Employee(employee_id="1", username="stale")]})
    synchronizer = Synchronizer(
        store=store,
        sources={
            DEPARTMENTS.name: [FakeSource("hr", [Department(department_id="eng", name="Eng")])],
            EMPLOYEES.name: [
                FakeSource("hr", [Employee(employee_id="1", cost_center="CC1")]),
                FakeSource("ldap", [Employee(employee_id="1", username="ada")]),
            ],
            POSITIONS.name: [
                FakeSource(
                    "hr",
                    [
                        Position(
                            position_id="eng-lead",
                            department_id="eng",
                            role=LEAD,
                            employee_id="1",
                        )
                    ],
                )
            ],
        },
        graphql=graphql,  # type: ignore[arg-type]
    )

    pulled = synchronizer.pull()
    assert pulled[EMPLOYEES.name].fetched == 2
    assert pulled[POSITIONS.name].changes.opened == 1

    assert synchronizer.push(dry_run=True)[EMPLOYEES.name].pushed == 0
    pushed = synchronizer.push()

    assert pushed[EMPLOYEES.name].changed == 1
    assert graphql.sent[EMPLOYEES.name][0].as_dict()["username"] == "ada"
    assert graphql.sent[DEPARTMENTS.name][0].as_dict()["name"] == "Eng"
    assert store.directory().loc[0, "department_name"] == "Eng"
