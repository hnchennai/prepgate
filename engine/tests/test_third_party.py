# SPDX-License-Identifier: Apache-2.0
"""Every package a user installs is named in THIRD_PARTY.md with its licence (release check R5).

The names come from the lock files, for every platform, so a new dependency fails here until
its licence has been looked up and written down. Nothing is read from the network."""

import os
import re
import tomllib
from fnmatch import fnmatchcase
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).parents[2]
LISTED = REPO / "THIRD_PARTY.md"
# The constitution, section 4: OSI-approved licences, and open data licences for data files.
ALLOWED = {
    "0BSD",
    "Apache-2.0",
    "Apache-2.0 AND LGPL-3.0-or-later",
    "Apache-2.0 AND LGPL-3.0-or-later AND MIT",
    "Apache-2.0 OR MIT",
    "BSD-2-Clause",
    "BSD-3-Clause",
    "CC-BY-4.0",
    "GPL-2.0-or-later OR LGPL-2.1-or-later OR MPL-1.1",
    "ISC",
    "LGPL-3.0-or-later",
    "MIT",
    "MIT-0",
    "MIT-CMU",
    "MPL-2.0",
}


def python_packages(lock: Path, root: str) -> set[str]:
    packages = {p["name"]: p for p in tomllib.loads(lock.read_text())["package"]}
    found: set[str] = set()
    waiting = [root]
    while waiting:
        name = waiting.pop()
        if name in found:
            continue
        found.add(name)
        for needed in packages[name].get("dependencies", []):
            waiting.append(needed["name"])
            extras = packages[needed["name"]].get("optional-dependencies", {})
            for extra in needed.get("extra", []):
                waiting.extend(item["name"] for item in extras.get(extra, []))
    return found - {root}


def npm_packages() -> set[str]:
    lock = yaml.safe_load((REPO / "web" / "pnpm-lock.yaml").read_text())
    direct = lock["importers"]["."]["dependencies"]
    waiting = [f"{name}@{item['version']}" for name, item in direct.items()]
    found: set[str] = set()
    while waiting:
        key = waiting.pop()
        if key in found:
            continue
        found.add(key)
        entry = lock["snapshots"][key] or {}
        for group in ("dependencies", "optionalDependencies"):
            waiting.extend(f"{name}@{version}" for name, version in entry.get(group, {}).items())
    return {re.sub(r"\(.*", "", key).rsplit("@", 1)[0] for key in found}


def npm_tools() -> set[str]:
    lock = yaml.safe_load((REPO / "web" / "pnpm-lock.yaml").read_text())
    return set(lock["importers"]["."]["devDependencies"])


def python_tools() -> set[str]:
    """Development groups and build backends of both projects, without our own packages."""
    found: set[str] = set()
    for project in ("engine", "synth"):
        data = tomllib.loads((REPO / project / "pyproject.toml").read_text())
        for group in data.get("dependency-groups", {}).values():
            found.update(item for item in group if isinstance(item, str))
        found.update(data["build-system"]["requires"])
    return {re.split(r"[^\w.-]", item, maxsplit=1)[0] for item in found} - {"prepgate-synth"}


def listed(heading: str) -> dict[str, str]:
    """Name or pattern to licence, from the table under `heading`."""
    section = LISTED.read_text().split(f"## {heading}\n", 1)[1].split("\n## ", 1)[0]
    rows = re.findall(r"^\| (.+?) \| (.+?) \|$", section, flags=re.MULTILINE)
    table: dict[str, str] = {}
    for licence, names in rows:
        for name in re.findall(r"`([^`]+)`", names):
            assert name not in table, name
            table[name] = licence
    return table


@pytest.mark.parametrize("heading", ["Python packages", "npm packages", "Tools"])
def test_every_listed_licence_is_one_the_rules_allow(heading: str) -> None:
    table = listed(heading)
    assert table
    assert set(table.values()) <= ALLOWED


def test_every_python_package_is_listed_and_no_other() -> None:
    locked = python_packages(REPO / "engine" / "uv.lock", "prepgate-engine")
    locked |= python_packages(REPO / "synth" / "uv.lock", "prepgate-synth")
    assert len(locked) > 15
    assert set(listed("Python packages")) == locked


def test_every_npm_package_is_listed_once_and_no_other() -> None:
    locked, table = npm_packages(), listed("npm packages")
    assert len(locked) > 80
    for name in locked:
        assert len([row for row in table if fnmatchcase(name, row)]) == 1, name
    for row in table:
        assert any(fnmatchcase(name, row) for name in locked), row


def test_every_build_and_test_tool_is_listed() -> None:
    """Both ways, so a tool that is dropped from the list or from the project is found."""
    assert set(listed("Tools")) == npm_tools() | python_tools()


def test_a_wildcard_covers_only_builds_for_one_platform_or_one_family() -> None:
    """A broad pattern would take in a new package whose licence nobody looked up."""
    assert {name for name in listed("npm packages") if "*" in name} == {
        "@babel/*",
        "@img/sharp-darwin-*",
        "@img/sharp-libvips-*",
        "@img/sharp-linux-*",
        "@img/sharp-linuxmusl-*",
        "@img/sharp-win32-*",
        "@jridgewell/*",
        "@next/safe-image-optimization-*",
        "@next/swc-*",
    }


def test_the_licences_that_ask_for_more_than_a_credit_are_written_as_they_are() -> None:
    """A wrong but allowed licence passes the test above. These are the ones where it matters."""
    python, npm, tools = (listed(h) for h in ("Python packages", "npm packages", "Tools"))
    assert python["pyphen"] == "GPL-2.0-or-later OR LGPL-2.1-or-later OR MPL-1.1"
    assert npm["@img/sharp-libvips-*"] == "LGPL-3.0-or-later"
    assert npm["@img/sharp-win32-*"] == "Apache-2.0 AND LGPL-3.0-or-later"
    assert npm["@img/sharp-wasm32"] == "Apache-2.0 AND LGPL-3.0-or-later AND MIT"
    assert npm["caniuse-lite"] == "CC-BY-4.0"
    assert tools["axe-core"] == "MPL-2.0"


def test_every_font_and_picture_in_the_repo_is_one_that_notice_credits() -> None:
    kinds = {".ttf", ".otf", ".woff", ".woff2", ".png", ".jpg", ".jpeg", ".gif", ".ico", ".svg"}
    built = {"node_modules", ".next", ".venv", ".local", ".git"}
    found = set()
    for folder, below, names in os.walk(REPO):
        below[:] = [name for name in below if name not in built]
        for path in (Path(folder) / name for name in names):
            if path.suffix.lower() in kinds:
                found.add(path.relative_to(REPO).as_posix())
    pack, web = "engine/src/prepgate_engine/pack/fonts", "web/app/fonts"
    assert found == {
        f"{pack}/IBMPlexMono-Regular.ttf",
        f"{pack}/Inter-Regular.ttf",
        f"{pack}/Inter-SemiBold.ttf",
        f"{web}/IBMPlexMono-Regular.ttf",
        f"{web}/Inter-Medium.ttf",
        f"{web}/Inter-Regular.ttf",
        f"{web}/Inter-SemiBold.ttf",
    }


def test_notice_names_what_is_copied_into_the_repo() -> None:
    notice = (REPO / "NOTICE").read_text()
    for line in (
        "Copyright (c) 2016 The Inter Project Authors",
        'Copyright (c) 2017 IBM Corp. with Reserved Font Name "Plex"',
        "Copyright (c) 2023 shadcn",
        "engine/src/prepgate_engine/pack/fonts/",
        "web/app/fonts/",
        "web/components/ui/button.tsx",
        "Permission is hereby granted, free of charge",
        "THIRD_PARTY.md",
    ):
        assert line in notice, line
    assert "Apache License" in (REPO / "LICENSE").read_text()
    for folder in ("engine/src/prepgate_engine/pack/fonts", "web/app/fonts"):
        for family in ("Inter", "IBMPlexMono"):
            licence = REPO / folder / f"{family}-LICENSE.txt"
            assert "SIL OPEN FONT LICENSE" in licence.read_text()
