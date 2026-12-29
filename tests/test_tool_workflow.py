"""Exercise the public tools as a workflow, including their error responses."""

import copy
import json
import subprocess
import sys
from pathlib import Path

import pytest

from hag.layout import MANUAL_REQUIRED_CHAPTERS
from hag.server import (
    check_environment,
    check_fields,
    estimate_material,
    export_manual,
    generate_materials,
    inspect_project,
    probe_output_directory,
    review_manual,
    verify_materials,
)


def _form():
    return {
        "software_name": "样本软件", "version": "V1.0", "development_completed": "2025-09-01",
        "owner": "样本公司", "acquisition_mode": "继受取得",
    }


def _outline():
    return [{"title": title, "body": "正文由作者提供。"} for title in MANUAL_REQUIRED_CHAPTERS]


def test_readonly_then_opt_in(tmp_path):
    out = tmp_path / "planned" / "new"
    result = check_environment(str(out))
    assert not out.exists() and result["write_tested"] is False
    assert result["checks"][-1]["status"] == "warn"
    assert not probe_output_directory(str(out))["ok"] and not out.exists()
    sentinel = tmp_path / ".hag-write-test"
    sentinel.write_bytes(b"untouched")
    assert probe_output_directory(str(tmp_path))["ok"]
    assert sentinel.read_bytes() == b"untouched" and list(tmp_path.iterdir()) == [sentinel]


def test_empty_paths_are_not_implicit_access_to_working_directory(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    for result in [
        inspect_project(""), estimate_material(""),
        generate_materials("", "产品", "V1.0"), generate_materials(".", "产品", "V1.0", " "),
        verify_materials(""), probe_output_directory("  "),
    ]:
        assert not result["ok"] and result["next"]
    assert not list(tmp_path.iterdir())


def test_bounded_scan_includes_skip_totals_not_source_or_secrets(tmp_path):
    for i in range(101):
        (tmp_path / f"app{i}.py").write_text("sentinel = 1\nvalue = 3\n", encoding="utf8")
        (tmp_path / f"{i}.png").write_bytes(b".")
    (tmp_path / "private.hag.json").write_text("sensitive_value", encoding="utf8")
    result = inspect_project(str(tmp_path))
    assert result["source_files"] == 101 and result["skipped_count"] == 102
    assert len(result["candidates"]) == len(result["skipped"]) == 100
    assert result["candidates_truncated"] and result["skipped_truncated"]
    assert result["skipped_by_reason"] == {"generated": 101, "secret": 1}
    assert result["candidates"][0]["raw_lines"] == 2
    for private in ("private.hag.json", "sensitive_value", "sentinel"):
        assert private not in json.dumps(result)


def test_failed_scan_reports_skips_and_next_action(tmp_path):
    (tmp_path / "credentials.json").write_text("{}", encoding="utf8")
    scan = inspect_project(str(tmp_path))
    assert not scan["ok"] and scan["skipped_by_reason"] == {"secret": 1}
    assert scan["skipped"][0]["path"] == "[private]" and scan["next"]
    estimate = estimate_material(str(tmp_path))
    assert not estimate["ok"] and "inspect_project" in estimate["hint"]


def test_estimate_and_generation_share_output_filter_and_form(tmp_path):
    (tmp_path / "start.py").write_text("".join(f"a={i}\n" for i in range(150)), encoding="utf8")
    out = tmp_path / "copies"
    out.mkdir()
    (out / "old.py").write_text("old=123\n", encoding="utf8")
    kwargs = {"output_dir": str(out), "drop_cjk": True, "mask_secrets": True}
    estimate = estimate_material(str(tmp_path), **kwargs)
    assert estimate["ok"] and estimate["selected_files"] == {"start.py": 150}
    assert list(out.iterdir()) == [out / "old.py"]
    fields = _form()
    snapshot = copy.deepcopy(fields)
    result = generate_materials(str(tmp_path), "样本软件", "V1.0", fields=fields, **kwargs)
    assert result["ok"], result
    assert result["rendered_pages"] == estimate["rendered_pages"]
    assert "verify_materials" in result["next"]
    assert "权利取得方式：继受取得" in (out / "正式资料" / "申请表信息.txt").read_text("utf8")
    assert fields == snapshot
    before = {f.name: f.stat().st_mtime_ns for f in out.rglob("*")}
    assert verify_materials(str(out))["ok"]
    assert before == {f.name: f.stat().st_mtime_ns for f in out.rglob("*")}
    (out / "正式资料" / "申请表信息.txt").write_text("altered", encoding="utf8")
    checked = verify_materials(str(out))
    assert not checked["ok"] and checked["next"]


@pytest.mark.parametrize("key,value", [
    ("acquisition_mode", "unknown"), ("owner", ["not-text"]),
    ("work_type", {"source": "invalid"}), ("unknown_key", "private-value"),
    ("development_completed", "20250901"), ("publication_status", "已发表"),
])
def test_form_reports_bad_values_without_mutating_payload(key, value):
    fields = {**_form(), key: value}
    before = copy.deepcopy(fields)
    result = check_fields(fields)
    assert not result["ok"] and result["issue_count"] == len(result["issues"]) > 0
    assert "private-value" not in str(result)
    assert result["next"] and fields == before


def test_invalid_enum_blocks_writes_and_explains_correction(tmp_path):
    fields = {**_form(), "acquisition_mode": "sensitive"}
    result = generate_materials(str(tmp_path), "样本软件", "V1.0", fields=fields)
    assert not result["ok"] and "check_fields" in result["next"]
    assert "sensitive" not in str(result) and "继受取得" in result["error"]
    assert not list(tmp_path.iterdir())


def test_manual_empty_bodies_allowed_in_outline_only(tmp_path):
    outline = _outline()
    outline[3]["body"] = ""
    result = review_manual("样本", "V1.0", outline, 20)
    assert result["ok"] and result["missing_bodies"] == [4]
    result = export_manual("样本", "V1.0", outline, str(tmp_path / "draft.docx"))
    assert not result["ok"] and "第 4 章" in result["error"]
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("figures", [[None], [{"index": "a"}], "file", [{"index": True}]])
def test_manual_errors_identify_the_chapter(figures):
    outline = _outline()
    outline[2]["figures"] = figures
    result = review_manual("样本", "V1.0", outline, 20)
    assert not result["ok"] and "第 3 章" in result["problems"][0]
    assert result["next"]


def test_export_only_writes_once(tmp_path):
    pytest.importorskip("docx")
    args = ("系统", "2.0", _outline(), str(tmp_path / "draft.docx"))
    draft = export_manual(*args)
    assert draft["ok"] and draft["draft"] and draft["chapter_count"] == 6
    assert "F9" in draft["next"] and "rendered_pages" not in draft
    original = Path(args[-1]).read_bytes()
    second = export_manual(*args)
    assert not second["ok"] and "已存在" in second["error"]
    assert original == Path(args[-1]).read_bytes()


def test_core_can_still_import_without_docx_mcp_and_pydantic(tmp_path):
    code = """
import sys
sys.path.insert(0, sys.argv[1])
for module in ("docx", "mcp", "pydantic"):
    sys.modules[module] = None
from hag.server import check_fields, explain_rules, export_manual
from hag.layout import MANUAL_REQUIRED_CHAPTERS
assert not check_fields({})["ok"]
assert explain_rules()["lines_per_page"]["value"] == 50
chapters = [dict(title=title,body="content") for title in MANUAL_REQUIRED_CHAPTERS]
result = export_manual("App", "V1", chapters, "draft.docx")
assert not result["ok"] and "python-docx" in result["error"]
"""
    source = Path(__file__).resolve().parents[1] / "src"
    subprocess.run([sys.executable, "-B", "-c", code, str(source)], cwd=tmp_path, check=True)
    assert not list(tmp_path.iterdir())


def test_no_form_keeps_old_form(tmp_path):
    (tmp_path / "app.py").write_text("x = 1\n" * 150)
    out = tmp_path / "previous"
    previous = out / "正式资料" / "申请表信息.txt"
    previous.parent.mkdir(parents=True)
    previous.write_bytes(b"OLD")
    result = generate_materials(str(tmp_path), "样本软件", "V1.0", str(out))
    assert result["ok"] and result["form_written"] is False
    assert str(previous) not in result["files"] and previous.read_bytes() == b"OLD"
    assert any(item["id"] == "W-31" for item in result["warnings"])
    checked = verify_materials(str(out))
    assert checked["ok"] and any(item["status"] == "warn" for item in checked["checks"])


@pytest.mark.parametrize("update", [
    {"page_count": "²"}, {"page_count": "4" * 4400},
    {"owner": "User\n页数：9"}, {"owner_id_number": "TODO:PRIVATE"},
    {"main_functions": "a" * 601 + "\n软件全称：另一个名称"},
])
def test_invalid_form_prevents_writing(tmp_path, update):
    fields = {**_form(), **update}
    checked = check_fields(fields)
    assert not checked["ok"] and "PRIVATE" not in str(checked)
    (tmp_path / "app.py").write_text("x = 1\n" * 150)
    out = tmp_path / "previous"
    run = generate_materials(str(tmp_path), "样本软件", "V1.0", str(out), fields)
    assert not run["ok"] and run["blocking"] and "PRIVATE" not in str(run)
    assert not out.exists()


def test_normal_multiline_text_stays_valid():
    fields = {**_form(), "main_functions": "使用说明。" * 80 + "\n" + "示范操作。" * 40}
    assert check_fields(fields)["ok"]


def test_linked_ancestor(tmp_path, monkeypatch):
    from hag import discovery
    folder = tmp_path / "child"
    folder.mkdir()
    original = discovery.is_link
    monkeypatch.setattr(discovery, "is_link", lambda p: p == tmp_path or original(p))
    for fn in [probe_output_directory, check_environment, verify_materials,
               inspect_project, estimate_material]:
        assert not fn(str(folder))["ok"]
    assert not export_manual("测试", "V1.0", _outline(), str(folder / "draft.docx"))["ok"]
    assert not generate_materials(str(tmp_path.parent), "测试", "V1.0", str(folder))["ok"]
    assert not list(folder.iterdir())


def test_network_path_stops_before_filesystem_access(monkeypatch):
    from hag.discovery import local_directory

    def never(*args):
        pytest.fail("must reject before reading")

    monkeypatch.setattr("hag.discovery.is_link", never)
    with pytest.raises(ValueError):
        local_directory(Path(r"\\server.invalid\share\data"), allow_missing=True)
