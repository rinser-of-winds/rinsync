"""Source protocol shared by the LDAP and HR readers."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Protocol, runtime_checkable

from employee_sync.models import Record


@runtime_checkable
class RecordSource(Protocol):
    """Anything that can yield the records of one mirror table."""

    name: str

    def fetch(self) -> Iterable[Record]:
        """Read every record currently known to the upstream system."""
