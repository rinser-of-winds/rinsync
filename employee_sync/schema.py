"""The mirror schema: three temporal tables plus the views that read "now".

Every table is versioned (slowly-changing-dimension type 2): a row is never updated in
place and never deleted. Instead each version carries `valid_from` / `valid_to`
timestamps, the open version having `valid_to IS NULL`. Any change that passes through
the mirror is therefore traceable -- `SELECT ... WHERE valid_from <= t AND (valid_to IS
NULL OR valid_to > t)` reconstructs the exact state at time `t`.
"""

from __future__ import annotations

from dataclasses import dataclass

from employee_sync.models import LEAD, Department, Employee, Position, Record

VALID_FROM = "valid_from"
VALID_TO = "valid_to"


@dataclass(frozen=True, slots=True)
class TableSpec:
    """Describes one temporal table: its business key and its versioned attributes."""

    name: str
    key: tuple[str, ...]
    attributes: tuple[str, ...]
    record: type[Record]

    @property
    def columns(self) -> tuple[str, ...]:
        return self.key + self.attributes

    @property
    def current_view(self) -> str:
        return f"{self.name}_current"


EMPLOYEES = TableSpec(
    name="employees",
    key=("employee_id",),
    attributes=("username", "email", "display_name", "title", "cost_center", "active"),
    record=Employee,
)

DEPARTMENTS = TableSpec(
    name="departments",
    key=("department_id",),
    attributes=("name", "parent_department_id"),
    record=Department,
)

POSITIONS = TableSpec(
    name="positions",
    key=("position_id",),
    attributes=("department_id", "role", "title", "employee_id"),
    record=Position,
)

TABLES: tuple[TableSpec, ...] = (DEPARTMENTS, EMPLOYEES, POSITIONS)

DDL = f"""
CREATE TABLE IF NOT EXISTS employees (
    version_id   INTEGER PRIMARY KEY,
    employee_id  TEXT NOT NULL,
    username     TEXT,
    email        TEXT,
    display_name TEXT,
    title        TEXT,
    cost_center  TEXT,
    active       INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
    valid_from   TEXT NOT NULL,
    valid_to     TEXT,
    CHECK (valid_to IS NULL OR valid_to >= valid_from)
);

CREATE TABLE IF NOT EXISTS departments (
    version_id           INTEGER PRIMARY KEY,
    department_id        TEXT NOT NULL,
    name                 TEXT,
    parent_department_id TEXT,
    valid_from           TEXT NOT NULL,
    valid_to             TEXT,
    CHECK (parent_department_id IS NULL OR parent_department_id <> department_id),
    CHECK (valid_to IS NULL OR valid_to >= valid_from)
);

CREATE TABLE IF NOT EXISTS positions (
    version_id    INTEGER PRIMARY KEY,
    position_id   TEXT NOT NULL,
    department_id TEXT NOT NULL,
    role          TEXT NOT NULL CHECK (role IN ('{LEAD}', 'member')),
    title         TEXT,
    employee_id   TEXT,
    valid_from    TEXT NOT NULL,
    valid_to      TEXT,
    CHECK (valid_to IS NULL OR valid_to >= valid_from)
);

-- One open version per business key, and at most one leadership seat per department.
CREATE UNIQUE INDEX IF NOT EXISTS employees_open_idx
    ON employees (employee_id) WHERE valid_to IS NULL;
CREATE UNIQUE INDEX IF NOT EXISTS departments_open_idx
    ON departments (department_id) WHERE valid_to IS NULL;
CREATE UNIQUE INDEX IF NOT EXISTS positions_open_idx
    ON positions (position_id) WHERE valid_to IS NULL;
CREATE UNIQUE INDEX IF NOT EXISTS positions_single_lead_idx
    ON positions (department_id) WHERE valid_to IS NULL AND role = '{LEAD}';

CREATE INDEX IF NOT EXISTS employees_history_idx ON employees (employee_id, valid_from);
CREATE INDEX IF NOT EXISTS departments_parent_idx ON departments (parent_department_id);
CREATE INDEX IF NOT EXISTS positions_employee_idx ON positions (employee_id);

CREATE VIEW IF NOT EXISTS employees_current AS
    SELECT * FROM employees WHERE valid_to IS NULL;
CREATE VIEW IF NOT EXISTS departments_current AS
    SELECT * FROM departments WHERE valid_to IS NULL;
CREATE VIEW IF NOT EXISTS positions_current AS
    SELECT * FROM positions WHERE valid_to IS NULL;

-- Flattened "who works where, under whom" view over the open versions.
CREATE VIEW IF NOT EXISTS employee_directory_current AS
    SELECT
        e.employee_id,
        e.username,
        e.email,
        e.display_name,
        e.title,
        e.cost_center,
        e.active,
        d.department_id,
        d.name AS department_name,
        d.parent_department_id,
        p.role,
        lead.employee_id AS manager_id
    FROM employees_current AS e
    LEFT JOIN positions_current AS p ON p.employee_id = e.employee_id
    LEFT JOIN departments_current AS d ON d.department_id = p.department_id
    LEFT JOIN positions_current AS lead
        ON lead.department_id = d.department_id AND lead.role = '{LEAD}';
"""

# Departments form a tree: walking parents from any node must terminate.
CYCLE_QUERY = """
WITH RECURSIVE walk(root, node, depth) AS (
    SELECT department_id, parent_department_id, 1 FROM departments_current
    UNION ALL
    SELECT walk.root, d.parent_department_id, walk.depth + 1
    FROM walk
    JOIN departments_current AS d ON d.department_id = walk.node
    WHERE walk.node IS NOT NULL AND walk.depth < 64
)
SELECT DISTINCT root FROM walk WHERE node = root
"""

AS_OF_PREDICATE = f"{VALID_FROM} <= :as_of AND ({VALID_TO} IS NULL OR {VALID_TO} > :as_of)"
