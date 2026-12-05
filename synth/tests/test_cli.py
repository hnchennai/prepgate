# SPDX-License-Identifier: Apache-2.0
"""The command line, the verify command, and the generator's independence from the engine."""

import json
import re
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

from conftest import CI_FILES, SEED
from prepgate_synth import __version__
from prepgate_synth.cli import main

SYNTH = Path(__file__).parents[1]


def test_build_command_writes_the_set_and_verify_accepts_every_file(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["build", "--set", "ci", "--out", str(tmp_path / "out"), "--seed", str(SEED)]) == 0
    assert capsys.readouterr().out.count("wrote ") == len(CI_FILES)
    for name in CI_FILES:
        assert main(["verify", str(tmp_path / "out" / name)]) == 0, name
    assert capsys.readouterr().out.count("OK: ") == len(CI_FILES)


def test_verify_fails_on_a_changed_file_manifest_or_side_file(
    ci_dir: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    def fresh(tag: str) -> Path:
        folder = tmp_path / tag
        folder.mkdir()
        for path in ci_dir.glob("defects_2k.*"):
            (folder / path.name).write_bytes(path.read_bytes())
        return folder / "defects_2k.csv"

    data = fresh("data")
    raw = bytearray(data.read_bytes())
    raw[len(raw) // 2] ^= 1
    data.write_bytes(bytes(raw))
    assert main(["verify", str(data)]) == 1
    assert "SHA-256 differs" in capsys.readouterr().out

    data = fresh("count")
    manifest = data.with_name("defects_2k.manifest.json")
    m = json.loads(manifest.read_text("utf-8"))
    m["defects"][5]["count"] += 1
    manifest.write_text(json.dumps(m), "utf-8")
    assert main(["verify", str(data)]) == 1
    assert "does not match its count" in capsys.readouterr().out

    data = fresh("expected")
    manifest = data.with_name("defects_2k.manifest.json")
    m = json.loads(manifest.read_text("utf-8"))
    target = next(e for e in m["expected_findings"] if e["count"] > 0)
    target["count"] -= 1
    manifest.write_text(json.dumps(m), "utf-8")
    assert main(["verify", str(data)]) == 1
    assert "do not sum" in capsys.readouterr().out

    data = fresh("side")
    spans = data.with_name("defects_2k.spans.jsonl")
    spans.write_text(spans.read_text("utf-8").replace('"start":', '"start": ', 1), "utf-8")
    assert main(["verify", str(data)]) == 1

    data = fresh("gone")
    data.with_name("defects_2k.manifest.json").unlink()
    assert main(["verify", str(data)]) == 1
    assert main(["verify", str(tmp_path / "no_such_file.csv")]) == 1


def test_module_entry_point_runs() -> None:
    done = subprocess.run(
        [sys.executable, "-m", "prepgate_synth", "--version"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0 and done.stdout.strip() == __version__ == "0.1.2"
    project = tomllib.loads((SYNTH / "pyproject.toml").read_text("utf-8"))["project"]
    assert project["scripts"] == {"prepgate-synth": "prepgate_synth.cli:entry"}


def test_generator_is_independent_of_the_engine_and_of_extra_packages() -> None:
    pyproject = tomllib.loads((SYNTH / "pyproject.toml").read_text("utf-8"))
    assert [re.split(r"[<>=~! ]", d)[0] for d in pyproject["project"]["dependencies"]] == [
        "xlsxwriter"
    ]
    assert {re.split(r"[<>=~! ]", d)[0] for d in pyproject["dependency-groups"]["dev"]} == {
        "pytest",
        "ruff",
    }
    allowed = {
        "prepgate_synth", "xlsxwriter", "argparse", "collections", "csv", "dataclasses", "datetime",
        "hashlib", "io", "json", "pathlib", "random", "re", "sys",
    }  # fmt: skip
    for path in sorted((SYNTH / "src").rglob("*.py")):
        text = path.read_text("utf-8")
        for module in re.findall(r"^\s*(?:from|import)\s+([A-Za-z_][A-Za-z0-9_]*)", text, re.M):
            assert module in allowed, f"{path.name} imports {module}"
        assert "prepgate_engine" not in text and "config/" not in text, path.name
        assert not re.search(r"\b(time\.time|datetime\.now|date\.today|os\.environ)\b", text), (
            path.name
        )
        assert chr(0x2014) not in text, f"{path.name} holds an em dash"


def test_manifest_states_its_numbering(ci_dir: Path) -> None:
    for name in CI_FILES:
        m = json.loads(
            (ci_dir / name).with_suffix("").with_suffix(".manifest.json").read_text("utf-8")
        )
        f = m["file"]
        assert m["manifest_version"] == "1.0"
        assert f["row_numbering"] == "source_row_1_based"
        assert f["column_numbering"] == "position_1_based"
        assert f["span_unit"] == "unicode_code_points"
        assert m["generator"] == {
            "name": "prepgate-synth",
            "version": "0.1.2",
            "seed": SEED,
            "set": "ci",
            "fixture": m["generator"]["fixture"],
        }
        for key in ("columns", "structure", "defects", "overlaps", "expected_findings"):
            assert key in m, key
        for col in m["columns"]:
            assert {
                "position",
                "header",
                "role",
                "type",
                "protected",
                "leakage_suspect",
                "truth",
            } <= set(col)


def test_bad_out_path_and_generator_error_exit_with_a_fixed_message(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    occupied = tmp_path / "taken"
    occupied.write_text("x", "utf-8")
    assert main(["build", "--set", "ci", "--out", str(occupied)]) == 2
    assert capsys.readouterr().out == "FAIL: --out must be a folder, not a file\n"
    assert main(["build", "--set", "ci", "--out", str(occupied / "below")]) == 2
    assert capsys.readouterr().out == "FAIL: --out must be a folder, not a file\n"

    from prepgate_synth import cli
    from prepgate_synth.tape import GeneratorError

    def broken(*_: object) -> list[Path]:
        raise GeneratorError("accidental defect")

    monkeypatch.setattr(cli, "build_set", broken)
    assert main(["build", "--set", "ci", "--out", str(tmp_path / "ok")]) == 3
    out = capsys.readouterr().out
    assert out == "FAIL: the generator stopped. Do not use any file from this build.\n"
    done = subprocess.run(
        [sys.executable, "-m", "prepgate_synth", "build", "--set", "ci", "--out", str(occupied)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 2 and "Traceback" not in done.stderr and done.stderr == ""
