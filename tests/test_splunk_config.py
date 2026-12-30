"""The Splunk app (splunk/default/props.conf) has a stanza for every sourcetype the forwarder and the alert function
send, and no stanza for a sourcetype nobody sends."""

from __future__ import annotations

import re
from pathlib import Path

from test_alert_forwarder import fn

from dsiem_forwarder.settings import load_settings

ROOT = Path(__file__).resolve().parents[1]
PROPS = ROOT / "splunk" / "default" / "props.conf"
SOURCES = [ROOT / "src" / "dsiem_forwarder" / "settings.py", ROOT / "functions" / "alert-forwarder" / "func.py"]
# A complete string literal: the HEC source (an f-string with the environment label) does not match.
LITERAL = re.compile(r"""["'](oci:datasafe:[a-z]+)["']""")


def stanzas() -> set[str]:
    return set(re.findall(r"^\[([^\]]+)\]\s*$", PROPS.read_text(), flags=re.MULTILINE))


def literals() -> set[str]:
    return {name for path in SOURCES for name in LITERAL.findall(path.read_text())}


def sent() -> set[str]:
    settings = load_settings(
        {
            "DSIEM_ENVIRONMENT": "lab",
            "DSIEM_SOURCE_COMPARTMENT_OCID": "ocid1.compartment.oc1..example",
            "DSIEM_STATE_BUCKET": "bkt",
            "DSIEM_HEC_URL": "https://hec.example.com:8088",
            "DSIEM_HEC_TOKEN": "00000000-0000-0000-0000-000000000000",
        }
    )
    forwarder = {settings.sourcetype_audit, settings.sourcetype_heartbeat, settings.sourcetype_notice}
    function = {fn.SOURCETYPE_ALERT, fn.SOURCETYPE_EVENT}
    return forwarder | function


def test_the_source_scan_finds_every_default_sourcetype():
    assert literals() == sent()


def test_every_sourcetype_sent_has_a_props_stanza():
    missing = sorted(sent() - stanzas())
    assert not missing, f"splunk/default/props.conf has no stanza for {missing}"


def test_every_props_stanza_is_a_sourcetype_that_is_sent():
    unused = sorted(stanzas() - sent())
    assert not unused, f"splunk/default/props.conf has stanzas nobody sends: {unused}"
