# employee-sync

Synchronizes employee data between a local SQLite mirror and a remote GraphQL interface.
The mirror is filled from two upstream systems of record:

- **HR database (MSSQL)** -- employment and org facts (department tree, positions,
  titles, terminations), via `pyodbc`.
- **LDAP** -- users only: identity attributes (`uid`, `mail`, `displayName`, ...), via
  `ldap3`. The directory is never asked about the organization.

```
MSSQL --\                                     (diff)
          >--> temporal SQLite mirror ------------------> GraphQL API
LDAP ---/       (valid_from / valid_to)
```

The department tree and all positions come exclusively from HR; for employees both
sources contribute, HR winning on conflicts and LDAP only filling fields HR left empty.

## Everything is versioned, nothing is overwritten

All three mirror tables are slowly-changing-dimension type 2: a row is never updated in
place and never deleted. Each version carries `valid_from` and `valid_to`, the current
one having `valid_to IS NULL`. A change closes the old version and opens a new one at the
same instant, so every modification that passes the mirror stays traceable:

```sql
-- the state at any point in time
SELECT * FROM employees
WHERE valid_from <= :t AND (valid_to IS NULL OR valid_to > :t);
```

The `*_current` views (`employees_current`, `departments_current`, `positions_current`)
expose the open versions, and `employee_directory_current` flattens employee, department
and manager for everyday queries. Unchanged records are left completely untouched, so the
history contains real changes only.

## Organizational structure

| Table | Meaning |
| --- | --- |
| `departments` | tree nodes; `parent_department_id` is the single superior department |
| `positions` | seats in a department: `role = 'lead'` (at most one open seat per department, enforced by a partial unique index) or `role = 'member'` (many), each optionally occupied by an employee |
| `employees` | the people; their department and manager follow from the position they occupy |

One employee may occupy any number of seats simultaneously -- several leadership seats
in different departments, several memberships, or a mix: `positions.employee_id` is a
plain, non-unique column, so each seat is its own independently versioned row.

An org change is therefore one new `positions` version, not a rewrite of employee rows.
`employee-sync check` (and every `pull`) verifies with a recursive CTE that the
department graph is still a tree.

## Publication flags

Both `employees` and `departments` carry boolean flags telling consumers of the directory
how a person may be shown. They are versioned like every other column, so a change of
policy is traceable too.

| Table | Flags |
| --- | --- |
| `employees` | `shorten_first_name`, `hide_first_name`, `hide_employee` |
| `departments` | `shorten_all_first_names`, `hide_all_first_names`, `hide_all_employees`, `hide_department` |

The department flags apply to everyone holding a position in that department, and
`employee_directory_current` resolves the two levels into two derived columns: hiding
wins over shortening, and either level can trigger a rule.

| Column | Meaning |
| --- | --- |
| `visible` | 0 when the employee is hidden, their department hides all employees, or the department itself is hidden |
| `first_name_rule` | `hide`, `shorten` or `full` |

A mirror created before these columns existed is migrated in place on the next
`initialize()` -- the new columns are added with `ALTER TABLE`, defaulting to false.

## Configuration

Two files, deliberately separated:

- **`.env` (or the real environment)** -- endpoints and secrets. Copy `.env.example`.
- **`sync.toml`** -- *what* to read. Copy `sync.toml.example` and edit it in any text
  editor; no code change is needed to add or drop criteria.

```toml
[ldap]                                # users only; [ldap.departments] etc. are rejected
combine = "and"                       # or "or"
criteria = [
  "(objectClass=person)",
  "(employeeNumber=*)",
  "(!(employeeType=contractor))",     # -> (&(objectClass=person)(employeeNumber=*)(!(...)))
]

[hr.employees]
criteria = [
  "e.TerminationDate IS NULL",        # -> WHERE (e.TerminationDate IS NULL) AND (...)
  "e.LegalEntity IN ('DE01', 'DE02')",
]
```

Each mirror table has its own `[hr.<table>]` section and LDAP has the single `[ldap]`
one, accepting `criteria`, `combine`, an attribute map (LDAP) or a `select` override with
a `{where}` placeholder (HR), and `enabled = false` to switch that source off. Missing
sections fall back to the built-in defaults in `employee_sync/criteria.py`.

Transport encryption is mandatory: the LDAP URI is either `ldaps://` or upgraded with
StartTLS (certificates validated against `LDAP_CA_CERTS`), and `HR_ODBC_DSN` is rejected
unless it requests `Encrypt=yes`.

## Dependencies

`pandas`, `requests`, `ldap3`, `pyodbc` -- everything else is standard library
(`sqlite3`, `tomllib`, `ssl`, `argparse`, `dataclasses`), which is why Python 3.11+ is
required. `pyodbc` additionally needs a system ODBC driver, e.g. `msodbcsql18`
("ODBC Driver 18 for SQL Server").

```bash
python3.11 -m venv .venv && . .venv/bin/activate
pip install -e ".[dev]"
```

## Usage

```bash
employee-sync pull                      # MSSQL + LDAP -> mirror (new versions)
employee-sync push --dry-run            # report what differs remotely
employee-sync push                      # mirror -> GraphQL
employee-sync sync                      # pull, then push
employee-sync show                      # flattened current directory
employee-sync show --table positions    # one table, current versions
employee-sync show --table employees --as-of 2026-01-01T00:00:00+00:00
employee-sync history employees 4711    # every version of one record
employee-sync check                     # department tree sanity check
```

`--table` restricts any sync command to a single table, `--keep-missing` leaves the
versions of records that vanished upstream open instead of closing them, and
`--criteria path.toml` picks a different criteria file.

## Layout

| Path | Purpose |
| --- | --- |
| `employee_sync/models.py` | the canonical `Employee`, `Department`, `Position` records |
| `employee_sync/schema.py` | temporal DDL, views, table specs, tree check |
| `employee_sync/store.py` | versioned reads/writes, `as_of` and history queries |
| `employee_sync/criteria.py` | the `sync.toml` criteria and default queries |
| `employee_sync/config.py` | environment-driven endpoints and secrets |
| `employee_sync/sources/` | LDAP and HR (MSSQL) readers |
| `employee_sync/graphql.py` | GraphQL documents generated from the table specs |
| `employee_sync/sync.py` | merge, diff and the `Synchronizer` |
| `employee_sync/cli.py` | `employee-sync` command line |

The GraphQL document names (`employees`, `upsertEmployees`, ...) and the default HR SQL
are shaped after a conventional schema -- point them at the real ones before use.

## Development

```bash
ruff check . && mypy employee_sync && pytest
```
