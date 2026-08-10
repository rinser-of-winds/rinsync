"""Text-editable search criteria for the LDAP and MSSQL connections.

Connection details and secrets stay in the environment; *what* to read is declared in a
TOML file (`sync.toml` by default) so an operator can add or remove clauses with a text
editor and no code change. Each search takes a list of `criteria` that are combined with
`combine = "and" | "or"` -- into an LDAP filter for the directory, into a SQL `WHERE`
clause for the HR database.
"""

from __future__ import annotations

import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from employee_sync.schema import DEPARTMENTS, EMPLOYEES, POSITIONS, TableSpec

AND = "and"
OR = "or"
WHERE_PLACEHOLDER = "{where}"


class CriteriaError(ValueError):
    """The criteria file is malformed."""


@dataclass(frozen=True, slots=True)
class Criteria:
    """A list of clauses plus how to combine them."""

    clauses: tuple[str, ...] = ()
    combine: str = AND

    def __post_init__(self) -> None:
        if self.combine not in (AND, OR):
            raise CriteriaError(f"combine must be {AND!r} or {OR!r}, got {self.combine!r}")

    @classmethod
    def from_toml(cls, table: Mapping[str, Any]) -> Criteria:
        clauses = table.get("criteria", [])
        if isinstance(clauses, str):
            clauses = [clauses]
        if not all(isinstance(clause, str) for clause in clauses):
            raise CriteriaError("every entry of `criteria` must be a string")
        return cls(
            clauses=tuple(clause.strip() for clause in clauses if clause.strip()),
            combine=str(table.get("combine", AND)).lower(),
        )

    def ldap_filter(self, default: str) -> str:
        """The clauses as one LDAP filter; `default` is used when none are configured."""
        wrapped = [clause if clause.startswith("(") else f"({clause})" for clause in self.clauses]
        if not wrapped:
            return default
        if len(wrapped) == 1:
            return wrapped[0]
        operator = "&" if self.combine == AND else "|"
        return f"({operator}{''.join(wrapped)})"

    def sql_where(self) -> str:
        """The clauses as a SQL `WHERE` fragment, or an empty string."""
        if not self.clauses:
            return ""
        joiner = f" {self.combine.upper()} "
        return "WHERE " + joiner.join(f"({clause})" for clause in self.clauses)


@dataclass(frozen=True, slots=True)
class LdapSearch:
    """One directory search: where to look, what to match, which attributes to keep."""

    attributes: Mapping[str, str]
    base_dn: str | None = None
    criteria: Criteria = field(default_factory=Criteria)
    default_filter: str = "(objectClass=*)"
    page_size: int = 500

    @property
    def search_filter(self) -> str:
        return self.criteria.ldap_filter(self.default_filter)


@dataclass(frozen=True, slots=True)
class HrQuery:
    """One HR database query: a SELECT plus operator-supplied criteria."""

    select: str
    criteria: Criteria = field(default_factory=Criteria)

    @property
    def statement(self) -> str:
        where = self.criteria.sql_where()
        if WHERE_PLACEHOLDER in self.select:
            return self.select.replace(WHERE_PLACEHOLDER, where)
        return f"{self.select.rstrip().rstrip(';')}\n{where}".rstrip()


# LDAP is a user directory only: departments and positions come from the HR database.
DEFAULT_LDAP_ATTRIBUTES: dict[str, str] = {
    "employeeNumber": "employee_id",
    "uid": "username",
    "mail": "email",
    "displayName": "display_name",
    "title": "title",
}

DEFAULT_LDAP_FILTER = "(&(objectClass=person)(employeeNumber=*))"

DEFAULT_HR_SELECTS: dict[str, str] = {
    EMPLOYEES.name: """
SELECT
    CAST(e.EmployeeNumber AS NVARCHAR(64)) AS employee_id,
    e.LoginName                            AS username,
    e.WorkEmail                            AS email,
    e.FullName                             AS display_name,
    e.JobTitle                             AS title,
    e.CostCenter                           AS cost_center,
    CASE WHEN e.TerminationDate IS NULL THEN 1 ELSE 0 END AS active,
    e.ShortenFirstName                     AS shorten_first_name,
    e.HideFirstName                        AS hide_first_name,
    e.HideEmployee                         AS hide_employee
FROM dbo.Employee AS e
{where}
""",
    DEPARTMENTS.name: """
SELECT
    CAST(d.DepartmentId AS NVARCHAR(64))       AS department_id,
    d.Name                                     AS name,
    CAST(d.ParentDepartmentId AS NVARCHAR(64)) AS parent_department_id,
    d.ShortenAllFirstNames                     AS shorten_all_first_names,
    d.HideAllFirstNames                        AS hide_all_first_names,
    d.HideAllEmployees                         AS hide_all_employees,
    d.HideDepartment                           AS hide_department
FROM dbo.Department AS d
{where}
""",
    POSITIONS.name: """
SELECT
    CAST(p.PositionId AS NVARCHAR(64))     AS position_id,
    CAST(p.DepartmentId AS NVARCHAR(64))   AS department_id,
    CASE WHEN p.IsLeadership = 1 THEN 'lead' ELSE 'member' END AS role,
    p.Title                                AS title,
    CAST(p.EmployeeNumber AS NVARCHAR(64)) AS employee_id
FROM dbo.Position AS p
{where}
""",
}


@dataclass(frozen=True, slots=True)
class Settings:
    """Everything the criteria file controls, keyed by mirror table name."""

    ldap: LdapSearch | None
    hr: Mapping[str, HrQuery]

    def ldap_search(self, spec: TableSpec) -> LdapSearch | None:
        """Only the employees table has an LDAP source."""
        return self.ldap if spec.name == EMPLOYEES.name else None

    def hr_query(self, spec: TableSpec) -> HrQuery | None:
        return self.hr.get(spec.name)

    @classmethod
    def load(cls, path: str | Path, *, default_base_dn: str | None = None) -> Settings:
        """Read the criteria file; a missing file yields the built-in defaults."""
        file = Path(path)
        document: dict[str, Any] = {}
        if file.is_file():
            with file.open("rb") as handle:
                document = tomllib.load(handle)
        return cls(
            ldap=_ldap_search(document.get("ldap", {}), default_base_dn),
            hr=_hr_queries(document.get("hr", {})),
        )


LDAP_KEYS = frozenset({"attributes", "base_dn", "combine", "criteria", "enabled", "page_size"})


def _ldap_search(
    section: Mapping[str, Any], default_base_dn: str | None
) -> LdapSearch | None:
    """The single user search, written either as [ldap] or as [ldap.employees]."""
    if EMPLOYEES.name in section:
        configured = section[EMPLOYEES.name] or {}
        unexpected = set(section) - {EMPLOYEES.name}
    else:
        configured = section
        unexpected = set(section) - LDAP_KEYS
    if unexpected:
        raise CriteriaError(
            "LDAP is searched for users only; move "
            f"{', '.join(f'[ldap.{name}]' for name in sorted(unexpected))} "
            "to the [hr] section"
        )
    if configured.get("enabled") is False:
        return None
    return LdapSearch(
        attributes=dict(configured.get("attributes", DEFAULT_LDAP_ATTRIBUTES)),
        base_dn=configured.get("base_dn", default_base_dn),
        criteria=Criteria.from_toml(configured),
        default_filter=DEFAULT_LDAP_FILTER,
        page_size=int(configured.get("page_size", 500)),
    )


def _hr_queries(section: Mapping[str, Any]) -> dict[str, HrQuery]:
    queries: dict[str, HrQuery] = {}
    for table, select in DEFAULT_HR_SELECTS.items():
        configured = section.get(table) or {}
        if configured.get("enabled") is False:
            continue
        queries[table] = HrQuery(
            select=str(configured.get("select", select)),
            criteria=Criteria.from_toml(configured),
        )
    return queries
