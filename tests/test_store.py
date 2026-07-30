from __future__ import annotations

from pathlib import Path

from employee_sync.models import Employee
from employee_sync.store import SqliteStore


def make_store(tmp_path: Path) -> SqliteStore:
    store = SqliteStore(tmp_path / "employees.db")
    store.initialize()
    return store


def test_upsert_is_idempotent_and_updates(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    store.upsert([Employee(employee_id="1", username="ada", title="Engineer")])
    store.upsert([Employee(employee_id="1", username="ada", title="Staff Engineer")])

    employees = store.employees()
    assert len(employees) == 1
    assert employees[0].title == "Staff Engineer"


def test_deactivate_missing(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    store.upsert([Employee(employee_id="1"), Employee(employee_id="2")])

    assert store.deactivate_missing(["1"]) == 1
    assert {e.employee_id: e.active for e in store.employees()} == {"1": True, "2": False}
