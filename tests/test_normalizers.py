import pytest
from src.normalizers import normalize_country, normalize_date, normalize_phone, normalize_skill


@pytest.mark.parametrize("raw, expected", [
    ("May 2021", "2021-05"),   # happy path: month name + year
    ("2021",     "2021-01"),   # edge case: year-only → month defaults to January
])
def test_normalize_date(raw, expected):
    assert normalize_date(raw) == expected


@pytest.mark.parametrize("raw, expected", [
    ("+91 98765 43210",          "+919876543210"),  # happy path: spaces/dashes stripped
    ("9988-CALL-ME-NOW-PLEASE",  None),             # edge case: vanity string too long → None
])
def test_normalize_phone(raw, expected):
    assert normalize_phone(raw) == expected


@pytest.mark.parametrize("raw, expected", [
    ("India", "IN"),   # happy path: full country name via pycountry
    ("USA",   "US"),   # edge case: alias dict (not a pycountry-searchable name)
])
def test_normalize_country(raw, expected):
    assert normalize_country(raw) == expected


@pytest.mark.parametrize("raw, expected", [
    ("react",     "React"),  # happy path: alias lookup, case-insensitive
    ("Terraform", None),     # edge case: not in alias map → None, never invented
])
def test_normalize_skill(raw, expected):
    assert normalize_skill(raw) == expected
