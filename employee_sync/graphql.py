"""Minimal GraphQL client over requests."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import requests

from employee_sync.config import GraphQLConfig
from employee_sync.models import Employee

EMPLOYEES_QUERY = """
query Employees($after: String) {
  employees(first: 200, after: $after) {
    pageInfo { hasNextPage endCursor }
    nodes {
      employeeId
      username
      email
      displayName
      department
      title
      managerId
      costCenter
      active
    }
  }
}
"""

UPSERT_MUTATION = """
mutation UpsertEmployees($input: [EmployeeInput!]!) {
  upsertEmployees(input: $input) {
    updatedCount
  }
}
"""

FIELD_TO_GRAPHQL = {
    "employee_id": "employeeId",
    "username": "username",
    "email": "email",
    "display_name": "displayName",
    "department": "department",
    "title": "title",
    "manager_id": "managerId",
    "cost_center": "costCenter",
    "active": "active",
}
GRAPHQL_TO_FIELD = {value: key for key, value in FIELD_TO_GRAPHQL.items()}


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

    def fetch_employees(self) -> Iterator[Employee]:
        cursor: str | None = None
        while True:
            page = self.execute(EMPLOYEES_QUERY, {"after": cursor})["employees"]
            for node in page["nodes"]:
                yield Employee.from_mapping(
                    {
                        GRAPHQL_TO_FIELD[key]: value
                        for key, value in node.items()
                        if key in GRAPHQL_TO_FIELD
                    }
                )
            info = page["pageInfo"]
            if not info.get("hasNextPage"):
                return
            cursor = info.get("endCursor")

    def upsert_employees(self, employees: list[Employee], batch_size: int = 100) -> int:
        updated = 0
        for start in range(0, len(employees), batch_size):
            batch = employees[start : start + batch_size]
            payload = [
                {FIELD_TO_GRAPHQL[field]: value for field, value in employee.as_dict().items()}
                for employee in batch
            ]
            data = self.execute(UPSERT_MUTATION, {"input": payload})
            updated += int(data["upsertEmployees"]["updatedCount"])
        return updated
