import pytest

from sip_connect.formats import FormatError, bare_host, object_name, sip_uri, to_e164


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("918012345678", "+918012345678"),
        ("+91 80123 45678", "+918012345678"),
        ("0091-8012345678", "+918012345678"),
        ("+1 (415) 555-0100", "+14155550100"),
    ],
)
def test_to_e164(raw: str, expected: str) -> None:
    assert to_e164(raw) == expected


@pytest.mark.parametrize("raw", ["", "12345", "+91abc", "1" * 16])
def test_to_e164_rejects(raw: str) -> None:
    with pytest.raises(FormatError):
        to_e164(raw)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("sip:abc.sip.vobiz.ai", "abc.sip.vobiz.ai"),
        ("  SIP:sip.rtc.elevenlabs.io:5060 ", "sip.rtc.elevenlabs.io:5060"),
        ("sips:host.example;transport=tls", "host.example"),
        ("sip.retellai.com", "sip.retellai.com"),
    ],
)
def test_bare_host_strips_scheme(raw: str, expected: str) -> None:
    assert bare_host(raw) == expected


@pytest.mark.parametrize("raw", ["", "sip:", "has space.com", "user@host.com"])
def test_bare_host_rejects(raw: str) -> None:
    with pytest.raises(FormatError):
        bare_host(raw)


def test_sip_uri_adds_single_scheme() -> None:
    assert sip_uri("sip:x.sip.vapi.ai") == "sip:x.sip.vapi.ai"


def test_object_name() -> None:
    assert object_name("vapi", "ab12") == "vobiz-connect-vapi-ab12"
