"""Turning Ajax's malfunction field into short readable text. Pure, no Home Assistant."""

from __future__ import annotations

import pytest

from custom_components.alarmio_health.malfunctions import describe_malfunctions


@pytest.mark.parametrize("raw", [None, 0, [], "", {}, False])
def test_nothing_to_report(raw):
    assert describe_malfunctions(raw) == ()


def test_a_bare_count_carries_no_detail():
    # foXaCe and Ajax can give just a number: we know THAT it is faulty, not WHY.
    assert describe_malfunctions(1) == ()
    assert describe_malfunctions(3) == ()


def test_a_list_of_codes_is_made_readable():
    assert describe_malfunctions(["LOW_BATTERY", "TAMPER_OPEN"]) == ("Low battery", "Tamper open")


def test_a_single_string_is_a_single_entry():
    assert describe_malfunctions("BATTERY_FAULT") == ("Battery fault",)


@pytest.mark.parametrize(
    ("entry", "expected"),
    [
        ({"description": "Device is jammed"}, "Device is jammed"),
        ({"message": "Lid open"}, "Lid open"),
        ({"type": "SENSOR_FAULT"}, "Sensor fault"),
        ({"code": "M_01_20"}, "M 01 20"),
        ({"name": "Smoke chamber dirty", "code": "X"}, "Smoke chamber dirty"),
    ],
)
def test_a_list_of_objects_uses_the_first_readable_field(entry, expected):
    assert describe_malfunctions([entry]) == (expected,)


def test_an_object_with_no_known_field_falls_back_to_its_plain_values():
    # An unknown shape must still show SOMETHING a person can act on, never be dropped.
    assert describe_malfunctions([{"severity": "high", "id": 7, "nested": {"x": 1}}]) == ("severity=high, id=7",)


def test_duplicates_are_collapsed_and_order_is_kept():
    assert describe_malfunctions(["A_B", "C", "A_B"]) == ("A b", "C")


def test_long_lists_and_long_text_are_bounded():
    many = describe_malfunctions([f"CODE_{i}" for i in range(50)])
    assert len(many) == 10
    assert all(len(t) <= 80 for t in describe_malfunctions(["x" * 500]))


def test_control_characters_are_removed():
    assert describe_malfunctions(["bad\x00text\n\tok"]) == ("Bad text ok",)


def test_garbage_never_raises():
    class Odd:
        def __str__(self):
            raise RuntimeError("boom")

    assert describe_malfunctions([Odd(), object, 1.5, ["nested"]]) is not None
