"""Build an editable Word draft from supplied text, without reading images."""

from __future__ import annotations

import io
import os
from contextlib import suppress
from pathlib import Path

from .discovery import local_directory
from .layout import MANUAL_LAYOUT
from .manual import Manual, ManualError, assert_structure, chapter_number, figure_placeholder


def _word_bytes(manual: Manual) -> bytes:
    # Keep the rest of the server usable without the optional Word dependency.
    try:
        from docx import Document
        from docx.enum.text import WD_TAB_ALIGNMENT, WD_TAB_LEADER
        from docx.oxml import OxmlElement
        from docx.oxml.ns import qn
        from docx.shared import Cm, Pt, RGBColor
    except ImportError as exc:
        raise ManualError("导出 Word 需要 python-docx。请使用完整版或安装 hag[docx]。") from exc

    def add_field(paragraph, code: str) -> None:
        field = OxmlElement("w:fldSimple")
        field.set(qn("w:instr"), code)
        field.set(qn("w:dirty"), "true")
        paragraph._p.append(field)

    doc = Document()
    props = doc.core_properties
    props.title = f"{manual.software_name} {manual.version} 操作手册"
    props.author = ""
    props.last_modified_by = ""
    props.comments = ""
    section = doc.sections[0]
    section.page_width, section.page_height = Cm(21), Cm(29.7)
    section.left_margin = Cm(float(MANUAL_LAYOUT.margin_left_cm))
    section.right_margin = Cm(float(MANUAL_LAYOUT.margin_right_cm))
    section.top_margin = Cm(float(MANUAL_LAYOUT.margin_top_cm))
    section.bottom_margin = Cm(float(MANUAL_LAYOUT.margin_bottom_cm))
    width = section.page_width - section.left_margin - section.right_margin

    for name, family, size in (
        ("Normal", "宋体", float(MANUAL_LAYOUT.body_font_size_pt)),
        ("Heading 1", "黑体", 15), ("Title", "黑体", 18), ("Caption", "宋体", 10),
    ):
        style = doc.styles[name]
        style.font.name = "Calibri"
        style.font.size = Pt(size)
        style.font.color.rgb = RGBColor.from_string("222222")
        fonts = style.element.get_or_add_rPr().rFonts
        for attr in ("eastAsiaTheme", "asciiTheme", "hAnsiTheme"):
            fonts.attrib.pop(qn("w:" + attr), None)
        fonts.set(qn("w:eastAsia"), family)
    normal = doc.styles["Normal"].paragraph_format
    normal.space_after = Pt(4)
    normal.line_spacing = Pt(17)
    for name in ("Heading 1", "Title"):
        doc.styles[name].paragraph_format.line_spacing = 1.2

    header = section.header.paragraphs[0]
    header.style = "Normal"
    header.paragraph_format.tab_stops.add_tab_stop(width, WD_TAB_ALIGNMENT.RIGHT)
    header.add_run(f"{manual.software_name} {manual.version}\t")
    add_field(header, "PAGE")

    # Give readers an actual contents list even in viewers that do not calculate fields.
    doc.add_paragraph("操作手册 · 目录", style="Title")
    for i, chapter in enumerate(manual.chapters, start=1):
        row = doc.add_paragraph(f"{chapter_number(i)}、{chapter.title}\t")
        row.paragraph_format.tab_stops.add_tab_stop(
            width, WD_TAB_ALIGNMENT.RIGHT, WD_TAB_LEADER.DOTS
        )
        add_field(row, f"PAGEREF hagChapter{i} \\h")
    for i, chapter in enumerate(manual.chapters, start=1):
        heading = doc.add_heading(f"{chapter_number(i)}、{chapter.title}", level=1)
        if i == 1:
            heading.paragraph_format.page_break_before = True
        anchor = OxmlElement("w:bookmarkStart")
        anchor.set(qn("w:id"), str(i))
        anchor.set(qn("w:name"), f"hagChapter{i}")
        heading._p.insert(1, anchor)
        end = OxmlElement("w:bookmarkEnd")
        end.set(qn("w:id"), str(i))
        heading._p.append(end)
        for line in chapter.body.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
            doc.add_paragraph(line)
        for figure in chapter.figures:
            number = f"图 {i}-{figure.index}"
            doc.add_paragraph(figure_placeholder(number, figure.caption), style="Caption")
    update = OxmlElement("w:updateFields")
    update.set(qn("w:val"), "true")
    doc.settings.element.append(update)
    stream = io.BytesIO()
    doc.save(stream)
    return stream.getvalue()


def export_draft(manual: Manual, target: Path) -> int:
    """Write a new file only. Return the number of visible screenshot slots."""
    assert_structure(manual)
    for i, chapter in enumerate(manual.chapters, start=1):
        if not chapter.body.strip():
            raise ManualError(f"第 {i} 章「{chapter.title}」缺少正文，请补充后再导出")
    if target.suffix.casefold() != ".docx" or target.is_reserved() or ":" in target.name:
        raise ManualError("请选择有效的 .docx 文件名")
    try:
        target = local_directory(target.parent) / target.name
    except (OSError, ValueError) as exc:
        raise ManualError("请先选择已存在的本机普通目录") from exc
    if any(c in manual.software_name + manual.version for c in "\t\r\n"):
        raise ManualError("软件全称和版本号应为单行文本")
    try:
        data = _word_bytes(manual)
    except ValueError as exc:
        raise ManualError("正文、标题或图注含有 Word 不支持的字符，请检查控制字符。") from exc
    # Open exclusively before the try block so an existing file is never cleaned up.
    stream = target.open("xb")
    identity = None
    try:
        with stream:
            identity = os.fstat(stream.fileno())
            if stream.write(data) != len(data):
                raise OSError("未能完整写入 Word 草稿")
            stream.flush()
    except OSError:
        with suppress(OSError):
            if identity is not None and os.path.samestat(identity, target.lstat()):
                target.unlink()
        raise
    return sum(len(chapter.figures) for chapter in manual.chapters)
