"""Source protocol shared by the LDAP and HR readers."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Protocol, runtime_checkable

from employee_sync.models import Employee


@runtime_checkable
class EmployeeSource(Protocol):
    """Anything that can yield canonical employee records."""

    name: str

    def fetch(self) -> Iterable[Employee]:
        """Read every employee currently known to the upstream system."""
