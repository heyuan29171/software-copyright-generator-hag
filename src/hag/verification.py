"""Read-only consistency checks on a finished HAG directory.

Receipts detect changes, but are not signatures. Never follow source paths in
the manifest or include the contents of files in diagnostics.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
from dataclasses import dataclass, field
from io import BytesIO
from pathlib import Path, PureWindowsPath

from .discovery import is_link, local_directory

_OFFICIAL = "正式资料"
_FORM = "申请表信息.txt"
_REBUILD = "请在新的空目录中重新生成材料，再复核。"
_MAX_BYTES = 64 * 1024 * 1024


@dataclass
class _Review:
    checks: list[dict[str, str]] = field(default_factory=list)
    pages: int = 0

    def add(self, name: str, status: str, detail: str, fix: str = "") -> None:
        self.checks.append(dict(name=name, status=status, detail=detail, fix=fix))

    def fail(self, name: str, detail: str, fix: str = _REBUILD) -> None:
        self.add(name, "fail", detail, fix)

    def result(self) -> dict:
        failures = [c for c in self.checks if c["status"] == "fail"]
        warnings = [c for c in self.checks if c["status"] == "warn"]
        summary = f"复核未通过，{len(failures)} 项失败" if failures else "复核通过"
        if self.pages:
            summary += f"，代码 PDF 共 {self.pages} 页"
        if warnings:
            summary += f"，{len(warnings)} 项提醒"
        remedies = failures or warnings
        return {
            "ok": not failures,
            "checks": self.checks,
            "summary": summary + "。",
            "rendered_pages": self.pages,
            "next": remedies[0]["fix"] if remedies else "请人工核对材料内容和提交范围。",
        }


def _read(path: Path) -> bytes:
    """Hash and parse the same snapshot. Reject links and special files before reading."""
    info = path.lstat()
    if is_link(path) or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError
    if not 0 < info.st_size <= _MAX_BYTES:
        raise ValueError
    with path.open("rb") as stream:
        opened = os.fstat(stream.fileno())
        if not os.path.samestat(info, opened) or opened.st_nlink != 1:
            raise ValueError
        data = stream.read(info.st_size + 1)
    if len(data) != info.st_size:
        raise ValueError
    return data


def _unique(pairs: list[tuple[str, object]]) -> dict:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError
    return result


def _manifest(root: Path) -> tuple[str, str, int, dict[str, dict]]:
    raw = _read(root / "代码提取清单.json").decode("utf8")
    data = json.loads(raw, object_pairs_hook=_unique)
    if not isinstance(data, dict):
        raise ValueError
    name, version = data.get("software_name"), data.get("version")
    for value in (name, version):
        if not isinstance(value, str) or not value.strip() or value.splitlines() != [value]:
            raise ValueError
    pages = data.get("rendered_pages")
    pdf = f"{name}-代码.pdf"
    if (
        re.search(r'[<>:"/\\|?*\x00-\x1f]', name) or name in {".", ".."}
        or PureWindowsPath(pdf).is_reserved() or type(pages) is not int or pages < 1
    ):
        raise ValueError

    allowed = {f"{_OFFICIAL}/{file}": file for file in (pdf, _FORM)}
    rows = data.get("artifacts")
    if not isinstance(rows, list) or len(rows) not in {1, 2}:
        raise ValueError
    receipts = {}
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("path"), str):
            raise ValueError
        file = allowed.get(row["path"])
        size, digest = row.get("bytes"), row.get("sha256")
        if (
            not file or file in receipts or type(size) is not int or size < 1
            or not isinstance(digest, str) or not re.fullmatch("[0-9a-f]{64}", digest)
        ):
            raise ValueError
        receipts[file] = row
    if pdf not in receipts:
        raise ValueError
    return name, version, pages, receipts


def _audit(root: Path, has_form: bool | None, review: _Review) -> None:
    try:
        lines = _read(root / "校验报告.md").decode("utf8").splitlines()
        if len(lines) < 3 or lines[:2] != ["# 校验报告", ""]:
            raise ValueError
        counts = re.fullmatch(r"通过 ([0-9]+) 项，警告 ([0-9]+) 项，失败 ([0-9]+) 项。", lines[2])
        if not counts:
            raise ValueError
        passed, warnings, failed = map(int, counts.groups())
        if failed or any(line.startswith("## 阻断项") for line in lines):
            review.fail("校验报告", "报告仍有阻断项。", "请先按校验报告修正阻断项，再重新生成。")
            return
        # A truncated report or a receipt silently dropping the form must not pass.
        ids = [
            match[1] for line in lines
            if (match := re.fullmatch(r"- \[([^\]]+)\] .+", line))
        ]
        if (
            "## 通过项" not in lines or len(ids) != passed or "I-15" not in ids
            or warnings != sum(line.startswith("### [") for line in lines)
            or bool(warnings) != ("## 警告项" in lines)
        ):
            raise ValueError
        if has_form is not None and ("I-14" in ids) != has_form:
            review.fail("校验报告", "报告与清单记录的申请表生成情况不一致。")
        elif warnings:
            review.add(
                "校验报告", "warn", f"无阻断项，报告中有 {warnings} 项警告。",
                "请查看校验报告中的警告并逐项核对。",
            )
        else:
            review.add("校验报告", "ok", "报告无阻断项。")
    except (OSError, ValueError):
        review.fail("校验报告", "报告缺失、不可安全读取或格式不完整。")


def _pdf(data: bytes, name: str, version: str, expected: int, review: _Review) -> None:
    try:
        from pypdf import PdfReader

        reader = PdfReader(BytesIO(data), strict=True)
        if reader.is_encrypted:
            raise ValueError
        review.pages = len(reader.pages)
        if review.pages != expected:
            review.fail("PDF 页数", f"实际 {review.pages} 页，清单记录 {expected} 页。")
            return
        for index, page in enumerate(reader.pages, 1):
            lines = (page.extract_text() or "").strip().splitlines()
            if len(lines) < 2 or lines[0].split() != f"{name} {version} {index}".split():
                review.fail("PDF 页眉", f"第 {index} 页正文为空，或名称、版本、页码不一致。")
                return
    except Exception:  # PDF parser exceptions may include fragments of private text.
        review.fail("代码 PDF", "无法回读 PDF，请确认文件完整、未加密且已安装 pypdf。")
        return
    review.add("PDF 页数和页眉", "ok", f"已回读 {review.pages} 页，名称、版本和页码一致。")


def _form(data: bytes, name: str, version: str, pages: int, review: _Review) -> None:
    try:
        lines = data.decode("utf8").splitlines()
        if not lines or lines[0] != "软件著作权登记申请表信息":
            raise ValueError
        for label, expected in (("软件全称", name), ("版本号", version), ("页数", str(pages))):
            prefix = f"{label}："
            if [line for line in lines if line.startswith(prefix)] != [prefix + expected]:
                review.fail("申请表字段", f"申请表中的{label}缺失、重复或与清单不一致。")
                return
    except ValueError:
        review.fail("申请表字段", "无法识别申请表格式。")
        return
    review.add("申请表字段", "ok", "软件全称、版本号和页数与清单一致。")


def verify_materials(output_dir: Path) -> dict:
    """Check existing output without writing files or opening any original source."""
    review = _Review()
    try:
        if ".." in Path(output_dir).parts:
            raise ValueError
        root = local_directory(output_dir)
        if is_link(root):
            raise ValueError
    except (OSError, TypeError, ValueError):
        review.fail("输出目录", "目录不存在、不可读取或包含链接。", "请选择本机的普通输出目录。")
        return review.result()

    try:
        name, version, pages, receipts = _manifest(root)
    except (OSError, ValueError, RecursionError):
        # A failed build may have written only its report, with no manifest.
        _audit(root, None, review)
        review.fail("代码提取清单", "清单缺失、不可安全读取、格式错误或未记录代码 PDF。")
        return review.result()
    review.add("代码提取清单", "ok", f"清单列出 {len(receipts)} 份正式资料。")
    _audit(root, _FORM in receipts, review)
    official = root / _OFFICIAL
    try:
        if is_link(official) or not official.is_dir():
            raise ValueError
        extras = 0
        for path in official.iterdir():
            if path.name not in receipts:
                info = path.lstat()
                if is_link(path) or (stat.S_ISREG(info.st_mode) and info.st_nlink > 1):
                    raise ValueError
                extras += 1
        if extras:
            review.add(
                "其他文件", "warn", f"正式资料中有 {extras} 项未列入清单，可能是旧材料。",
                "请按清单挑选文件，避免误发旧材料。",
            )
    except (OSError, ValueError):
        review.fail("正式资料目录", "目录缺失、不可读取或包含链接。")
        return review.result()

    for file, receipt in receipts.items():
        label = "申请表" if file == _FORM else "代码 PDF"
        try:
            data = _read(official / file)
        except (OSError, ValueError):
            review.fail(label, "文件缺失、为空、超过 64 MiB 或不可安全读取。")
            continue
        if len(data) != receipt["bytes"] or hashlib.sha256(data).hexdigest() != receipt["sha256"]:
            review.fail(label, "文件大小或 SHA-256 与清单不一致。")
            continue
        review.add(label, "ok", "文件大小和 SHA-256 与清单一致。")
        if file == _FORM:
            _form(data, name, version, pages, review)
        else:
            _pdf(data, name, version, pages, review)
    return review.result()
