"""The address rules: https only, no credentials, nothing a browser could read differently, and a
record only on its system's own host and port."""

import pytest
from django.core.exceptions import ValidationError

from external_systems.addresses import check_address, check_system_address, host_address, same_host

BASE = "https://images.example.org/viewer/"


@pytest.mark.parametrize(
    "address",
    [
        "https://images.example.org/viewer/?id=42#z=3",
        "https://images.example.org:8443/a%20b",
        "https://192.0.2.10/slide/7",
        "https://images/slide/7",
        "https://slide_images.example.org/7",
    ],
)
def test_a_complete_https_address_is_kept_as_written(address):
    assert check_address(f"  {address} ") == address


@pytest.mark.parametrize(
    "address",
    [
        "",
        "http://images.example.org/",
        "HTTPS://images.example.org/",
        "javascript:alert(1)",
        "//images.example.org/",
        "https://",
        "https:///slide",
        "https://user:word@images.example.org/",
        "https://@images.example.org/",
        "https://images.example.org\\@other.example.org/",
        "https://other.example.org\\.images.example.org/",
        "https://images.example.org/a b",
        "https://images.example.org/a\tb",
        "https://images.example.org/a\nb",
        "https://images.example.org/\u200b",
        "https://images%2Eexample.org/",
        "https://imäges.example.org/",
        "https://images.example.org:port/",
        "https://images.example.org:99999/",
        "https://images.example.org:0/",
        "https://\u212aiosk.example.org/",  # the Kelvin sign, which lower-cases to k
        "https://[images.example.org/",
        "https://images.example.org/" + "a" * 500,
    ],
)
def test_any_other_address_is_refused(address):
    with pytest.raises(ValidationError):
        check_address(address)


@pytest.mark.parametrize("address", [f"{BASE}?a=1", f"{BASE}#a"])
def test_a_system_address_has_no_query_or_fragment(address):
    with pytest.raises(ValidationError):
        check_system_address(address)


@pytest.mark.parametrize(
    ("address", "same"),
    [
        ("https://images.example.org/other", True),
        ("https://IMAGES.example.org:443/other", True),
        ("https://images.example.org:8443/viewer/", False),
        ("https://images.example.org:0/viewer/", False),
        ("https://images.example.org.other.example.org/viewer/", False),
        ("https://other.example.org/images.example.org/", False),
        ("https://sub.images.example.org/", False),
        ("not an address", False),
    ],
)
def test_a_record_is_on_its_systems_own_host_and_port(address, same):
    assert same_host(address, BASE) is same
    assert not same_host(address, "not an address")


@pytest.mark.parametrize(
    ("address", "start"),
    [(BASE, "https://images.example.org/"), ("https://A.example.org:8443/v/", None)],
)
def test_the_start_of_a_hosts_addresses(address, start):
    assert host_address(address) == (start or "https://a.example.org:8443/")
