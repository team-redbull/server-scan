"""A conf id's dot (`c2.1`) is part of the server name, not the start of a DNS domain (ADR-0024)."""

from __future__ import annotations

import pytest

from app.infrastructure.openshift.records import clean_hostname

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    ("reported", "expected"),
    [
        ("ocp-c2.1-mtl-nyc-xyz987ab", "ocp-c2.1-mtl-nyc-xyz987ab"),
        ("OCP-C2.2d-mtl-nyc-xyz987ab", "ocp-c2.2d-mtl-nyc-xyz987ab"),
        ("ocp-c2.1-mtl-nyc-xyz987ab.example.com", "ocp-c2.1-mtl-nyc-xyz987ab"),
        ("ocp-c2.1-mtl-nyc-xyz987ab.lan", "ocp-c2.1-mtl-nyc-xyz987ab"),
        ("ocp-c206-mtl-tlv-abc123xy.example.com", "ocp-c206-mtl-tlv-abc123xy"),
        ("ocp-c2.example.com", "ocp-c2"),
        ("compute-5.example.com", "compute-5"),
        ("abc2.1.example.com", "abc2"),
        ("ocp-c2.2g-mtl-nyc-xyz987ab.example.com", "ocp-c2.2g-mtl-nyc-xyz987ab"),
        ("node1", "node1"),
        (".example.com", None),
    ],
)
def test_only_the_domain_is_stripped(reported: str, expected: str | None) -> None:
    assert clean_hostname(reported) == expected
