"""Upstream systems of record: LDAP (identity) and the HR database (MSSQL)."""

from employee_sync.sources.base import EmployeeSource
from employee_sync.sources.hr import HrSource, OdbcHrSource
from employee_sync.sources.ldap import LdapSource

__all__ = ["EmployeeSource", "HrSource", "LdapSource", "OdbcHrSource"]
