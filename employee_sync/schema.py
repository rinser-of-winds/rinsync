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

    @property
    def booleans(self) -> frozenset[str]:
        return self.record.boolean_fields()

    def column_type(self, column: str) -> str:
        """The SQLite declaration used when adding the column to an older mirror."""
        if column not in self.booleans:
            return "TEXT"
        default = 1 if column == "active" else 0
        return f"INTEGER NOT NULL DEFAULT {default}"


EMPLOYEES = TableSpec(
    name="employees",
    key=("employee_id",),
    attributes=(
        "username",
        "email",
        "display_name",
        "title",
        "cost_center",
        "active",
        "shorten_first_name",
        "hide_first_name",
        "hide_employee",
    ),
    record=Employee,
)

DEPARTMENTS = TableSpec(
    name="departments",
    key=("department_id",),
    attributes=(
        "name",
        "parent_department_id",
        "shorten_all_first_names",
        "hide_all_first_names",
        "hide_all_employees",
        "hide_department",
    ),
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
    -- Publication rules for consumers of the directory.
    shorten_first_name INTEGER NOT NULL DEFAULT 0 CHECK (shorten_first_name IN (0, 1)),
    hide_first_name    INTEGER NOT NULL DEFAULT 0 CHECK (hide_first_name IN (0, 1)),
    hide_employee      INTEGER NOT NULL DEFAULT 0 CHECK (hide_employee IN (0, 1)),
    valid_from   TEXT NOT NULL,
    valid_to     TEXT,
    CHECK (valid_to IS NULL OR valid_to >= valid_from)
);

CREATE TABLE IF NOT EXISTS departments (
    version_id           INTEGER PRIMARY KEY,
    department_id        TEXT NOT NULL,
    name                 TEXT,
    parent_department_id TEXT,
    -- Department-wide publication rules, applying to everyone holding a position here.
    shorten_all_first_names INTEGER NOT NULL DEFAULT 0
        CHECK (shorten_all_first_names IN (0, 1)),
    hide_all_first_names    INTEGER NOT NULL DEFAULT 0 CHECK (hide_all_first_names IN (0, 1)),
    hide_all_employees      INTEGER NOT NULL DEFAULT 0 CHECK (hide_all_employees IN (0, 1)),
    hide_department         INTEGER NOT NULL DEFAULT 0 CHECK (hide_department IN (0, 1)),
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

-- Views are recreated on every initialize() so they follow the columns above.
DROP VIEW IF EXISTS employee_directory_current;
DROP VIEW IF EXISTS employees_current;
DROP VIEW IF EXISTS departments_current;
DROP VIEW IF EXISTS positions_current;

CREATE VIEW employees_current AS
    SELECT * FROM employees WHERE valid_to IS NULL;
CREATE VIEW departments_current AS
    SELECT * FROM departments WHERE valid_to IS NULL;
CREATE VIEW positions_current AS
    SELECT * FROM positions WHERE valid_to IS NULL;

-- Flattened "who works where, under whom" view over the open versions. `visible` and
-- `first_name_rule` fold an employee's own publication flags together with those of the
-- department their position belongs to.
CREATE VIEW employee_directory_current AS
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
        lead.employee_id AS manager_id,
        CASE
            WHEN e.hide_employee = 1 THEN 0
            WHEN COALESCE(d.hide_all_employees, 0) = 1 THEN 0
            WHEN COALESCE(d.hide_department, 0) = 1 THEN 0
            ELSE 1
        END AS visible,
        CASE
            WHEN e.hide_first_name = 1 OR COALESCE(d.hide_all_first_names, 0) = 1 THEN 'hide'
            WHEN e.shorten_first_name = 1 OR COALESCE(d.shorten_all_first_names, 0) = 1
                THEN 'shorten'
            ELSE 'full'
        END AS first_name_rule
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
