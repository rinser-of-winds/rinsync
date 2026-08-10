from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from employee_sync.models import LEAD, MEMBER, Department, Employee, Position
from employee_sync.schema import DEPARTMENTS, EMPLOYEES, POSITIONS
from employee_sync.store import SqliteStore


def make_store(tmp_path: Path) -> SqliteStore:
    store = SqliteStore(tmp_path / "employees.db")
    store.initialize()
    return store


def test_unchanged_records_are_not_reversioned(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    employee = Employee(employee_id="1", username="ada", title="Engineer")

    first = store.apply(EMPLOYEES, [employee])
    second = store.apply(EMPLOYEES, [employee])

    assert (first.opened, first.superseded, first.closed) == (1, 0, 0)
    assert (second.opened, second.superseded, second.closed) == (0, 0, 0)
    assert len(store.history(EMPLOYEES)) == 1


def test_change_closes_the_old_version_and_opens_a_new_one(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    store.apply(EMPLOYEES, [Employee(employee_id="1", title="Engineer")], timestamp="2026-01-01")
    store.apply(EMPLOYEES, [Employee(employee_id="1", title="Staff")], timestamp="2026-02-01")

    history = store.history(EMPLOYEES, employee_id="1")
    assert list(history["title"]) == ["Engineer", "Staff"]
    assert list(history["valid_from"]) == ["2026-01-01", "2026-02-01"]
    assert history["valid_to"].tolist()[0] == "2026-02-01"
    assert history["valid_to"].isna().tolist() == [False, True]

    assert list(store.frame(EMPLOYEES, as_of="2026-01-15")["title"]) == ["Engineer"]
    assert list(store.frame(EMPLOYEES)["title"]) == ["Staff"]


def test_vanished_records_are_closed_not_deleted(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    store.apply(
        EMPLOYEES,
        [Employee(employee_id="1"), Employee(employee_id="2")],
        timestamp="2026-01-01",
    )

    changes = store.apply(EMPLOYEES, [Employee(employee_id="1")], timestamp="2026-03-01")

    assert changes.closed == 1
    assert list(store.frame(EMPLOYEES).index) == ["1"]
    assert len(store.history(EMPLOYEES, employee_id="2")) == 1


def test_department_tree_and_positions(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    store.apply(
        DEPARTMENTS,
        [
            Department(department_id="root", name="Company"),
            Department(department_id="eng", name="Engineering", parent_department_id="root"),
        ],
    )
    store.apply(EMPLOYEES, [Employee(employee_id="1", display_name="Ada")])
    store.apply(
        POSITIONS,
        [
            Position(position_id="eng-lead", department_id="eng", role=LEAD, employee_id="1"),
            Position(position_id="eng-1", department_id="eng", employee_id=None),
        ],
    )

    directory = store.directory().set_index("employee_id")
    assert directory.loc["1", "department_name"] == "Engineering"
    assert directory.loc["1", "manager_id"] == "1"
    assert directory.loc["1", "role"] == LEAD
    assert store.hierarchy_cycles() == []


def test_one_employee_can_hold_several_positions(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    store.apply(
        DEPARTMENTS,
        [
            Department(department_id="eng", name="Engineering"),
            Department(department_id="ops", name="Operations"),
        ],
    )
    store.apply(EMPLOYEES, [Employee(employee_id="1", display_name="Ada")])
    store.apply(
        POSITIONS,
        [
            Position(position_id="eng-lead", department_id="eng", role=LEAD, employee_id="1"),
            Position(position_id="ops-lead", department_id="ops", role=LEAD, employee_id="1"),
            Position(position_id="eng-1", department_id="eng", role=MEMBER, employee_id="1"),
        ],
    )

    seats = store.directory().set_index(["department_id", "role"])
    assert sorted(seats.index) == [("eng", LEAD), ("eng", MEMBER), ("ops", LEAD)]
    assert set(seats["employee_id"]) == {"1"}


def test_a_department_cannot_have_two_open_leadership_seats(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    store.apply(DEPARTMENTS, [Department(department_id="eng")])

    with pytest.raises(sqlite3.IntegrityError):
        store.apply(
            POSITIONS,
            [
                Position(position_id="eng-lead", department_id="eng", role=LEAD),
                Position(position_id="eng-lead-2", department_id="eng", role=LEAD),
            ],
        )


def test_publication_flags_combine_employee_and_department(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    store.apply(
        DEPARTMENTS,
        [
            Department(department_id="eng", name="Engineering"),
            Department(department_id="ops", name="Operations", shorten_all_first_names=True),
            Department(department_id="sec", name="Security", hide_all_employees=True),
        ],
    )
    store.apply(
        EMPLOYEES,
        [
            Employee(employee_id="1"),
            Employee(employee_id="2", hide_first_name=True),
            Employee(employee_id="3"),
            Employee(employee_id="4", hide_employee=True),
        ],
    )
    store.apply(
        POSITIONS,
        [
            Position(position_id="eng-1", department_id="eng", employee_id="1"),
            Position(position_id="eng-2", department_id="eng", employee_id="2"),
            Position(position_id="ops-1", department_id="ops", employee_id="3"),
            Position(position_id="sec-1", department_id="sec", employee_id="4"),
        ],
    )

    directory = store.directory().set_index("employee_id")
    assert list(directory.loc[["1", "2", "3", "4"], "first_name_rule"]) == [
        "full",
        "hide",
        "shorten",
        "full",
    ]
    assert list(directory.loc[["1", "2", "3", "4"], "visible"]) == [1, 1, 1, 0]

    assert store.frame(EMPLOYEES).loc["2", "hide_first_name"]
    assert not store.frame(DEPARTMENTS).loc["eng", "hide_department"]


def test_a_mirror_from_an_older_version_gains_the_new_columns(tmp_path: Path) -> None:
    path = tmp_path / "legacy.db"
    with sqlite3.connect(path) as legacy:
        legacy.executescript(
            """
            CREATE TABLE employees (
                version_id INTEGER PRIMARY KEY,
                employee_id TEXT NOT NULL,
                username TEXT,
                email TEXT,
                display_name TEXT,
                title TEXT,
                cost_center TEXT,
                active INTEGER NOT NULL DEFAULT 1,
                valid_from TEXT NOT NULL,
                valid_to TEXT
            );
            INSERT INTO employees (employee_id, username, valid_from)
            VALUES ('1', 'ada', '2026-01-01');
            """
        )

    store = SqliteStore(path)
    store.initialize()

    mirrored = store.frame(EMPLOYEES)
    assert mirrored.loc["1", "username"] == "ada"
    assert not mirrored.loc["1", "hide_employee"]
    assert mirrored.loc["1", "active"]


def test_hierarchy_cycles_are_reported(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    store.apply(
        DEPARTMENTS,
        [
            Department(department_id="a", parent_department_id="b"),
            Department(department_id="b", parent_department_id="a"),
        ],
    )

    assert sorted(store.hierarchy_cycles()) == ["a", "b"]
