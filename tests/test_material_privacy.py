"""All fixtures are generated in temporary directories with synthetic data."""

import hashlib
import json
from pathlib import Path

import pytest
from pypdf import PdfReader

from hag.application import ApplicationFields
from hag.build import build_materials
from hag.discovery import SkipReason, discover
from hag.masking import MaskReport, mask_source
from hag.pipeline import PipelineError, _apply_filters, run_code_pipeline
from hag.render_pdf import HeaderSpec
from hag.server import estimate_material, inspect_project


def _write(base: Path, rel: str, text: str) -> Path:
    file = base / rel
    file.parent.mkdir(exist_ok=True, parents=True)
    file.write_text(text, encoding="utf8")
    return file


def test_profiles_private_files_and_links_are_not_ingested(tmp_path, monkeypatch):
    _write(tmp_path, "main.py", "x=1\n")
    for name in ("owner.hag.json", ".npmrc", ".netrc", "identity.pem", "id_ed25519",
                 "server.key", "service-account-data.json", "client_secret_demo.json"):
        _write(tmp_path, name, "INTERNAL_ONLY")
    _write(tmp_path, "renamed.data", json.dumps({
        "software_name": "App", "owner": "INTERNAL_ONLY",
        "main_functions": "test", "project_root": "private",
    }))
    _write(tmp_path, "node_modules/cache.js", "CACHE")
    _write(tmp_path, "linked/source.py", "PRIVATE")
    _write(tmp_path, "reference.py", "PRIVATE")
    monkeypatch.setattr("hag.discovery.is_link", lambda path: path.name in {"linked", "reference.py"})
    result = discover(tmp_path)
    assert [s.rel_path for s in result.sources] == ["main.py"]
    assert sum(x.reason == SkipReason.SECRET for x in result.skipped) == 9
    assert sum(x.reason == SkipReason.LINK for x in result.skipped) == 2
    assert "owner.hag.json" not in json.dumps(inspect_project(str(tmp_path)))


def test_utf16_bom_survives_binary_detection(tmp_path):
    (tmp_path / "main.py").write_bytes("title='样例'\n".encode("utf-16"))
    assert discover(tmp_path).sources[0].text == "title='样例'\n"


def test_globs_exclude_private_files_at_any_depth_before_cleaning(tmp_path):
    names = ["src/main.py", "src/private/value.py", "src/a/private/value.py",
             "tests/test.py", "src/tests/helper.py", "src/main.js"]
    for name in names:
        _write(tmp_path, name, "x=1")
    actual = _apply_filters(discover(tmp_path).sources, ["*.py"], ["src/**/private/**", "**/tests/**"])
    assert [f.rel_path for f in actual] == ["src/main.py"]
    assert [f.rel_path for f in _apply_filters(actual, [r"src\*.py"], [])] == ["src/main.py"]


def test_private_literals_are_removed_before_wrapping_and_pdf_export(tmp_path):
    project = tmp_path / "proj"
    fake_long = "BEGIN_SAMPLE_" + "H" * 240 + "_END_SAMPLE"
    private_marker = "PRIVATE" + " KEY"
    lines = [
        f'const api_key = "{fake_long}";',
        'const secret = ',
        '   "MULTI_SAMPLE";',
        'const password = ' + chr(96) + 'FIRST_SAMPLE',
        'SECOND_SAMPLE' + chr(96) + ';',
        'const content = "-----BEGIN ' + private_marker + '-----',
        'BLOCK_SAMPLE',
        '-----END ' + private_marker + '-----";',
        'const account = "C:/Users/SAMPLE_USER/project/";',
        'const other = "/home/SAMPLE_HOME/project";',
        'const id = "99000019991231000X";',
        'const email = "' + "a" * 87 + '@sample.invalid";',
        'const visible = "VISIBLE_TEST";',
    ]
    _write(project, "main.ts", "\n".join(lines))
    out = tmp_path / "out"
    result = build_materials(project, "Demo", "V1.0", output_dir=out, fields=ApplicationFields())
    assert result.pipeline and result.pipeline.pdf_path
    pdf = "".join(p.extract_text() for p in PdfReader(result.pipeline.pdf_path).pages)
    clean = "".join(line for page in result.pipeline.pages for line in page)
    for actual in (clean, pdf):
        assert "VISIBLE_TEST" in actual
        assert "****" in actual
        for marker in ("END_SAMPLE", "MULTI_SAMPLE", "FIRST_SAMPLE", "SECOND_SAMPLE",
                       "BLOCK_SAMPLE", "SAMPLE_USER", "SAMPLE_HOME", "9900001999", "sample.invalid"):
            assert marker not in actual
    manifest = json.loads((out / "代码提取清单.json").read_text("utf8"))
    assert manifest["masking"]["enabled"] and manifest["masking"]["rows"] >= 8
    assert len(manifest["artifacts"]) == 2
    for file in manifest["artifacts"]:
        data = (out / file["path"]).read_bytes()
        assert len(data) == file["bytes"]
        assert hashlib.sha256(data).hexdigest() == file["sha256"]
    assert fake_long in (project / "main.ts").read_text("utf8")


def test_failed_page_readback_preserves_previous_pdf(tmp_path, monkeypatch):
    _write(tmp_path, "main.py", "x=1\n")
    out = tmp_path / "report"
    old = _write(out, "正式资料/Demo-代码.pdf", "PREVIOUS")
    monkeypatch.setattr("hag.render_pdf.count_pdf_pages", lambda _: 0)
    result = build_materials(tmp_path, "Demo", "V1.0", output_dir=out)
    assert not result.ok
    assert old.read_text("utf8") == "PREVIOUS"
    assert not list(old.parent.glob(".hag-stage-*"))


def test_linked_output_is_never_overwritten(tmp_path):
    _write(tmp_path, "main.py", "x=1\n")
    other = _write(tmp_path, "original.txt", "KEEP")
    target = tmp_path / "report"
    target.mkdir()
    (target / "校验报告.md").hardlink_to(other)
    with pytest.raises(PipelineError):
        build_materials(tmp_path, "Demo", "V1.0", output_dir=target, render=False)
    assert other.read_text("utf8") == "KEEP"


def test_unterminated_private_block_does_not_leak_the_rest():
    with pytest.raises(ValueError):
        mask_source("-----BEGIN " + "PRIVATE KEY-----\nbody", "demo.ts", MaskReport())


def test_unmasked_runs_are_never_reported_as_clean(tmp_path):
    _write(tmp_path, "main.py", "token='demo'\n")
    result = build_materials(tmp_path, "Demo", "V1.0", render=False, mask_secrets=False)
    assert any(c.check_id == "W-29" for c in result.report.warnings)
    assert result.pipeline and result.pipeline.manifest()["masking"]["enabled"] is False


@pytest.mark.parametrize("name", ["../outside", "a/path", r"f\sub", "/absolute", "A:drive"])
def test_name_cannot_create_an_output_path(tmp_path, name):
    _write(tmp_path, "main.py", "x=1")
    with pytest.raises(PipelineError):
        build_materials(tmp_path, name, "V1.0", output_dir=tmp_path / "out", render=False)
    assert not (tmp_path / "out").exists()


def test_receipts_match_page_spans_and_masked_content(tmp_path):
    for name in ("a.ts", "b.ts"):
        _write(tmp_path, name, "".join(f"const n{n} = {n};\n" for n in range(2000)))
    run = run_code_pipeline(tmp_path, tmp_path/"none.pdf", HeaderSpec("Demo", "1"), render=False)
    manifest = run.manifest()
    ranges = manifest["selected_ranges"]
    assert manifest["selected_lines"] == 3000
    assert ranges[0]["page_start"] == 1 and ranges[-1]["page_end"] == 60
    sources = {f.rel_path:f.lines for f in run.cleaned.files}
    stream = [line for page in run.pages for line in page]
    for row in ranges:
        original = sources[row["path"]][row["cleaned_start"] - 1:row["cleaned_end"]]
        rendered = stream[row["material_start"] - 1:row["material_end"]]
        assert list(original) == rendered
    assert estimate_material(str(tmp_path))["selected_ranges"] == ranges


def test_selection_comparison_detects_edits_without_count_changes(tmp_path):
    out = tmp_path / "report"
    _write(tmp_path, "entry.py", "x = 1\n")
    build_materials(tmp_path,"Demo","1",output_dir=out,render=False)
    _write(tmp_path, "entry.py", "x = 2\n")
    _write(out, "正式资料/old.txt", "PRESERVE")
    second = build_materials(tmp_path,"Demo","2",output_dir=out,render=False)
    assert any(c.check_id=="W-31" for c in second.report.warnings)
    assert (out/"正式资料/old.txt").read_text("utf8")=="PRESERVE"
    diff = json.loads((out/"选材变化.json").read_text("utf8"))
    assert diff == [{"file":"entry.py", "before":1, "after":1,"content_changed":True}]
    third = build_materials(tmp_path,"Demo","3",output_dir=out,render=False)
    assert json.loads((out/"选材变化.json").read_text("utf8")) == []
    assert third.pipeline.selected_files() == {"entry.py":1}
