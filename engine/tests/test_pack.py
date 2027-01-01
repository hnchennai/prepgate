# SPDX-License-Identifier: Apache-2.0
"""Slice 5a: the evidence pack. Spec section 9, AC 13 and 19 to 21, scenarios 7 and 8.

Criteria of the slice, by letter: A (ten sections, branding, footer on every page),
B (the mapping is config), D (the deletion record), F (masking limits word for word),
G (every number of sections 5 and 8 is the bundle's), I (same bundle, same bytes).
C is in `test_banned_words.py`, E in `test_leak.py` and the canary, H in
`test_ci_and_image.py`. Synthetic data only.
"""

import hashlib
import json
import re
import shutil
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest

from apply_helpers import KEY_HEX, WORKSPACE
from canary.sentinels import CANARY_FIXTURE
from helpers import REPO_CONFIG, config_with
from pack_helpers import (
    FOOTER,
    HEADINGS,
    KEEP_REASON,
    PACK,
    PRODUCT,
    bundle_run,
    one_line,
    pages,
    render_again,
    section,
)
from prepgate_engine import cli
from prepgate_engine.lineage import read_events
from prepgate_engine.pack.library import load_weasyprint
from test_banned_words import BANNED

README = Path(__file__).parents[1] / "README.md"
LIMITS_COPY = Path(__file__).parents[1] / "src" / "prepgate_engine" / "pack" / "masking_limits.md"
MAPPING = "regulatory/rbi-dg-draft-2026-07.yaml"
TAPE = "defects_2k.csv"
DATASET = "October book, made-up loans"


@pytest.fixture(scope="module")
def keyed() -> Iterator[None]:
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("PREPGATE_WORKSPACE_KEY_" + WORKSPACE.upper().replace("-", "_"), KEY_HEX)
        yield


@pytest.fixture(scope="module")
def bundle(ci_dir: Path, tmp_path_factory: pytest.TempPathFactory, keyed: None) -> Path:
    work = tmp_path_factory.mktemp("pack")
    source = work / "in" / TAPE
    source.parent.mkdir()
    shutil.copy(ci_dir / TAPE, source)
    extra = ("--synthetic", "--dataset-name", DATASET, "--source-system", "LMS export")
    extra += ("--owner", "Head of credit data", "--purpose", "Train a model of early default")
    return bundle_run(source, work, extra_inspect=extra)


@pytest.fixture(scope="module")
def text(bundle: Path) -> list[str]:
    return pages((bundle / PACK).read_bytes())


def events_of(bundle: Path) -> list[dict]:
    return read_events(bundle / "lineage.jsonl")


# --- A: spec AC 19 ---


def test_a_the_pack_is_in_the_bundle_and_in_the_manifest(bundle: Path) -> None:
    data = (bundle / PACK).read_bytes()
    assert data.startswith(b"%PDF-")
    manifest = json.loads((bundle / "manifest.json").read_text())
    assert manifest["files"][PACK] == {
        "sha256": hashlib.sha256(data).hexdigest(),
        "size": len(data),
    }
    events = events_of(bundle)
    done = [e for e in events if e["operation"] == "phase_completed"][-1]
    assert done["parameters"]["steps"][-3:] == ["score", "raw_file", "pack"]
    (written,) = [e for e in events if e["step"] == "pack"]
    assert written["operation"] == "pack_written"
    assert written["parameters"]["sha256"] == hashlib.sha256(data).hexdigest()
    assert written["parameters"]["pages"] == len(pages(data))
    assert cli.main(["verify-lineage", str(bundle / "lineage.jsonl")]) == 0


def test_a_ten_sections_in_order_and_the_credit_line_on_the_cover(text: list[str]) -> None:
    joined = one_line(" ".join(text))
    places = [joined.index(heading) for heading in HEADINGS]
    assert places == sorted(places), "the ten sections of spec section 9, in order"
    assert HEADINGS[0] in one_line(text[0])


def test_5c_a_without_a_branding_file_the_cover_says_prepgate_and_names_no_one(
    text: list[str],
) -> None:
    """Spec D41: a fresh clone has no `config/pack/branding.yaml`, so its packs carry no
    person's name. The cover's first line is the product alone."""
    assert text[0].splitlines()[0] == PRODUCT
    joined = one_line(" ".join(text))
    assert f"{PRODUCT} by" not in joined
    for part in ("Suresh", "Rajendran"):
        assert part not in joined, part


def test_a_every_page_has_the_footer_the_run_id_and_page_x_of_y(
    bundle: Path, text: list[str]
) -> None:
    run_id = events_of(bundle)[0]["run_id"]
    total = len(text)
    assert total > 3
    for number, page in enumerate(text, start=1):
        line = one_line(page)
        assert FOOTER in line, number
        assert f"Run {run_id}" in line, number
        assert f"Page {number} of {total}" in line, number


def test_a_the_cover_names_the_run_the_upload_the_engine_and_every_config_file(
    bundle: Path, text: list[str]
) -> None:
    cover = section(text, 1)
    events = events_of(bundle)
    loaded = next(
        e
        for e in events
        if e["operation"] == "file_loaded"
        and e["seq"] > max(i for i, x in enumerate(events) if x["operation"] == "phase_started")
    )
    assert DATASET in cover and events[0]["run_id"] in cover
    assert loaded["parameters"]["sha256"] in cover
    assert "IST" in cover and "engine 0.1.0" in cover.lower()
    manifest = json.loads((bundle / "manifest.json").read_text())
    for path, digest in manifest["config_hashes"].items():
        assert path in cover and digest in cover, path
        assert manifest["config_versions"][path] in cover
    # The external anchor: the head of the lineage log when the pack was drawn.
    (written,) = [e for e in events if e["step"] == "pack"]
    anchor = events[written["seq"] - 1]
    assert anchor["hash"] in cover and f"{anchor['seq'] + 1} events" in cover


def test_a_section_4_holds_the_dataset_metadata_and_says_not_given(text: list[str]) -> None:
    metadata = section(text, 4)
    assert "LMS export" in metadata and "Head of credit data" in metadata
    assert "Train a model of early default" in metadata
    assert re.search(r"Retention\s+not given", metadata)


def test_a_section_2_says_the_data_is_synthetic_when_the_run_inputs_say_so(
    text: list[str],
) -> None:
    scope = section(text, 2)
    assert "synthetic" in scope.lower()
    assert "draft" in scope and "15 Jul 2026" in scope and "17 Aug 2026" in scope


def test_a_section_3_has_a_tier_per_column_and_two_blank_criticality_columns(
    bundle: Path, text: list[str]
) -> None:
    classification = section(text, 3)
    assert "Business criticality" in classification and "Customer criticality" in classification
    columns = json.loads((bundle / "columns.json").read_text())
    for name in columns:
        assert name in classification, name
    assert "Restricted" in classification and "Confidential" in classification


def test_a_section_6_prints_the_keep_reason_and_refers_to_the_limits(text: list[str]) -> None:
    pii = section(text, 6)
    assert KEEP_REASON in pii
    assert "section 2" in pii
    assert "not proof the export is clean" in pii


def test_a_section_7_lists_the_transforms_and_how_to_verify_them(
    bundle: Path, text: list[str]
) -> None:
    lineage = section(text, 7)
    assert "prepgate-engine verify-lineage" in lineage
    events = events_of(bundle)
    for event in events:
        if event["step"] in ("standardise", "mask") and event["column"] is not None:
            assert f"{event['seq']} " in lineage, event["seq"]


def test_a_section_9_prints_every_mapping_row_unverified_and_the_cross_references(
    text: list[str],
) -> None:
    mapping = section(text, 9)
    for clause in ("¶38 to 40", "¶39", "¶41 to 42", "¶47 to 51", "¶52 to 55", "¶56 to 59"):
        assert clause in mapping, clause
    assert "Not covered" in mapping and "Third parties" in mapping
    assert "FREE-AI" in mapping and "DPDP Act and Rules" in mapping


def row_cells(mapping: str, keys: list[str]) -> list[str]:
    """The text of each row, from its key (a topic or an instrument) to the next one."""
    places, start = [], 0
    for key in keys:
        start = mapping.index(key, start)
        places.append(start)
        start += len(key)
    return [mapping[a:b] for a, b in zip(places, [*places[1:], len(mapping)], strict=True)]


def test_s3_every_mapping_and_cross_reference_row_prints_proposed_unverified(
    text: list[str],
) -> None:
    """Fix round 1, S3 and S6: each row's own Verified cell, and the exact count. The
    words appear nowhere else in the section."""
    from prepgate_engine.config import load_config
    from prepgate_engine.pack.config import load_pack_config

    pack = load_pack_config(load_config(REPO_CONFIG))
    mapping = section(text, 9)
    keys = [row.topic for instrument in pack.instruments for row in instrument.rows]
    keys += [ref.instrument for ref in pack.cross_references]
    rows = row_cells(mapping, keys)
    assert len(rows) == 12 + 3
    for key, row in zip(keys, rows, strict=True):
        assert "Proposed, unverified" in row, (key, row)
        assert row.count("unverified") == 1, (key, row)
    assert mapping.count("unverified") == mapping.count("Proposed, unverified") == 15


# --- B: spec AC 20, the mapping is config ---


def test_b_editing_the_mapping_yaml_changes_the_table_and_the_cover_with_no_code_change(
    bundle: Path, tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    edited = config_with(
        tmp_path,
        {
            MAPPING: [
                ("version: 0.1.1", "version: 0.1.2"),
                ("topic: Disposal", "topic: Disposal of raw files"),
                (
                    "coverage: partial\n    status: proposed\n"
                    '    verified_by: ""\n    verified_on: ""',
                    "coverage: partial\n    status: proposed\n"
                    "    verified_by: Asha Verma\n    verified_on: 2026-12-01",
                ),
            ]
        },
    )
    target = tmp_path / "pack.pdf"
    code, err = render_again(bundle, target, capfd, config=edited)
    assert code == 0, err
    edited_text = pages(target.read_bytes())
    mapping = section(edited_text, 9)
    assert "Disposal of raw files" in mapping
    assert "Asha Verma" in mapping and "1 Dec 2026" in mapping
    assert (
        mapping.count("unverified")
        == section(pages((bundle / PACK).read_bytes()), 9).count("unverified") - 1
    )
    cover = section(edited_text, 1)
    digest = hashlib.sha256((edited / MAPPING).read_bytes()).hexdigest()
    assert digest in cover and "0.1.2" in cover


# --- D: spec AC 13, scenarios 7 and 8 (engine side) ---


def test_d_keep_prints_not_deleted_local_run(text: list[str]) -> None:
    deletion = section(text, 10)
    assert "Not deleted, local run" in deletion


def test_d_delete_prints_the_deletion_time_its_check_and_the_upload_hash(
    tmp_path: Path, keyed: None
) -> None:
    source = tmp_path / "in" / "canary.csv"
    source.parent.mkdir()
    shutil.copy(CANARY_FIXTURE, source)
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    out = bundle_run(source, tmp_path, extra_apply=("--raw-retention", "delete"))
    assert not source.exists()
    deletion = section(pages((out / PACK).read_bytes()), 10)
    assert "Deleted" in deletion and "Not deleted" not in deletion
    assert digest in deletion and "IST" in deletion
    assert "checked: the file is gone" in deletion
    (event,) = [e for e in events_of(out) if e["operation"] == "raw_file_deleted"]
    assert event["seq"] < next(e["seq"] for e in events_of(out) if e["step"] == "pack")


# --- F: the masking limits are the README's, word for word ---


def readme_limits() -> str:
    readme = README.read_text(encoding="utf-8")
    start = readme.index("<!-- pack:masking-limits:start -->\n") + len(
        "<!-- pack:masking-limits:start -->\n"
    )
    return readme[start : readme.index("<!-- pack:masking-limits:end -->")]


def test_f_the_packs_copy_of_the_masking_limits_equals_the_readme() -> None:
    assert LIMITS_COPY.read_text(encoding="utf-8") == readme_limits()
    assert readme_limits().count("\n- ") >= 10


def test_f_the_pack_prints_every_masking_limit_word_for_word(text: list[str]) -> None:
    scope = section(text, 2)
    for bullet in readme_limits().strip().split("\n"):
        words = one_line(bullet.removeprefix("- ").replace("`", ""))
        assert words in scope, words


# --- G: every number of sections 5 and 8 is the bundle's ---


def numbers(text: str) -> list[str]:
    return re.findall(r"-?\d[\d,]*(?:\.\d+)?", text)


def indian(value: int) -> str:
    digits = str(value)
    if len(digits) <= 3:
        return digits
    head, tail = digits[:-3], digits[-3:]
    groups = []
    while len(head) > 2:
        groups.insert(0, head[-2:])
        head = head[:-2]
    return ",".join([head, *groups, tail]) if head else ",".join([*groups, tail])


def test_g_indian_grouping_of_the_test_matches_the_design() -> None:
    assert [indian(n) for n in (7, 999, 1000, 100000, 12345678)] == [
        "7",
        "999",
        "1,000",
        "1,00,000",
        "1,23,45,678",
    ]


def pooled(findings: list[dict], check_id: str) -> tuple[int, int] | None:
    counted = [
        f
        for f in findings
        if f["check_id"] == check_id
        and f["status"] == "ok"
        and f["count"] is not None
        and f["denominator"]
    ]
    if not counted:
        return None
    return sum(f["count"] for f in counted), sum(f["denominator"] for f in counted)


def test_g_section_5_numbers_equal_the_findings_files(bundle: Path, text: list[str]) -> None:
    checks = section(text, 5)
    before = json.loads((bundle / "findings_before.json").read_text())["findings"]
    after = json.loads((bundle / "findings_after.json").read_text())["findings"]
    ids = list(dict.fromkeys(f["check_id"] for f in after))
    assert len(ids) == 42
    rows = re.split(r"(?=\b(?:" + "|".join(map(re.escape, ids)) + r")\b)", checks)
    for check_id in ids:
        row = next(r for r in rows if r.startswith(check_id + " "))
        expected: list[str] = []
        for stage in (before, after):
            found = pooled(stage, check_id)
            if found is not None:
                count, denominator = found
                share = round(1 - count / denominator, 6)
                expected += [indian(count), indian(denominator), f"{share:.6f}"]
        tail = numbers(row)[-len(expected) :] if expected else []
        assert tail == expected, (check_id, row)
    failing = {
        (f["check_id"], f["column"]): f
        for f in after
        if f["status"] == "ok" and f["count"] and f["column"] is not None
    }
    assert failing, "the tape has failures to list"
    for (check_id, column), finding in failing.items():
        hit = re.search(
            re.escape(check_id)
            + r" "
            + re.escape(column)
            + r" [^A-Z]*?"
            + re.escape(indian(finding["count"]))
            + r" "
            + re.escape(indian(finding["denominator"])),
            checks,
        )
        assert hit, (check_id, column)


def test_g_section_8_numbers_equal_scores_json(bundle: Path, text: list[str]) -> None:
    readiness = section(text, 8)
    document = json.loads((bundle / "scores.json").read_text())
    titles = [item["title"] for item in document["results"]]
    for index, item in enumerate(document["results"]):
        start = readiness.index(f"{item['title']}: {item['verdict_label']}")
        end = (
            readiness.index(f"{titles[index + 1]}: ") if index + 1 < len(titles) else len(readiness)
        )
        card = readiness[start:end]
        score = item["score"]
        assert f"Score before {score['before']['score']:.2f}" in card
        assert f"after {score['after']['score']:.2f}" in card
        assert item["config"]["sha256"] in card and item["config"]["version"] in card
        for gate in item["gates"]:
            assert gate["name"] in card, gate["id"]
            if gate["measured"] is not None:
                assert str(gate["measured"]) in card, gate["id"]
        for lost in score["after"]["lost_points"]:
            assert f"{lost['check_id']} {lost['points']} {lost['share_of_loss']}" in card
        for name, subtotal in score["after"]["dimensions"].items():
            shown = "not measured" if subtotal["score"] is None else f"{subtotal['score']:.2f}"
            assert re.search(name.capitalize() + r"\S*\s+[\d.]+|" + name, card)
            assert shown in card, name
        for cannot in item["cannot_tell"]:
            assert cannot["text"] in card
        if item["export_mark"] == "not_for_live_outreach":
            assert "Not for live outreach" in card


# --- I: same bundle and config, same bytes ---


def object_difference(step: bytes, other: bytes) -> list[str]:
    """The first PDF object that differs, compared object by object (objects may sit in
    compressed object streams): its type and keys, and the differing key or data."""
    from io import BytesIO

    from pypdf import PdfReader
    from pypdf.generic import IndirectObject, StreamObject

    def plain(value: object, depth: int = 0) -> object:
        if isinstance(value, IndirectObject):
            return f"ref {value.idnum}"
        if isinstance(value, dict) and depth < 3:
            return {str(k): plain(v, depth + 1) for k, v in value.items()}
        if isinstance(value, list) and depth < 3:
            return [plain(v, depth + 1) for v in value]
        return repr(value)[:120]

    found: list[str] = []
    try:
        left, right = PdfReader(BytesIO(step)), PdfReader(BytesIO(other))
        size = max(int(left.trailer["/Size"]), int(right.trailer["/Size"]))
        for number in range(1, size):
            try:
                a = left.get_object(number)
                b = right.get_object(number)
            except Exception:
                continue
            kind = plain(
                {
                    k: a[k]
                    for k in ("/Type", "/Subtype")
                    if a is not None and hasattr(a, "keys") and k in a
                }
            )
            if isinstance(a, StreamObject) and isinstance(b, StreamObject):
                da, db = a.get_data(), b.get_data()
                if da != db:
                    shorter = min(len(da), len(db))
                    where = next((i for i in range(shorter) if da[i] != db[i]), shorter)
                    found.append(f"object {number} {kind} keys {sorted(map(str, a.keys()))}:")
                    found.append(
                        f"  data {len(da)} vs {len(db)} bytes, first difference at {where}"
                    )
                    found.append(f"  step {da[max(where - 16, 0) : where + 48]!r}")
                    found.append(f"  this {db[max(where - 16, 0) : where + 48]!r}")
                    return found
                a, b = {k: a[k] for k in a}, {k: b[k] for k in b}
            if plain(a) != plain(b):
                pa, pb = plain(a), plain(b)
                keys = (
                    sorted(set(pa) | set(pb))
                    if isinstance(pa, dict) and isinstance(pb, dict)
                    else []
                )
                differ = [k for k in keys if pa.get(k) != pb.get(k)]
                found.append(f"object {number} {kind}: differing keys {differ}")
                for k in differ[:3]:
                    found.append(f"  {k}: step {pa.get(k)!r} vs this {pb.get(k)!r}")
                return found
        found.append("no object differs: only the file layout (xref, object order) does")
    except Exception as error:  # a diagnostic must not hide the real assertion
        found.append(f"could not compare objects: {type(error).__name__}")
    return found


def pdf_difference(step: bytes, *others: bytes) -> str:
    """Where two renders differ, for a failure message. The test bundle is synthetic.

    Names the first PDF object whose decompressed content differs, the fonts each render
    embeds, and the first differing bytes, so a failure on another machine says why.
    """
    from io import BytesIO

    from pypdf import PdfReader

    def objects(data: bytes) -> tuple[list[bytes], list[str]]:
        reader = PdfReader(BytesIO(data))
        found: list[bytes] = []
        for page in reader.pages:
            found.append(page.get_contents().get_data() if page.get_contents() else b"")
        fonts = sorted(
            {
                str(font.get_object().get("/BaseFont"))
                for page in reader.pages
                for font in (page.get("/Resources") or {}).get("/Font", {}).values()
            }
        )
        return found, fonts

    lines = [f"step {len(step)} bytes"]
    base, base_fonts = objects(step)
    for number, other in enumerate(others, 1):
        if other == step:
            continue
        pages, fonts = objects(other)
        lines.append(f"render {number}: {len(other)} bytes; fonts {fonts} vs step {base_fonts}")
        for index, (left, right) in enumerate(zip(base, pages, strict=False)):
            if left != right:
                shorter = min(len(left), len(right))
                at = next((i for i in range(shorter) if left[i] != right[i]), shorter)
                lines.append(f"page {index + 1} content differs at {at}:")
                lines.append(f"  step {left[at : at + 120]!r}")
                lines.append(f"  this {right[at : at + 120]!r}")
                break
        else:
            lines.append("page contents equal: the difference is in metadata, fonts or the xref")
            limit = min(len(step), len(other))
            at = next((i for i in range(limit) if step[i] != other[i]), limit)
            lines.append(
                f"first raw difference at byte {at}: "
                f"{step[at : at + 80]!r} vs {other[at : at + 80]!r}"
            )
            lines.extend(object_difference(step, other))
    return "\n".join(lines)


def test_i_the_command_renders_the_same_bytes_as_the_step_twice(
    bundle: Path, tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    first, second = tmp_path / "one.pdf", tmp_path / "two.pdf"
    assert render_again(bundle, first, capfd)[0] == 0
    assert render_again(bundle, second, capfd)[0] == 0
    step_pdf = (bundle / PACK).read_bytes()
    assert first.read_bytes() == second.read_bytes() == step_pdf, pdf_difference(
        step_pdf, first.read_bytes(), second.read_bytes()
    )
    # The PDF's dates are the time of the lineage head it was drawn at, never the clock.
    from pypdf import PdfReader

    events = events_of(bundle)
    (written,) = [e for e in events if e["step"] == "pack"]
    anchor = events[written["seq"] - 1]["timestamp"]
    metadata = PdfReader(first).metadata
    stamp = anchor[:19].replace("-", "").replace("T", "").replace(":", "")
    assert metadata["/CreationDate"].startswith("D:" + stamp)
    assert metadata["/ModDate"] == metadata["/CreationDate"]
    assert metadata["/Producer"].startswith("WeasyPrint ")


def test_i_the_command_leaves_the_bundle_alone_and_refuses_to_write_into_it(
    bundle: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    before = {p.name: p.read_bytes() for p in bundle.iterdir()}
    code, err = render_again(bundle, bundle / "again.pdf", capfd)
    assert code == 1 and "[USAGE]" in err
    assert {p.name: p.read_bytes() for p in bundle.iterdir()} == before


def test_i_the_command_refuses_a_bundle_whose_files_do_not_match_the_manifest(
    bundle: Path, tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    copied = Path(shutil.copytree(bundle, tmp_path / "copied"))
    path = copied / "scores.json"
    path.write_text(path.read_text().replace('"verdict"', '"verdict" ', 1))
    code, err = render_again(copied, tmp_path / "p.pdf", capfd)
    assert code == 1 and "[PACK_BUNDLE_INVALID]" in err
    assert not (tmp_path / "p.pdf").exists()


# --- fix round 1, S4: a reader can check the cover's anchor with verify-lineage ---


def test_s4_the_covers_anchor_is_what_verify_lineage_reports_as_the_pack_anchor(
    bundle: Path, text: list[str], capfd: pytest.CaptureFixture[str]
) -> None:
    capfd.readouterr()
    assert cli.main(["verify-lineage", str(bundle / "lineage.jsonl")]) == 0
    said = capfd.readouterr().out.strip()
    found = re.fullmatch(
        r"OK (\d+) events, head ([0-9a-f]{64})\. Pack anchor: (\d+) events, hash ([0-9a-f]{64})"
        r", on the chain\.",
        said,
    )
    assert found, said
    total, head, anchored, anchor = found.groups()
    assert int(anchored) < int(total) and anchor != head
    cover = section(text, 1)
    shown = re.search(r"Lineage up to the pack: ([\d,]+) events, hash ([0-9a-f]{64})\.", cover)
    assert shown, cover
    assert (int(shown.group(1).replace(",", "")), shown.group(2)) == (int(anchored), anchor)
    assert "The full log continues after the pack is written" in cover
    assert "prepgate-engine verify-lineage shows both" in cover
    events = events_of(bundle)
    assert events[int(anchored) - 1]["hash"] == anchor


def test_s4_verify_lineage_refuses_a_pack_anchor_that_is_not_on_the_chain(
    tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    """A log and manifest rewritten together with a pack anchor that names another hash:
    the chain holds, the anchor does not."""
    from prepgate_engine.lineage import LineageWriter

    writer = LineageWriter(tmp_path / "lineage.jsonl", run_id="r1", config_hashes={})
    writer.emit(step="runner", operation="phase_started", parameters={"phase": "apply"})
    writer.emit(
        step="pack",
        operation="pack_written",
        parameters={"anchor_seq": 0, "anchor_hash": "0" * 64, "pages": 1},
    )
    capfd.readouterr()
    assert cli.main(["verify-lineage", str(tmp_path / "lineage.jsonl"), "--chain-only"]) == 1
    assert capfd.readouterr().out.strip() == "BROKEN the pack anchor is not on the chain"


# --- fix round 1, nits ---


def test_nit_wording_dates_and_counts(bundle: Path, text: list[str]) -> None:
    from prepgate_engine.pack.config import date_words

    inputs = json.loads((bundle / "run_inputs.json").read_text())
    as_of = date_words(__import__("datetime").date.fromisoformat(inputs["as_of_date"]))
    assert f"As-of date {as_of}" in section(text, 4)
    summary = json.loads((bundle / "findings_after.json").read_text())["summary"]
    opening = section(text, 5)[:900]
    assert f"{summary['findings_not_evaluable']} findings were not evaluable" in opening
    assert f"{summary['checks_not_run']} checks did not run" in opening
    for number in (6, 7):
        assert "checked for IDs, not for names" in section(text, number), number
    assert "no value and no token is printed" not in section(text, 6)


def test_nit_the_bottom_margin_is_20_mm_with_the_footer_in_it() -> None:
    from prepgate_engine.pack.render import stylesheet

    page = stylesheet()[stylesheet().index("@page") :]
    assert re.search(r"margin: 20mm;", page[: page.index("@bottom-left")])


def test_nit_section_2_names_the_rbi_draft_by_its_id_not_by_file_order(
    bundle: Path, tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    folder = config_with(tmp_path, {})
    text = (folder / MAPPING).read_text(encoding="utf-8")
    text = text.replace("instrument: rbi-dg-draft-2026-07", "instrument: aaa-other")
    text = text.replace(
        "title: Draft Guidance on Regulatory Expectations for Data Governance",
        "title: Another instrument",
    )
    (folder / "regulatory" / "aaa-other.yaml").write_text(text, encoding="utf-8")
    target = tmp_path / "pack.pdf"
    code, err = render_again(bundle, target, capfd, config=folder)
    assert code == 0, err
    scope = section(pages(target.read_bytes()), 2)
    assert "Draft Guidance on Regulatory Expectations for Data Governance" in scope
    assert "Another instrument" not in scope
    assert "Another instrument" in section(pages(target.read_bytes()), 9)


def test_nit_the_masking_limits_read_on_their_own() -> None:
    limits = LIMITS_COPY.read_text(encoding="utf-8")
    for phrase in ("(above)", "(D15)", "the ci set"):
        assert phrase not in limits, phrase


def test_r3_verify_lineage_needs_the_anchor_to_be_the_event_before_the_pack(
    tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    """Fix round 2, R3. An earlier real event of the chain is not the pack's anchor."""
    from prepgate_engine.lineage import LineageWriter

    writer = LineageWriter(tmp_path / "lineage.jsonl", run_id="r1", config_hashes={})
    first = writer.emit(step="runner", operation="phase_started", parameters={"phase": "apply"})
    writer.emit(step="score", operation="scores_written", parameters={"use_cases": 1})
    writer.emit(
        step="pack",
        operation="pack_written",
        parameters={"anchor_seq": 0, "anchor_hash": str(first["hash"]), "pages": 1},
    )
    capfd.readouterr()
    assert cli.main(["verify-lineage", str(tmp_path / "lineage.jsonl"), "--chain-only"]) == 1
    assert capfd.readouterr().out.strip() == "BROKEN the pack anchor is not on the chain"


# --- CI on Linux: the pack draws with its own fonts only, never a system font ---

EMBEDDED = {"Inter", "Inter-Semi-Bold", "Plex-Mono"}


def font_names(pdf: bytes) -> set[str]:
    """The base fonts of every page, without the subset tag (`ABCDEF+`)."""
    import io

    from pypdf import PdfReader

    names = set()
    for page in PdfReader(io.BytesIO(pdf)).pages:
        for font in (page["/Resources"].get("/Font") or {}).values():
            names.add(str(font.get_object()["/BaseFont"]).lstrip("/").split("+", 1)[-1])
    return names


def test_ci_a_glyph_the_pack_fonts_lack_draws_no_system_font() -> None:
    """A system font as fallback makes the bytes depend on the machine and on what
    fontconfig picked. Text the three fonts cannot draw stays in them (a missing glyph),
    and no other font is embedded."""
    from prepgate_engine.pack.render import render_pdf, stylesheet

    document = (
        f"<!doctype html><html><head><style>{stylesheet()}</style></head><body>"
        "<p>Plain text, <b>bold</b>, 漢字 சு \U0001f600 ☃</p>"
        "<p><code>column_name 漢 ☃</code></p></body></html>"
    )
    pdf, _ = render_pdf(document, datetime(2026, 11, 27, 10, 0, tzinfo=UTC))
    assert font_names(pdf) <= EMBEDDED, font_names(pdf)


def test_ci_fonts_trimmed_by_fonttools_carry_the_run_time_not_the_clock(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Without HarfBuzz-Subset (as on the CI runner) WeasyPrint trims fonts with
    fontTools, which stamps each font's head table with the clock. Two renders a few
    seconds apart then differ inside the embedded fonts. The run's own time is used."""
    import time

    load_weasyprint()
    import weasyprint.pdf.fonts

    from prepgate_engine.pack.render import render_pdf, stylesheet

    monkeypatch.setattr(weasyprint.pdf.fonts, "harfbuzz_subset", None)
    document = (
        f"<!doctype html><html><head><style>{stylesheet()}</style></head><body>"
        "<p>Plain text, <b>bold</b>.</p><p><code>column_name</code></p></body></html>"
    )
    made_at = datetime(2026, 11, 27, 10, 0, tzinfo=UTC)
    real = time.time
    first, _ = render_pdf(document, made_at)
    monkeypatch.setattr(time, "time", lambda: real() + 86_400 * 3)
    second, _ = render_pdf(document, made_at)
    assert first == second


def test_ci_the_pack_embeds_only_its_own_fonts(bundle: Path) -> None:
    assert font_names((bundle / PACK).read_bytes()) == EMBEDDED


# --- slice 5c: the cover credit comes from config (spec D41) ---

CREDIT = "Asha Verma"
BRANDING = "pack/branding.yaml"


def branded_config(parent: Path, text: str) -> Path:
    """A copy of the tracked repo config with `pack/branding.yaml` holding `text`."""
    folder = config_with(parent, {})
    (folder / BRANDING).write_text(text, encoding="utf-8")
    return folder


@pytest.fixture(scope="module")
def branded(tmp_path_factory: pytest.TempPathFactory, keyed: None) -> tuple[Path, Path]:
    """A run whose config holds a valid branding file: the bundle and the config."""
    work = tmp_path_factory.mktemp("branded")
    config = branded_config(work, f"version: 1\ncredit: {CREDIT}\n")
    source = work / "in" / "canary.csv"
    source.parent.mkdir()
    shutil.copy(CANARY_FIXTURE, source)
    return bundle_run(source, work, config=config), config


def test_5c_b_the_credit_is_the_covers_first_line_and_the_file_is_in_its_config_table(
    branded: tuple[Path, Path],
) -> None:
    bundle, config = branded
    text = pages((bundle / PACK).read_bytes())
    assert text[0].splitlines()[0] == f"{PRODUCT} by {CREDIT}"
    cover = section(text, 1)
    run_table = cover[cover.index("Config files of the run") : cover.index("Mapping and")]
    digest = hashlib.sha256((config / BRANDING).read_bytes()).hexdigest()
    assert re.search(re.escape(BRANDING) + r" 1 " + digest, run_table), run_table
    manifest = json.loads((bundle / "manifest.json").read_text())
    assert manifest["config_hashes"][BRANDING] == digest
    assert manifest["config_versions"][BRANDING] == "1"


def test_5c_d_the_command_renders_a_branded_run_to_the_steps_bytes(
    branded: tuple[Path, Path], tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    bundle, config = branded
    target = tmp_path / "again.pdf"
    code, err = render_again(bundle, target, capfd, config=config)
    assert code == 0, err
    again, step_pdf = target.read_bytes(), (bundle / PACK).read_bytes()
    assert pages(again)[0].splitlines()[0] == f"{PRODUCT} by {CREDIT}"
    assert again == step_pdf, pdf_difference(step_pdf, again)


# The words the pack never prints, put together here so that no source file holds one.
_BANNED = [word.capitalize() for word in BANNED]
# Each case: its id, the file's text and a part of its credit that must not be printed.
_OFF_SHAPE = [
    ("no-credit-key", "version: 1\n", None),
    ("empty", 'version: 1\ncredit: ""\n', None),
    ("blank", 'version: 1\ncredit: "   "\n', None),
    ("null", "version: 1\ncredit:\n", None),
    ("number", "version: 1\ncredit: 424242\n", "424242"),
    ("list", "version: 1\ncredit: [Asha, Verma]\n", "Asha"),
    ("date", "version: 1\ncredit: 1999-07-15\n", "1999"),
    ("81-chars", "version: 1\ncredit: " + "A" * 81 + "\n", "A" * 81),
    ("87-chars", "version: 1\ncredit: " + "Asha Verma " * 8 + "\n", "Asha"),
    ("tab", 'version: 1\ncredit: "Asha\\tVerma"\n', "Asha"),
    ("bell", 'version: 1\ncredit: "Asha\\aVerma"\n', "Asha"),
    ("newline-at-end", 'version: 1\ncredit: "Asha Verma\\n"\n', "Asha"),
    ("zero-width-space", 'version: 1\ncredit: "Asha\\u200bVerma"\n', "Asha"),
    ("right-to-left-override", 'version: 1\ncredit: "Asha\\u202eVerma"\n', "Asha"),
    ("line-separator", 'version: 1\ncredit: "Asha\\u2028Verma"\n', "Asha"),
    ("paragraph-separator", 'version: 1\ncredit: "Asha\\u2029Verma"\n', "Asha"),
    ("lone-surrogate", 'version: 1\ncredit: "Asha\\ud800Verma"\n', "Asha"),
    ("banned-word-1", f"version: 1\ncredit: Asha Verma {_BANNED[0]}\n", "Asha"),
    ("banned-word-2", f"version: 1\ncredit: {_BANNED[1].upper()} Asha\n", "Asha"),
    ("banned-word-3", f"version: 1\ncredit: Asha {_BANNED[2]}-Verma\n", "Asha"),
    ("unknown-key", "version: 1\ncredit: Asha Verma\nnote: Asha\n", "Asha"),
]


@pytest.mark.parametrize(
    ("body", "marker"),
    [(body, marker) for _, body, marker in _OFF_SHAPE],
    ids=[case for case, _, _ in _OFF_SHAPE],
)
def test_5c_c_a_branding_file_off_its_shape_is_refused_and_its_text_is_never_printed(
    bundle: Path,
    tmp_path: Path,
    capfd: pytest.CaptureFixture[str],
    body: str,
    marker: str | None,
) -> None:
    config = branded_config(tmp_path, body)
    target = tmp_path / "pack.pdf"
    capfd.readouterr()
    code = cli.main(
        ["pack", "--bundle", str(bundle), "--config", str(config), "--out", str(target)]
    )
    out, err = capfd.readouterr()
    assert code == 1 and not target.exists()
    refused, last = err.splitlines()[-2:]
    assert "[CONFIG_VALUE_INVALID]" in last
    assert json.loads(refused)["config_file"] == BRANDING
    printed = out + err
    for word in ("Verma", *_BANNED, *([marker] if marker else [])):
        assert word.lower() not in printed.lower(), word


def test_5c_c_the_run_is_refused_by_a_branding_file_off_its_shape(
    tmp_path: Path, keyed: None, capfd: pytest.CaptureFixture[str]
) -> None:
    """The run itself, not only the pack command. The config is checked whole before any
    step (fix slice "config preflight"), so Inspect is refused and writes nothing, and an
    Apply whose file went bad after Inspect is refused before any step too."""
    bad = f"version: 1\ncredit: Asha {_BANNED[0]}\n"
    config = branded_config(tmp_path, bad)
    source = tmp_path / "in" / "canary.csv"
    source.parent.mkdir()
    shutil.copy(CANARY_FIXTURE, source)
    out = tmp_path / "out"
    base = ["run", "--input", str(source), "--out", str(out), "--config", str(config)]
    inspect = [*base, "--phase", "inspect", "--workspace", WORKSPACE, "--as-of", "2026-10-31"]
    apply = [*base, "--phase", "apply", "--workspace", WORKSPACE]

    def refused(printed: str) -> None:
        assert '"config_file": "pack/branding.yaml"' in printed
        assert "[CONFIG_VALUE_INVALID]" in printed.splitlines()[-1]
        assert "Asha" not in printed and _BANNED[0].lower() not in printed.lower()

    capfd.readouterr()
    assert cli.main(inspect) == 1
    refused("".join(capfd.readouterr()))
    assert not out.exists()
    (config / BRANDING).write_text(f"version: 1\ncredit: {CREDIT}\n", encoding="utf-8")
    assert cli.main(inspect) == 0
    (config / BRANDING).write_text(bad, encoding="utf-8")
    capfd.readouterr()
    assert cli.main(apply) == 1
    refused("".join(capfd.readouterr()))
    assert not (out / PACK).exists()


# --- D53 (slice 2b-2 fix round 1): purpose and retention are optional at upload ---


@pytest.mark.parametrize(
    ("purpose", "retention"),
    [(None, None), ("", ""), ("   ", None), (None, "")],
    ids=["both_null", "both_empty", "purpose_blank", "retention_empty"],
)
def test_d53_a_blank_purpose_or_retention_prints_not_given(
    purpose: str | None, retention: str | None
) -> None:
    from prepgate_engine.pack.build import Bundle, RunFacts, _metadata

    inputs: dict[str, object] = {"dataset_name": "Made-up book", "as_of_date": "2026-10-31"}
    inputs |= {"purpose": purpose, "retention": retention}
    bundle = Bundle(
        run_inputs=inputs,
        columns={},
        before={},
        after={},
        scores={},
        files=(),
        events=(),
        run_versions={},
    )
    run = RunFacts(
        run_id="r",
        engine_version="0.1.0",
        config_hashes={},
        inspect_started=None,
        apply_started=None,
        upload={"format": "csv", "encoding": "utf-8", "data_rows": 3, "column_count": 2},
        anchor={},
        inspect_events=0,
        apply_events=[],
    )
    html = _metadata(bundle, run)
    for label in ("Purpose", "Retention"):
        cell = re.search(rf"{label}</[^>]+>\s*<[^>]+>(.*?)</", html)
        assert cell is not None, label
        assert "not given" in cell.group(1), label
    assert "Made-up book" in html


def test_d53_a_given_purpose_and_retention_print_as_typed() -> None:
    from prepgate_engine.pack.build import Bundle, RunFacts, _metadata

    inputs = {"purpose": "Train a model", "retention": "Seven years", "as_of_date": None}
    bundle = Bundle(inputs, {}, {}, {}, {}, (), (), {})
    run = RunFacts("r", "0.1.0", {}, None, None, {"format": "csv"}, {}, 0, [])
    html = _metadata(bundle, run)
    assert "Train a model" in html and "Seven years" in html
