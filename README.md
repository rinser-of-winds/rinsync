# employee-sync

Synchronizes employee data between a local SQLite mirror and a remote GraphQL interface.
The mirror is filled from two upstream systems of record:

- **LDAP** -- identity attributes (`uid`, `mail`, `displayName`, ...), via `ldap3`.
- **HR database (MSSQL)** -- employment facts (department, title, manager, termination),
  via `pyodbc`.

```
LDAP ---\                            (diff)
          >--> SQLite mirror -----------------> GraphQL API
MSSQL --/
```

HR wins on conflicts; LDAP only fills fields HR left empty. The mirror is the single
truth the push diffs against, so only genuine changes are sent upstream.

## Dependencies

`pandas`, `requests`, `ldap3`, `pyodbc` -- everything else is standard library
(`sqlite3`, `ssl`, `argparse`, `dataclasses`). `pyodbc` additionally needs a system
ODBC driver, e.g. `msodbcsql18` ("ODBC Driver 18 for SQL Server").

```bash
python -m venv .venv && . .venv/bin/activate
pip install -e ".[dev]"
```

## Configuration

Copy `.env.example` to `.env` and fill it in; every value can also come from the real
environment, which takes precedence. Transport encryption is mandatory: the LDAP URI is
either `ldaps://` or upgraded with StartTLS (certificates validated against
`LDAP_CA_CERTS`), and `HR_ODBC_DSN` is rejected unless it requests `Encrypt=yes`.

## Usage

```bash
employee-sync pull              # LDAP + HR  -> SQLite
employee-sync push --dry-run    # report what differs remotely
employee-sync push              # SQLite -> GraphQL
employee-sync sync              # pull, then push
employee-sync show              # dump the mirror
```

`pull --keep-missing` leaves employees that disappeared upstream untouched; by default
they are marked `active = 0` rather than deleted.

## Layout

| Path | Purpose |
| --- | --- |
| `employee_sync/models.py` | the canonical `Employee` record |
| `employee_sync/config.py` | environment-driven configuration |
| `employee_sync/sources/` | LDAP and HR (MSSQL) readers |
| `employee_sync/store.py` | SQLite schema, upserts, pandas views |
| `employee_sync/graphql.py` | GraphQL queries/mutations over `requests` |
| `employee_sync/sync.py` | merge, diff and the `Synchronizer` |
| `employee_sync/cli.py` | `employee-sync` command line |

The GraphQL document names in `graphql.py` (`employees`, `upsertEmployees`) and the SQL
in `sources/hr.py` are placeholders shaped after a conventional schema -- point them at
the real ones before use.

## Development

```bash
ruff check . && mypy employee_sync && pytest
```
