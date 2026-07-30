"""Canonical records shared by the sources, the mirror and the GraphQL interface."""

from __future__ import annotations

from dataclasses import asdict, dataclass, fields
from typing import Any, Self

LEAD = "lead"
MEMBER = "member"


@dataclass(frozen=True, slots=True)
class Record:
    """Common conversions; every mirrored entity is a frozen dataclass of scalars."""

    @classmethod
    def field_names(cls) -> list[str]:
        return [field.name for field in fields(cls)]

    @classmethod
    def from_mapping(cls, row: dict[str, Any]) -> Self:
        known = set(cls.field_names())
        return cls(**{key: value for key, value in row.items() if key in known})

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True, slots=True)
class Employee(Record):
    """A person, keyed by the immutable HR employee number.

    Department and manager are not stored here: they follow from the position the
    employee occupies, so an org change is one position row rather than an employee row.
    """

    employee_id: str
    username: str | None = None
    email: str | None = None
    display_name: str | None = None
    title: str | None = None
    cost_center: str | None = None
    active: bool = True


@dataclass(frozen=True, slots=True)
class Department(Record):
    """A node of the department tree; `parent_department_id` is its only superior."""

    department_id: str
    name: str | None = None
    parent_department_id: str | None = None


@dataclass(frozen=True, slots=True)
class Position(Record):
    """A seat in a department: exactly one `lead` seat per department, plus `member`s.

    `employee_id` is the current occupant, or None while the seat is vacant.
    """

    position_id: str
    department_id: str
    role: str = MEMBER
    title: str | None = None
    employee_id: str | None = None
