from datetime import date

import pytest

from app.core.dates import (
    add_months,
    format_dmy_hyphen,
    format_dmy_slash,
    parse_himed_date,
    parse_himed_time,
    parse_iso_date,
    parse_time,
    validate_date_range,
)


def test_format_himed_dates():
    d = date(2027, 1, 9)
    assert format_dmy_hyphen(d) == "09-01-2027"
    assert format_dmy_slash(d) == "09/01/2027"


def test_parse_iso_date_strict():
    assert parse_iso_date("2027-01-10") == date(2027, 1, 10)
    for bad in ("10/01/2027", "2027-1-10", "2027-02-30", ""):
        with pytest.raises(ValueError):
            parse_iso_date(bad)


def test_parse_time_strict():
    assert parse_time("10:30:00").hour == 10
    for bad in ("10:30", "24:00:00", "10:60:00", "10:30:60", "aa:bb:cc"):
        with pytest.raises(ValueError):
            parse_time(bad)


def test_parse_himed_date_variants():
    assert parse_himed_date("18-12-2023") == "2023-12-18"
    assert parse_himed_date("18/12/2023") == "2023-12-18"
    assert parse_himed_date("2023-12-18") == "2023-12-18"
    with pytest.raises(ValueError):
        parse_himed_date("18.12.2023")


def test_parse_himed_time_12h_and_24h():
    assert parse_himed_time("12:15 PM") == "12:15:00"
    assert parse_himed_time("07:30 AM") == "07:30:00"
    assert parse_himed_time("12:00 AM") == "00:00:00"
    assert parse_himed_time("12:00 PM") == "12:00:00"
    assert parse_himed_time("14:45:30") == "14:45:30"
    assert parse_himed_time("09:05") == "09:05:00"
    with pytest.raises(ValueError):
        parse_himed_time("25:99")


def test_add_months_clamps_day():
    assert add_months(date(2030, 1, 31), 1) == date(2030, 2, 28)
    assert add_months(date(2028, 1, 31), 1) == date(2028, 2, 29)
    assert add_months(date(2030, 1, 10), 2) == date(2030, 3, 10)
    assert add_months(date(2030, 12, 15), 2) == date(2031, 2, 15)


def test_date_range_limits():
    start = date(2030, 1, 10)
    validate_date_range(start, date(2030, 3, 10), today=date(2030, 1, 1))
    with pytest.raises(ValueError, match="dos meses"):
        validate_date_range(start, date(2030, 3, 11), today=date(2030, 1, 1))
    with pytest.raises(ValueError, match="anterior"):
        validate_date_range(date(2030, 2, 10), date(2030, 2, 1), today=date(2030, 1, 1))
    with pytest.raises(ValueError, match="fecha actual"):
        validate_date_range(date(2029, 12, 31), date(2030, 1, 5), today=date(2030, 1, 1))
