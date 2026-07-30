"""Minimal GraphQL client over requests.

Documents are generated from the mirror's table specs, so the query, the mutation and
the pushed payload always agree with the schema in `employee_sync.schema`.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

import requests

from employee_sync.config import GraphQLConfig
from employee_sync.models import Record
from employee_sync.schema import DEPARTMENTS, EMPLOYEES, POSITIONS, TableSpec

PAGE_SIZE = 200


def camel(column: str) -> str:
    head, *rest = column.split("_")
    return head + "".join(part.capitalize() for part in rest)


@dataclass(frozen=True, slots=True)
class RemoteCollection:
    """How one mirror table is named on the remote interface."""

    spec: TableSpec
    query_field: str
    mutation: str
    input_type: str

    @property
    def fields(self) -> list[str]:
        return [camel(column) for column in self.spec.columns]

    @property
    def query(self) -> str:
        return (
            f"query {self.mutation.capitalize()}Read($after: String) {{\n"
            f"  {self.query_field}(first: {PAGE_SIZE}, after: $after) {{\n"
            "    pageInfo { hasNextPage endCursor }\n"
            f"    nodes {{ {' '.join(self.fields)} }}\n"
            "  }\n"
            "}"
        )

    @property
    def mutation_document(self) -> str:
        return (
            f"mutation {self.mutation[0].upper()}{self.mutation[1:]}"
            f"($input: [{self.input_type}!]!) {{\n"
            f"  {self.mutation}(input: $input) {{ updatedCount }}\n"
            "}"
        )

    def to_payload(self, record: Record) -> dict[str, Any]:
        values = record.as_dict()
        return {camel(column): values[column] for column in self.spec.columns}

    def to_record(self, node: dict[str, Any]) -> Record:
        lookup = {camel(column): column for column in self.spec.columns}
        return self.spec.record.from_mapping(
            {lookup[key]: value for key, value in node.items() if key in lookup}
        )


COLLECTIONS: dict[str, RemoteCollection] = {
    DEPARTMENTS.name: RemoteCollection(
        DEPARTMENTS, "departments", "upsertDepartments", "DepartmentInput"
    ),
    EMPLOYEES.name: RemoteCollection(
        EMPLOYEES, "employees", "upsertEmployees", "EmployeeInput"
    ),
    POSITIONS.name: RemoteCollection(
        POSITIONS, "positions", "upsertPositions", "PositionInput"
    ),
}


class GraphQLError(RuntimeError):
    """The remote interface answered with an `errors` payload."""


class GraphQLClient:
    """The remote employee directory exposed over GraphQL."""

    def __init__(self, config: GraphQLConfig, session: requests.Session | None = None) -> None:
        self._config = config
        self._session = session or requests.Session()
        if config.token:
            self._session.headers["Authorization"] = f"Bearer {config.token}"

    def execute(self, query: str, variables: dict[str, Any] | None = None) -> dict[str, Any]:
        response = self._session.post(
            self._config.url,
            json={"query": query, "variables": variables or {}},
            timeout=self._config.timeout,
        )
        response.raise_for_status()
        payload = response.json()
        if payload.get("errors"):
            raise GraphQLError(str(payload["errors"]))
        data = payload.get("data")
        if data is None:
            raise GraphQLError("response contained neither data nor errors")
        return dict(data)

    def fetch(self, spec: TableSpec) -> Iterator[Record]:
        collection = COLLECTIONS[spec.name]
        cursor: str | None = None
        while True:
            page = self.execute(collection.query, {"after": cursor})[collection.query_field]
            for node in page["nodes"]:
                yield collection.to_record(node)
            info = page["pageInfo"]
            if not info.get("hasNextPage"):
                return
            cursor = info.get("endCursor")

    def upsert(self, spec: TableSpec, rows: list[Record], batch_size: int = 100) -> int:
        collection = COLLECTIONS[spec.name]
        updated = 0
        for start in range(0, len(rows), batch_size):
            batch = [collection.to_payload(row) for row in rows[start : start + batch_size]]
            data = self.execute(collection.mutation_document, {"input": batch})
            updated += int(data[collection.mutation]["updatedCount"])
        return updated
