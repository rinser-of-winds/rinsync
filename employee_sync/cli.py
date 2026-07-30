"""Command line entry point: `employee-sync pull|push|sync|show|history|check`."""

from __future__ import annotations

import argparse
import logging
import sys
from collections.abc import Sequence

from employee_sync.config import DEFAULT_CRITERIA_FILE, Config, ConfigError, load_dotenv
from employee_sync.criteria import CriteriaError, Settings
from employee_sync.graphql import GraphQLClient
from employee_sync.schema import TABLES
from employee_sync.sources import LdapSource, OdbcHrSource, RecordSource
from employee_sync.store import SqliteStore
from employee_sync.sync import Synchronizer

LOG = logging.getLogger("employee_sync")
TABLE_NAMES = [spec.name for spec in TABLES]


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="employee-sync", description=__doc__)
    parser.add_argument("--env-file", default=".env", help="file to seed environment from")
    parser.add_argument(
        "--criteria",
        default=None,
        help=f"LDAP/MSSQL criteria file (default: {DEFAULT_CRITERIA_FILE})",
    )
    parser.add_argument("--verbose", action="store_true")
    commands = parser.add_subparsers(dest="command", required=True)

    for name, help_text in (
        ("pull", "refresh the mirror from LDAP and HR"),
        ("push", "push mirror changes to the GraphQL interface"),
        ("sync", "pull, then push"),
    ):
        command = commands.add_parser(name, help=help_text)
        command.add_argument("--table", choices=TABLE_NAMES, help="restrict to one table")
        if name != "push":
            command.add_argument(
                "--keep-missing",
                action="store_true",
                help="leave versions of records that vanished upstream open",
            )
            command.add_argument("--skip-ldap", action="store_true")
            command.add_argument("--skip-hr", action="store_true")
        if name != "pull":
            command.add_argument("--dry-run", action="store_true", help="report, send nothing")

    show = commands.add_parser("show", help="print the mirror contents")
    show.add_argument("--table", choices=TABLE_NAMES, default=None)
    show.add_argument("--as-of", help="ISO timestamp; defaults to the open versions")

    history = commands.add_parser("history", help="print every version of a record")
    history.add_argument("table", choices=TABLE_NAMES)
    history.add_argument("key", nargs="?", help="business key; omit for the whole table")

    commands.add_parser("check", help="validate the department hierarchy")
    return parser


def _sources(config: Config, settings: Settings) -> dict[str, Sequence[RecordSource]]:
    """HR first, LDAP second: HR wins, LDAP only fills the fields HR left empty."""
    sources: dict[str, Sequence[RecordSource]] = {}
    for spec in TABLES:
        ranked: list[RecordSource] = []
        hr_query = settings.hr_query(spec)
        if config.hr is not None and hr_query is not None:
            ranked.append(OdbcHrSource(config.hr, hr_query, spec.record))
        ldap_search = settings.ldap_search(spec)
        if config.ldap is not None and ldap_search is not None:
            ranked.append(LdapSource(config.ldap, ldap_search, spec.record))
        if ranked:
            sources[spec.name] = ranked
    return sources


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)-7s %(message)s",
    )
    load_dotenv(args.env_file)

    needs_pull = args.command in {"pull", "sync"}
    needs_push = args.command in {"push", "sync"}
    try:
        config = Config.from_env(
            need_ldap=needs_pull and not getattr(args, "skip_ldap", False),
            need_hr=needs_pull and not getattr(args, "skip_hr", False),
            need_graphql=needs_push,
            criteria_path=args.criteria,
        )
        settings = Settings.load(
            config.criteria_path,
            default_base_dn=config.ldap.base_dn if config.ldap else None,
        )
    except (ConfigError, CriteriaError) as error:
        LOG.error("%s", error)
        return 2

    store = SqliteStore(config.sqlite_path)
    store.initialize()

    if args.command == "show":
        if args.table is None:
            print(store.directory().to_string())
        else:
            spec = next(spec for spec in TABLES if spec.name == args.table)
            print(store.frame(spec, as_of=args.as_of).to_string())
        return 0

    if args.command == "history":
        spec = next(spec for spec in TABLES if spec.name == args.table)
        key = {spec.key[0]: args.key} if args.key else {}
        print(store.history(spec, **key).to_string())
        return 0

    if args.command == "check":
        cycles = store.hierarchy_cycles()
        if cycles:
            LOG.error("department hierarchy is not a tree, cycles through: %s", ", ".join(cycles))
            return 1
        LOG.info("department hierarchy is a well-formed tree")
        return 0

    synchronizer = Synchronizer(
        store=store,
        sources=_sources(config, settings) if needs_pull else {},
        graphql=GraphQLClient(config.graphql) if config.graphql else None,
    )

    if needs_pull:
        for table, result in synchronizer.pull(
            close_missing=not args.keep_missing, only=args.table
        ).items():
            changes = result.changes
            LOG.info(
                "%s: read %d, opened %d versions (%d superseded), closed %d",
                table,
                result.fetched,
                changes.opened,
                changes.superseded,
                changes.closed,
            )
        cycles = store.hierarchy_cycles()
        if cycles:
            LOG.warning("department hierarchy has cycles through: %s", ", ".join(cycles))
    if needs_push:
        for table, pushed in synchronizer.push(
            dry_run=args.dry_run, only=args.table
        ).items():
            LOG.info("%s: %d differ remotely, pushed %d", table, pushed.changed, pushed.pushed)
    return 0


if __name__ == "__main__":
    sys.exit(main())
