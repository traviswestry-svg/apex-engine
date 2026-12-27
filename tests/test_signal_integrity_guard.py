import pytest

from engine.signal_integrity_guard import finite_number


@pytest.mark.parametrize("value", [None, True, False, "", "x", float("nan"), float("inf"), "-inf", [], 10**400])
def test_anything_but_a_finite_number_is_none(value):
    assert finite_number(value) is None


def test_numbers_and_numeric_text_pass():
    assert finite_number("6900.5") == 6900.5 and finite_number(0) == 0.0
