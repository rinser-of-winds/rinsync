from __future__ import annotations

from pathlib import Path

import pytest

from employee_sync.criteria import Criteria, CriteriaError, Settings
from employee_sync.schema import DEPARTMENTS, EMPLOYEES, POSITIONS

CRITERIA_FILE = """
[ldap]
base_dn = "ou=people,dc=example,dc=com"
criteria = ["(objectClass=person)", "(employeeNumber=*)"]

[ldap.attributes]
employeeNumber = "employee_id"
uid = "username"

[hr.employees]
combine = "or"
criteria = ["e.LegalEntity = 'DE01'", "e.LegalEntity = 'DE02'"]

[hr.positions]
enabled = false
"""


def test_single_clause_needs_no_operator() -> None:
    assert Criteria(("(uid=*)",)).ldap_filter("(objectClass=*)") == "(uid=*)"


def test_clauses_are_combined_and_parenthesised() -> None:
    criteria = Criteria(("objectClass=person", "(uid=*)"), combine="or")

    assert criteria.ldap_filter("(objectClass=*)") == "(|(objectClass=person)(uid=*))"
    assert criteria.sql_where() == "WHERE (objectClass=person) OR ((uid=*))"


def test_missing_criteria_fall_back_to_the_default() -> None:
    assert Criteria().ldap_filter("(objectClass=person)") == "(objectClass=person)"
    assert Criteria().sql_where() == ""


def test_unknown_combine_is_rejected() -> None:
    with pytest.raises(CriteriaError):
        Criteria(("(uid=*)",), combine="xor")


def test_settings_are_read_from_the_criteria_file(tmp_path: Path) -> None:
    path = tmp_path / "sync.toml"
    path.write_text(CRITERIA_FILE, encoding="utf-8")

    settings = Settings.load(path, default_base_dn="dc=fallback")

    search = settings.ldap_search(EMPLOYEES)
    assert search is not None
    assert search.base_dn == "ou=people,dc=example,dc=com"
    assert search.search_filter == "(&(objectClass=person)(employeeNumber=*))"
    assert dict(search.attributes) == {"employeeNumber": "employee_id", "uid": "username"}

    query = settings.hr_query(EMPLOYEES)
    assert query is not None
    assert "WHERE (e.LegalEntity = 'DE01') OR (e.LegalEntity = 'DE02')" in query.statement
    assert "{where}" not in query.statement

    assert settings.hr_query(POSITIONS) is None
    assert settings.ldap_search(DEPARTMENTS) is None


def test_ldap_sections_other_than_users_are_rejected(tmp_path: Path) -> None:
    path = tmp_path / "sync.toml"
    path.write_text('[ldap.departments]\ncriteria = ["(ou=*)"]\n', encoding="utf-8")

    with pytest.raises(CriteriaError, match="users only"):
        Settings.load(path)


def test_defaults_apply_without_a_criteria_file(tmp_path: Path) -> None:
    settings = Settings.load(tmp_path / "absent.toml", default_base_dn="dc=example,dc=com")

    search = settings.ldap_search(EMPLOYEES)
    assert search is not None
    assert search.base_dn == "dc=example,dc=com"
    assert search.search_filter == "(&(objectClass=person)(employeeNumber=*))"
    assert settings.hr_query(POSITIONS) is not None
