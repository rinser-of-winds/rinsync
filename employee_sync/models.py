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
    def boolean_fields(cls) -> frozenset[str]:
        return frozenset(field.name for field in fields(cls) if field.type in ("bool", bool))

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
    The `shorten_`/`hide_` flags are publication rules for consumers of the directory;
    the department-wide flags of the occupied department apply on top of them.
    """

    employee_id: str
    username: str | None = None
    email: str | None = None
    display_name: str | None = None
    title: str | None = None
    cost_center: str | None = None
    active: bool = True
    shorten_first_name: bool = False
    hide_first_name: bool = False
    hide_employee: bool = False


@dataclass(frozen=True, slots=True)
class Department(Record):
    """A node of the department tree; `parent_department_id` is its only superior.

    The `*_all_*` flags are department-wide publication rules applying to every employee
    holding a position in the department.
    """

    department_id: str
    name: str | None = None
    parent_department_id: str | None = None
    shorten_all_first_names: bool = False
    hide_all_first_names: bool = False
    hide_all_employees: bool = False
    hide_department: bool = False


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
