"""Command line entry point: `employee-sync pull|push|sync|show`."""

from __future__ import annotations

import argparse
import logging
import sys

from employee_sync.config import Config, ConfigError, load_dotenv
from employee_sync.graphql import GraphQLClient
from employee_sync.sources import LdapSource, OdbcHrSource
from employee_sync.store import SqliteStore
from employee_sync.sync import Synchronizer

LOG = logging.getLogger("employee_sync")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="employee-sync", description=__doc__)
    parser.add_argument("--env-file", default=".env", help="file to seed environment from")
    parser.add_argument("--verbose", action="store_true")
    commands = parser.add_subparsers(dest="command", required=True)

    pull = commands.add_parser("pull", help="refresh the SQLite mirror from LDAP and HR")
    pull.add_argument("--keep-missing", action="store_true", help="do not deactivate absentees")
    pull.add_argument("--skip-ldap", action="store_true")
    pull.add_argument("--skip-hr", action="store_true")

    push = commands.add_parser("push", help="push mirror changes to the GraphQL interface")
    push.add_argument("--dry-run", action="store_true", help="report the diff, send nothing")

    sync = commands.add_parser("sync", help="pull, then push")
    sync.add_argument("--dry-run", action="store_true")
    sync.add_argument("--keep-missing", action="store_true")

    commands.add_parser("show", help="print the mirror contents")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)-7s %(message)s",
    )
    load_dotenv(args.env_file)

    needs_pull = args.command in {"pull", "sync"}
    needs_push = args.command in {"push", "sync"}
    skip_ldap = getattr(args, "skip_ldap", False)
    skip_hr = getattr(args, "skip_hr", False)
    try:
        config = Config.from_env(
            need_ldap=needs_pull and not skip_ldap,
            need_hr=needs_pull and not skip_hr,
            need_graphql=needs_push,
        )
    except ConfigError as error:
        LOG.error("%s", error)
        return 2

    store = SqliteStore(config.sqlite_path)
    if args.command == "show":
        store.initialize()
        print(store.frame().to_string())
        return 0

    synchronizer = Synchronizer(
        store=store,
        ldap=LdapSource(config.ldap) if config.ldap else None,
        hr=OdbcHrSource(config.hr) if config.hr else None,
        graphql=GraphQLClient(config.graphql) if config.graphql else None,
    )

    if needs_pull:
        result = synchronizer.pull(deactivate_missing=not args.keep_missing)
        LOG.info(
            "pulled %d records, wrote %d, deactivated %d",
            result.fetched,
            result.written,
            result.deactivated,
        )
    if needs_push:
        pushed = synchronizer.push(dry_run=getattr(args, "dry_run", False))
        LOG.info("%d employees differ remotely, pushed %d", pushed.changed, pushed.pushed)
    return 0


if __name__ == "__main__":
    sys.exit(main())
