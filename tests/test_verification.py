"""Verify real generated artefacts and edited copies, using only synthetic inputs."""

import hashlib
import json
import shutil
from pathlib import Path

import pytest

from hag.application import ApplicationFields
from hag.build import build_materials
from hag.verification import verify_materials

MANIFEST = "代码提取清单.json"
REPORT = "校验报告.md"
PDF = "正式资料/Review Kit-代码.pdf"
FORM = "正式资料/申请表信息.txt"


def _build(root, fields=None, rows=101, name="Review Kit"):
    project = root / "project"
    project.mkdir()
    # Front/back selection draws from separate files.
    for index, start in enumerate(range(0, rows, 1550)):
        (project / f"source{index}.py").write_text(
            "".join(f"PRIVATE_CODE_{i} = {i}\n" for i in range(start, min(rows, start + 1550))),
            encoding="utf8",
        )
    return build_materials(project, name, "V1.0", output_dir=root / "out", fields=fields)


@pytest.fixture(scope="module")
def package(tmp_path_factory):
    fields = ApplicationFields(
        development_completed="2025-03-01",
        owner="PRIVATE_OWNER",
        owner_id_number="PRIVATE_ID",
        dev_tools="开发环境: Windows 11/开发工具: VS Code",
        main_functions="TEST " * 145,
        source_line_count="101",
    )
    built = _build(tmp_path_factory.mktemp("complete"), fields)
    assert built.ok, built.report.failures
    return built.output_dir


@pytest.fixture
def output(package, tmp_path):
    return shutil.copytree(package, tmp_path / "copy")


def _read(out):
    return json.loads((out / MANIFEST).read_text("utf8"))


def _save(out, manifest):
    (out / MANIFEST).write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf8")


def _replace_and_update_receipt(out, path, data):
    (out / path).write_bytes(data)
    manifest = _read(out)
    row = next(row for row in manifest["artifacts"] if row["path"] == path)
    row.update(bytes=len(data), sha256=hashlib.sha256(data).hexdigest())
    _save(out, manifest)


def _rejected(out, name=None):
    result = verify_materials(out)
    assert result["ok"] is False and result["next"] and result["summary"]
    assert any(
        item["status"] == "fail" and item["fix"] and (name is None or item["name"] == name)
        for item in result["checks"]
    ), result
    assert "PRIVATE_" not in json.dumps(result, ensure_ascii=False)
    return result


def test_complete_copy_read_only_and_private(output, monkeypatch):
    # A standalone copy has neither a project folder nor any source files.
    before = {p: p.read_bytes() for p in output.rglob("*") if p.is_file()}
    original_open = Path.open

    def guarded_open(path, mode="r", *args, **kwargs):
        assert path in before and mode == "rb"
        return original_open(path, mode, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "open", guarded_open)
        result = verify_materials(output)
    assert result["ok"] and result["rendered_pages"] == 3
    assert result["next"] and "3 页" in result["summary"]
    assert "PRIVATE_" not in json.dumps(result, ensure_ascii=False)
    assert all(
        set(item) == {"name", "status", "detail", "fix"} and item["status"] in {"ok", "warn"}
        for item in result["checks"]
    )
    assert before == {p: p.read_bytes() for p in output.rglob("*") if p.is_file()}


def test_no_form_and_stale_files(tmp_path):
    build = _build(tmp_path, rows=50)
    assert build.ok
    assert verify_materials(build.output_dir)["ok"]
    (build.output_dir / FORM).write_bytes(b"PRIVATE_OLD_FORM")
    (build.output_dir / "正式资料" / "PRIVATE_OLD.pdf").write_bytes(b"PRIVATE_OLD_PDF")
    result = verify_materials(build.output_dir)
    assert result["ok"] and result["rendered_pages"] == 1
    assert any(c["status"] == "warn" and "2 项未列入" in c["detail"] for c in result["checks"])
    assert "PRIVATE_" not in json.dumps(result, ensure_ascii=False)


def test_blocked_build_even_when_all_hashes_match(tmp_path):
    build = _build(tmp_path, ApplicationFields(owner="PRIVATE_OWNER"))
    assert not build.ok
    result = _rejected(build.output_dir, "校验报告")
    assert "阻断" in result["next"]


@pytest.mark.parametrize("name,rows,pages", [
    ("MCP\u6d4b\u8bd5\u7cfb\u7edf", 52, 2),
    ("Alpha \u4e2d\u5fc3 2.0", 3100, 60),
])
def test_mixed_script_headers_and_split_pages(tmp_path, name, rows, pages):
    build = _build(tmp_path, rows=rows, name=name)
    assert build.ok, build.report.failures
    result = verify_materials(build.output_dir)
    assert result["ok"] and result["rendered_pages"] == pages


def test_early_failure_with_a_report_but_no_manifest(tmp_path):
    build = _build(tmp_path, rows=0)
    assert not build.ok and not (build.output_dir / MANIFEST).exists()
    result = _rejected(build.output_dir)
    assert len([c for c in result["checks"] if c["status"] == "fail"]) == 2


def test_missing_directory_not_created(tmp_path):
    missing = tmp_path / "missing"
    _rejected(missing, "输出目录")
    assert not missing.exists()
    _rejected(tmp_path, "代码提取清单")


@pytest.mark.parametrize("path", [MANIFEST, REPORT, PDF, FORM])
def test_missing_and_linked_files(output, tmp_path, path):
    outside = tmp_path / "outside"
    (output / path).rename(outside)
    _rejected(output)
    (output / path).hardlink_to(outside)
    _rejected(output)


@pytest.mark.parametrize("path", [MANIFEST, REPORT, "正式资料", PDF, FORM, "."])
def test_reparse_point_rejected_before_open(output, monkeypatch, path):
    blocked = output / path
    monkeypatch.setattr("hag.verification.is_link", lambda p: p == blocked)
    original_open = Path.open

    def guarded_open(p, *args, **kwargs):
        assert p != blocked and blocked not in p.parents
        return original_open(p, *args, **kwargs)

    monkeypatch.setattr(Path, "open", guarded_open)
    _rejected(output)


@pytest.mark.parametrize("raw", [b"", b"{", b"\xff", b"null", b"[]", b'{"artifacts": []}'])
def test_invalid_manifest(output, raw):
    (output / MANIFEST).write_bytes(raw)
    _rejected(output, "代码提取清单")


@pytest.mark.parametrize("value", [0, -1, 3.0, True, "3", None])
def test_invalid_page_count(output, value):
    manifest = _read(output)
    manifest["rendered_pages"] = value
    _save(output, manifest)
    _rejected(output, "代码提取清单")


@pytest.mark.parametrize("key,value", [
    ("path", "../PRIVATE_FILE"), ("path", "正式资料/../Review Kit-代码.pdf"),
    ("path", r"正式资料\Review Kit-代码.pdf"), ("path", "正式资料/other.pdf"),
    ("path", "C:/PRIVATE_FILE"), ("path", "//host/share/PRIVATE_FILE"),
    ("path", PDF + ":PRIVATE_STREAM"), ("path", [PDF]),
    ("bytes", True), ("bytes", 0), ("sha256", "not-a-hash"), ("sha256", None),
])
def test_reject_invalid_receipt_before_reading_any_artifact(output, monkeypatch, key, value):
    manifest = _read(output)
    manifest["artifacts"][0][key] = value
    _save(output, manifest)
    original_open = Path.open

    def guarded_open(path, *args, **kwargs):
        assert path in {output / MANIFEST, output / REPORT}
        return original_open(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", guarded_open)
    _rejected(output, "代码提取清单")


@pytest.mark.parametrize("name", ["../PRIVATE", "sub/PRIVATE", r"sub\PRIVATE", "A:PRIVATE", "."])
def test_name_and_path_cannot_jointly_escape(output, name):
    manifest = _read(output)
    manifest["software_name"] = name
    manifest["artifacts"][0]["path"] = f"正式资料/{name}-代码.pdf"
    _save(output, manifest)
    _rejected(output, "代码提取清单")


@pytest.mark.parametrize("indices", [[], [1], [0, 0], [0, 1, 1], [0]])
def test_missing_or_duplicate_receipt(output, indices):
    manifest = _read(output)
    manifest["artifacts"] = [manifest["artifacts"][i] for i in indices]
    _save(output, manifest)
    _rejected(output)


def test_duplicate_json_key(output):
    raw = (output / MANIFEST).read_text("utf8")
    (output / MANIFEST).write_text('{"version":"PRIVATE_VERSION",' + raw[1:], encoding="utf8")
    _rejected(output, "代码提取清单")


@pytest.mark.parametrize("index", [0, 1])
@pytest.mark.parametrize("key", ["bytes", "sha256"])
def test_mismatched_receipts(output, index, key):
    manifest = _read(output)
    row = manifest["artifacts"][index]
    row[key] = row[key] + 1 if key == "bytes" else "0" * 64
    _save(output, manifest)
    result = _rejected(output)
    assert any("SHA-256" in c["detail"] and c["status"] == "fail" for c in result["checks"])


def test_bad_pdf_despite_matching_hash(output):
    _replace_and_update_receipt(output, PDF, b"PRIVATE_DATA")
    result = _rejected(output, "代码 PDF")
    assert result["rendered_pages"] == 0


def test_report_count_or_structure_cannot_be_silently_ignored(output):
    report = output / REPORT
    raw = report.read_text("utf8")
    for changed in (
        raw.replace("失败 0 项", "失败 1 项"),
        raw + "## 阻断项（须修正后才能提交）\n",
        raw.partition("## 通过项")[0],
        "PRIVATE_REPORT",
    ):
        report.write_text(changed, encoding="utf8")
        _rejected(output, "校验报告")


@pytest.mark.parametrize("key,value", [("version", "V2.0"), ("rendered_pages", 8)])
def test_pdf_is_read_independently_of_manifest(output, key, value):
    manifest = _read(output)
    manifest[key] = value
    _save(output, manifest)
    result = _rejected(output, "PDF 页数" if key == "rendered_pages" else "PDF 页眉")
    assert result["rendered_pages"] == 3


@pytest.mark.parametrize("before,after", [
    ("软件全称：Review Kit", "软件全称：PRIVATE_NAME"),
    ("版本号：V1.0", "版本号：1.0"),
    ("页数：3", "页数：4"),
    ("页数：3", "页数：3\n页数：3"),
    ("页数：3", ""),
])
def test_form_checks_remain_independent_of_hash(output, before, after):
    raw = (output / FORM).read_text("utf8")
    assert before in raw
    _replace_and_update_receipt(output, FORM, raw.replace(before, after).encode("utf8"))
    _rejected(output, "申请表字段")
