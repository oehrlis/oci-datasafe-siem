"""docs/configuration.md is the operator reference: it must name every variable the forwarder reads and every exit
code it returns, and nothing it does not."""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping
from pathlib import Path

import pytest

from dsiem_forwarder import __main__ as entry
from dsiem_forwarder.settings import ConfigError, load_settings, log_level_from

ROOT = Path(__file__).resolve().parents[1]
DOC = (ROOT / "docs" / "configuration.md").read_text()
NAME = re.compile(r"\bDSIEM_[A-Z][A-Z0-9_]*[A-Z0-9]\b")


class RecordingEnv(Mapping[str, str]):
    """An empty environment that records every name the settings loader asks for."""

    def __init__(self) -> None:
        self.asked: set[str] = set()

    def __getitem__(self, key: str) -> str:
        self.asked.add(key)
        raise KeyError(key)

    def get(self, key: str, default: str | None = None) -> str | None:
        self.asked.add(key)
        return default

    def __iter__(self) -> Iterator[str]:
        return iter(())

    def __len__(self) -> int:
        return 0


def names_read() -> set[str]:
    env = RecordingEnv()
    log_level_from(env)
    with pytest.raises(ConfigError):  # an empty environment is invalid; every variable has been asked for by then
        load_settings(env)
    return env.asked


def test_the_recorder_sees_the_settings_reads():
    read = names_read()
    assert {"DSIEM_ENVIRONMENT", "DSIEM_HEC_REJECT_STOP", "DSIEM_OCI_PROFILE", "DSIEM_LOG_LEVEL"} <= read
    assert len(read) > 50


def test_every_variable_read_is_documented():
    missing = sorted(names_read() - set(NAME.findall(DOC)))
    assert not missing, f"docs/configuration.md does not name: {missing}"


def test_every_documented_variable_is_read():
    unknown = sorted(set(NAME.findall(DOC)) - names_read())
    assert not unknown, f"docs/configuration.md names variables the forwarder does not read: {unknown}"


def test_every_exit_code_is_documented():
    section = DOC.split("## Exit codes of the forwarder", 1)[1]
    rows = {int(m) for m in re.findall(r"^\| (\d+) \|", section, flags=re.MULTILINE)}
    codes = {value for name, value in vars(entry).items() if name.startswith("EXIT_") and isinstance(value, int)}
    assert codes == rows
