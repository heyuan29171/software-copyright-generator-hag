"""Exercise the outline boundary and inspect the actual editable Word package."""

from __future__ import annotations

import builtins
import io
import os
import sys
from dataclasses import replace
from pathlib import Path
from xml.etree import ElementTree as ET
from zipfile import ZipFile

import pytest

from hag.layout import MANUAL_LAYOUT, MANUAL_REQUIRED_CHAPTERS
from hag.manual import ChapterKind, ManualError, from_outline
from hag.manual_export import export_draft

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
HEADINGS = [
    "一、说明", "二、功能特点", "三、系统要求", "四、各功能页面/模块",
    "五、批量复核", "六、常见问题解答", "七、术语表",
]


def outline() -> list[dict]:
    rows = [
        {"title": title, "body": f"正文 {i}"}
        for i, title in enumerate(MANUAL_REQUIRED_CHAPTERS, start=1)
    ]
    rows[0]["body"] = "  保留空格 <A & B>  \r\n\r\n\t第 2 行\r结尾\n"
    rows[3]["figures"] = [
        {"index": "1", "caption": "待复核列表"},
        {"index": 2, "caption": "选中两行"},
    ]
    rows.insert(4, {
        "title": " 批量复核 ", "body": "复核后返回列表。",
        "reason": "INTERNAL_REASON", "evidence": "INTERNAL_EVIDENCE",
        "figures": [{"index": 1, "caption": "复核记录"}],
    })
    return rows


@pytest.fixture
def word():
    return pytest.importorskip("docx")


@pytest.fixture
def draft(tmp_path, word):
    target = tmp_path / "操作手册.docx"
    manual = from_outline("复核工具", "V2.1", outline())
    assert manual.chapters[4].kind is ChapterKind.PROJECT_SPECIFIC
    assert export_draft(manual, target) == 3
    return target, word.Document(target)


def test_chapters_body_and_visible_screenshot_slots(draft):
    _, doc = draft
    paragraphs = doc.paragraphs
    headings = [p for p in paragraphs if p.style.name == "Heading 1"]
    assert [p.text for p in headings] == HEADINGS
    assert headings[0].paragraph_format.page_break_before
    assert [p.text for p in paragraphs if p.style.name == "Normal"][len(HEADINGS):] == [
        "  保留空格 <A & B>  ", "", "\t第 2 行", "结尾", "",
        "正文 2", "正文 3", "正文 4", "复核后返回列表。", "正文 5", "正文 6",
    ]
    captions = [p.text for p in paragraphs if p.style.name == "Caption"]
    assert len(captions) == 3
    for text, label in zip(captions, ("图 4-1", "图 4-2", "图 5-1"), strict=True):
        assert label in text and "截图预留" in text
    assert "待复核列表" in captions[0]
    assert "选中两行" in captions[1]
    assert "复核记录" in captions[2]


def test_legacy_chinese_chapter_numbers_still_produce_arabic_figure_labels(tmp_path, word):
    target = tmp_path / "manual.docx"
    manual = from_outline("Demo", "V1", outline())
    figures = manual.chapters[3].figures
    figures[0] = replace(figures[0], chapter_number="四")
    export_draft(manual, target)
    captions = [p.text for p in word.Document(target).paragraphs if p.style.name == "Caption"]
    assert "图 4-1" in captions[0] and "图 四-1" not in captions[0]


def test_contents_and_header_fields_point_at_real_chapters(draft):
    target, doc = draft
    assert "目录" in doc.paragraphs[0].text
    assert [p.text.rstrip("\t") for p in doc.paragraphs[1:1 + len(HEADINGS)]] == HEADINGS
    assert len(doc.sections) == 1
    section = doc.sections[0]
    assert not section.different_first_page_header_footer
    assert section.header.paragraphs[0].text.startswith("复核工具 V2.1\t")
    with ZipFile(target) as package:
        header = ET.fromstring(package.read("word/header1.xml"))
        document = ET.fromstring(package.read("word/document.xml"))
        settings = ET.fromstring(package.read("word/settings.xml"))
    assert header.find(f".//{W}fldSimple").get(W + "instr") == "PAGE"
    assert header.find(f".//{W}tabs/{W}tab").get(W + "val") == "right"
    assert settings.find(W + "updateFields").get(W + "val") == "true"
    fields = list(document.iter(W + "fldSimple"))
    anchored = [p for p in document.iter(W + "p") if p.find(W + "bookmarkStart") is not None]
    assert ["".join(t.text or "" for t in p.iter(W + "t")) for p in anchored] == HEADINGS
    starts = [p.find(W + "bookmarkStart") for p in anchored]
    assert len(fields) == len(starts) == len(HEADINGS)
    assert len({node.get(W + "name") for node in starts}) == len(starts)
    for field, bookmark in zip(fields, starts, strict=True):
        assert field.get(W + "instr").split()[:2] == ["PAGEREF", bookmark.get(W + "name")]
    assert [n.get(W + "id") for n in starts] == [
        n.get(W + "id") for n in document.iter(W + "bookmarkEnd")
    ]


def test_page_and_text_layout_follow_the_manual_settings(draft):
    _, doc = draft
    section = doc.sections[0]
    for attr in ("page_width", "page_height", "left_margin", "right_margin",
                 "top_margin", "bottom_margin"):
        config = attr if attr.startswith("page") else "margin_" + attr.split("_")[0]
        expected = float(getattr(MANUAL_LAYOUT, config + "_cm"))
        assert getattr(section, attr).cm == pytest.approx(expected, abs=0.002)
    normal = doc.styles["Normal"]
    assert normal.font.size.pt == float(MANUAL_LAYOUT.body_font_size_pt)
    for name, family in (("Normal", "宋体"), ("Caption", "宋体"),
                         ("Heading 1", "黑体"), ("Title", "黑体")):
        fonts = doc.styles[name].element.rPr.rFonts
        assert fonts.get(W + "eastAsia") == family
        for attr in ("eastAsiaTheme", "asciiTheme", "hAnsiTheme"):
            assert fonts.get(W + attr) is None


def test_never_reads_or_embeds_image_paths_or_private_metadata(tmp_path, word, monkeypatch):
    source = tmp_path / "PRIVATE_SCREENSHOT.png"
    source.write_bytes(b"PRIVATE_CONTENT")
    target = tmp_path / "manual.docx"
    rows = outline()
    rows[3]["figures"][0]["image_path"] = str(source)
    rows[3]["figures"][1]["image_path"] = "https://example.invalid/PRIVATE_REMOTE"

    def guard(opener):
        def checked(path, *args, **kwargs):
            assert "PRIVATE_" not in str(path)
            return opener(path, *args, **kwargs)
        return checked

    monkeypatch.setattr(builtins, "open", guard(builtins.open))
    monkeypatch.setattr(io, "open", guard(io.open))
    monkeypatch.setattr(os, "open", guard(os.open))
    monkeypatch.setattr(os, "stat", guard(os.stat))
    monkeypatch.setattr("socket.getaddrinfo", lambda *a, **kw: pytest.fail("network access"))
    monkeypatch.setenv("USERNAME", "PRIVATE_USERNAME")
    monkeypatch.setenv("USER", "PRIVATE_USERNAME")
    manual = from_outline("复核工具", "V2.1", rows)
    figures = manual.chapters[3].figures
    assert all(f.image_path is None for f in figures)
    # Callers can also construct Figure objects directly, bypassing outline parsing.
    figures[0] = replace(figures[0], image_path=str(source))
    export_draft(manual, target)
    props = word.Document(target).core_properties
    assert not props.author and not props.last_modified_by and not props.comments
    with ZipFile(target) as package:
        assert not any(name.startswith("word/media/") for name in package.namelist())
        metadata = ET.fromstring(package.read("docProps/app.xml"))
        assert not any(
            node.text for node in metadata if node.tag.rsplit("}", 1)[-1] in {"Manager", "Company"}
        )
        for name in package.namelist():
            assert "PRIVATE_" not in name
            data = package.read(name)
            assert b"PRIVATE_" not in data and b"INTERNAL_" not in data
            if name.endswith(".rels"):
                assert not any(r.get("TargetMode") == "External" for r in ET.fromstring(data))


def test_refuses_to_replace_a_previous_export(tmp_path, word):
    target = tmp_path / "manual.DOCX"
    first = from_outline("原文件", "V1", outline())
    export_draft(first, target)
    before = target.read_bytes()
    with pytest.raises(FileExistsError):
        export_draft(from_outline("其他文件", "V2", outline()), target)
    assert target.read_bytes() == before
    assert list(tmp_path.iterdir()) == [target]


@pytest.mark.parametrize("path", ["manual.pdf", "missing/manual.docx", "other:manual.docx"])
def test_invalid_destination_creates_nothing(tmp_path, path):
    with pytest.raises(ManualError, match="目录|文件名"):
        export_draft(from_outline("Demo", "V1", outline()), tmp_path / path)
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("name,version,rows", [
    (None, "V1", []), ("Demo", 1, []), ("Demo", "V1", None),
    ("Demo", "V1", [None]), ("Demo", "V1", [{"title": "a\nb"}]),
    ("Demo", "V1", [{"title": "a", "body": False}]),
    ("Demo", "V1", [{"title": "a", "figures": {}}]),
    ("Demo", "V1", [{"title": "a", "figures": [None]}]),
])
def test_malformed_outline_is_a_manual_error(name, version, rows):
    with pytest.raises(ManualError):
        from_outline(name, version, rows)


@pytest.mark.parametrize("index", [True, 1.0, None, 0, -1, "1.0", "not a number"])
def test_invalid_figure_index_never_becomes_a_valid_number(index):
    rows = outline()
    rows[3]["figures"][0]["index"] = index
    with pytest.raises(ManualError):
        from_outline("Demo", "V1", rows)


@pytest.mark.parametrize("issue,message", [
    ("missing", "缺少必备章节"), ("order", "顺序"), ("empty", "缺少正文"),
    ("no_body", "缺少正文"), ("reason", "理由"), ("evidence", "证据"),
    ("gap", "不连续"), ("caption", "图注"), ("header", "单行"), ("version", "版本号"),
])
def test_invalid_content_never_creates_a_file(tmp_path, issue, message):
    rows = outline()
    name, version = "Demo", "V1"
    if issue == "missing":
        rows.pop(1)
    elif issue == "order":
        rows[1], rows[2] = rows[2], rows[1]
    elif issue == "empty":
        rows[0]["body"] = " \n\t "
    elif issue == "no_body":
        del rows[-1]["body"]
    elif issue in ("reason", "evidence"):
        del rows[4][issue]
    elif issue == "gap":
        rows[3]["figures"][1]["index"] = 3
    elif issue == "caption":
        rows[3]["figures"][0]["caption"] = " "
    elif issue == "header":
        name = "Demo\nTest"
    elif issue == "version":
        version = ""
    with pytest.raises(ManualError, match=message):
        export_draft(from_outline(name, version, rows), tmp_path / "manual.docx")
    assert not list(tmp_path.iterdir())


def test_xml_control_characters_do_not_create_a_partial_file(tmp_path, word):
    rows = outline()
    rows[0]["body"] = "a\x01b"
    with pytest.raises(ManualError, match="字符"):
        export_draft(from_outline("Demo", "V1", rows), tmp_path / "manual.docx")
    assert not list(tmp_path.iterdir())


def test_missing_optional_docx_library_is_actionable(tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, "docx", None)
    manual = from_outline("Demo", "V1", outline())
    with pytest.raises(ManualError, match="python-docx"):
        export_draft(manual, tmp_path / "manual.docx")
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("stage", ["write", "short", "flush", "close", "replaced"])
def test_write_failure_does_not_leave_an_incomplete_file(tmp_path, word, monkeypatch, stage):
    target = tmp_path / "manual.docx"
    original_open = Path.open

    class FailingWriter(io.BufferedWriter):
        def write(self, data):
            if stage == "short":
                return super().write(data[:8])
            if stage == "write":
                super().write(data[:8])
                raise OSError("write failed")
            return super().write(data)

        def flush(self):
            super().flush()
            if stage == "flush":
                raise OSError("flush failed")

        def close(self):
            if not self.closed:
                super().close()
                if stage == "close":
                    raise OSError("close failed")
                if stage == "replaced":
                    # A later writer takes this path before cleanup runs.
                    other = tmp_path / "replacement.docx"
                    other.write_bytes(b"replacement")
                    other.replace(target)
                    raise OSError("replaced")

    def open_file(path, mode="r", *args, **kwargs):
        if path == target and mode == "xb":
            return FailingWriter(io.FileIO(path, mode))
        return original_open(path, mode, *args, **kwargs)

    monkeypatch.setattr(Path, "open", open_file)
    with pytest.raises(OSError, match="完整写入" if stage == "short" else stage):
        export_draft(from_outline("Demo", "V1", outline()), target)
    if stage == "replaced":
        assert target.read_bytes() == b"replacement"
    else:
        assert not list(tmp_path.iterdir())
