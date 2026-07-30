"""Canonical employee record shared by every source, the store and the API."""

from __future__ import annotations

from dataclasses import asdict, dataclass, fields
from typing import Any


@dataclass(frozen=True, slots=True)
class Employee:
    """One employee, keyed by the immutable HR employee number."""

    employee_id: str
    username: str | None = None
    email: str | None = None
    display_name: str | None = None
    department: str | None = None
    title: str | None = None
    manager_id: str | None = None
    cost_center: str | None = None
    active: bool = True

    @classmethod
    def field_names(cls) -> list[str]:
        return [f.name for f in fields(cls)]

    @classmethod
    def from_mapping(cls, row: dict[str, Any]) -> Employee:
        known = cls.field_names()
        return cls(**{k: v for k, v in row.items() if k in known})

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)
