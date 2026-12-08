"""A server's conf type is read from its name (ADR-0074); the zone list is closed."""

from __future__ import annotations

import pytest

from app.domain.value_objects.placement import (
    ZONES,
    normalize_conf_type,
    normalize_switch_pair,
    parse_conf_type,
)

pytestmark = pytest.mark.unit


class TestParseConfType:
    @pytest.mark.parametrize(
        ("name", "expected"),
        [
            ("ocp-c2-mtl-nyc-FCH2201V0AB", "c2"),
            ("ocp-c206-mtl-tlv-FCH2201V0AB", "c206"),
            ("ocp-c2.1-mtl-nyc-FCH2201V0AB", "c2.1"),
            ("OCP-C203-MTL-NYC-X1", "c203"),
            ("ocp4-c203", "c203"),
            ("c203-ocp4", "c203"),
            ("ocp-c206-mtl-tlv-c206", "c206"),
            ("srv-c203.example.com", "c203"),
            ("srv-c2.1.example.com", "c2.1"),
        ],
    )
    def test_reads_the_token(self, name: str, expected: str) -> None:
        assert parse_conf_type(name) == expected

    @pytest.mark.parametrize(
        "name",
        [
            None,
            "",
            "ocp4-prod-tlv-infra-01",
            "ocp-dell-r660-five-128c-1024gb-FCH1234567",
            "abc2031-host",
            "ocp-c2xx-mtl",
            "ocp-c\u0662\u0660\u0663-mtl",
            "ocp-xc203-mtl",
            "ocp-c-mtl",
            "ocp-c2.1.3-mtl",
        ],
    )
    def test_no_token(self, name: str | None) -> None:
        assert parse_conf_type(name) is None

    def test_two_different_tokens_are_ambiguous(self) -> None:
        assert parse_conf_type("ocp-c206-mtl-c2.1") is None


class TestNormalizeConfType:
    @pytest.mark.parametrize(
        ("raw", "expected"),
        [("c203", "c203"), ("C2.1", "c2.1"), (" c2 ", "c2"), ("c0", "c0")],
    )
    def test_accepts(self, raw: str, expected: str) -> None:
        assert normalize_conf_type(raw) == expected

    @pytest.mark.parametrize(
        "raw", ["", "203", "c", "c2.", "c2.1.3", "c2.a", "cx2", "c2 1", "c\u0662\u0660\u0663"]
    )
    def test_rejects(self, raw: str) -> None:
        assert normalize_conf_type(raw) is None


def test_the_zone_list_is_the_three_zones() -> None:
    assert ZONES == ("az1", "az2", "az3")


class TestNormalizeSwitchPair:
    """A pair of switch names is stored sorted and lowercase, so order and case never matter."""

    def test_order_and_case_do_not_matter(self) -> None:
        assert normalize_switch_pair("Leaf-1141", " leaf-1140") == ("leaf-1140", "leaf-1141")
        assert normalize_switch_pair("leaf-1140", "LEAF-1141") == ("leaf-1140", "leaf-1141")

    @pytest.mark.parametrize(("a", "b"), [("x", "x"), ("X", " x "), ("x", ""), (" ", "y")])
    def test_a_blank_or_repeated_name_is_refused(self, a: str, b: str) -> None:
        assert normalize_switch_pair(a, b) is None


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("ocp-c2.2d-mtl-nyc-xyz987ab", "c2.2d"),
        ("ocp-C206D-mtl-tlv-abc123xy", "c206d"),
        ("ocp-c2.2-mtl-nyc-xyz987ab", "c2.2"),
        ("ocp-c201n-mtl-tlv-abc123xy", "c201n"),
        ("ocp-c2.2g-mtl-nyc-xyz987ab", "c2.2g"),
    ],
)
def test_a_letter_suffix_is_part_of_the_conf_type(name: str, expected: str) -> None:
    assert parse_conf_type(name) == expected
    assert normalize_conf_type(expected.upper()) == expected
