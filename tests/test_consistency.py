"""Consistency of version pins and CI settings that no single tool checks."""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FUNCTION = ROOT / "functions" / "alert-forwarder"


def pins(path: Path) -> dict[str, str]:
    """name -> version of the ``name==version`` lines of a requirements, constraints or lock file."""
    found: dict[str, str] = {}
    for line in path.read_text().splitlines():
        match = re.match(r"^([A-Za-z0-9._-]+)==([^\s;\\]+)", line)
        if match:
            found[match.group(1).lower().replace("_", "-")] = match.group(2)
    return found


def tool_versions() -> dict[str, str]:
    return dict(
        line.split("=", 1)
        for line in (ROOT / "tools.versions").read_text().splitlines()
        if re.match(r"^[A-Z0-9_]+=", line)
    )


def test_function_python_version_matches_the_ruff_target():
    ruff = tomllib.loads((ROOT / "pyproject.toml").read_text())["tool"]["ruff"]
    target = ruff["per-file-target-version"]["functions/**"]
    versions = set(re.findall(r"python(3\.\d+)", (FUNCTION / "Dockerfile").read_text()))
    assert len(versions) == 1, f"the Dockerfile must name exactly one Python version, found {sorted(versions)}"
    assert target == "py" + next(iter(versions)).replace(".", "")


def test_requirements_locks_agree_with_their_constraints():
    for folder in (ROOT, FUNCTION):
        constraints = pins(folder / "constraints.txt")
        lock = pins(folder / "requirements.lock")
        assert lock, f"{folder}/requirements.lock holds no pins: run make lock"
        # Lock-only names are platform-specific extras (colorama on Windows) that no Linux freeze lists.
        wrong = {
            name: (v, constraints[name]) for name, v in lock.items() if name in constraints and constraints[name] != v
        }
        assert not wrong, (
            f"{folder.name}: lock differs from constraints.txt (lock, constraints): {wrong}; run make lock"
        )
        direct = pins(folder / "requirements.txt")
        assert {n: v for n, v in direct.items() if lock.get(n) != v} == {}, (
            f"{folder.name}: direct pins missing in lock"
        )
        assert "--hash=sha256:" in (folder / "requirements.lock").read_text()


def test_function_lock_is_exactly_the_constraints_closure():
    # The image installs the lock with --no-deps: fdk's declared test tooling (pytest, Cython) must not be in it.
    lock = pins(FUNCTION / "requirements.lock")
    constraints = pins(FUNCTION / "constraints.txt")
    assert lock == constraints, (
        f"lock-only {sorted(lock.keys() - constraints.keys())}, "
        f"constraints-only {sorted(constraints.keys() - lock.keys())}: run make lock"
    )


def test_pyproject_lower_bounds_equal_the_tested_pins():
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
    direct = pins(ROOT / "requirements.txt")
    bounds = {}
    for spec in project["dependencies"] + project["optional-dependencies"]["dev"]:
        match = re.match(r"^([A-Za-z0-9._-]+)>=(.+)$", spec)
        assert match, f"{spec}: use a >= lower bound"
        bounds[match.group(1)] = match.group(2)
    for name, version in direct.items():
        assert bounds[name] == version, f"{name}: pyproject says >={bounds[name]}, requirements.txt pins {version}"
    versions = tool_versions()
    assert bounds["ruff"] == versions["RUFF_VERSION"]
    assert bounds["pytest"] == versions["PYTEST_VERSION"]


def test_ci_pins_actions_to_commit_shas_and_a_fixed_runner():
    workflow = (ROOT / ".github" / "workflows" / "ci.yml").read_text()
    uses = re.findall(r"^\s*-?\s*uses:\s*(\S+)", workflow, re.MULTILINE)
    assert uses
    unpinned = [u for u in uses if not re.search(r"@[0-9a-f]{40}$", u)]
    assert not unpinned, f"pin to a full commit SHA with the tag as a comment: {unpinned}"
    assert "ubuntu-latest" not in workflow
    assert (ROOT / ".github" / "dependabot.yml").is_file()


def test_runtime_images_have_no_stale_version_default():
    for path in (ROOT / "Containerfile", ROOT / "tools" / "hec-sink" / "Containerfile"):
        assert not re.search(r"^ARG VERSION=", path.read_text(), re.MULTILINE), (
            f"{path.name}: ARG VERSION needs no default"
        )
