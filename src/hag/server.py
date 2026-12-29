"""MCP server exposing the material generator as callable tools.

The tools are deliberately separate rather than one do-everything entry point,
because several steps need a human decision in between. An agent can inspect a
project, propose which files to include, and only then generate material. A
single black-box call would have to make those decisions silently.

Every tool returns a plain dictionary. Failures are reported as data with
``ok: false`` and a reason, not raised, because an MCP client needs to show the
user what went wrong.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import fields as dataclass_fields
from pathlib import Path
from typing import Annotated, Any

from .application import (
    AcquisitionMode,
    ApplicationFields,
    DevelopmentMode,
    PublicationStatus,
    RightsScope,
    SoftwareCategory,
    WorkType,
    format_dev_tools,
    validate,
)
from .build import DEFAULT_OUTPUT_DIRNAME, build_materials
from .discovery import discover, local_directory, summarize_by_suffix
from .layout import LINES_PER_PAGE, MANUAL_REQUIRED_CHAPTERS
from .manual import ManualError, from_outline, plan_pages, validate_structure
from .pipeline import PipelineError

try:  # pragma: no cover - exercised only when the SDK is present
    from pydantic import Field
except ImportError:  # pragma: no cover - pydantic ships with mcp
    def Field(*, description: str = "", **_: Any) -> str:  # type: ignore[no-redef]
        return description


try:  # pragma: no cover - exercised only when the SDK is present
    from mcp.server.mcpserver import MCPServer
except ImportError:  # pragma: no cover
    try:  # mcp 1.x used a different module layout
        from mcp.server.fastmcp import FastMCP as MCPServer  # type: ignore[assignment]
    except ImportError:
        MCPServer = None  # type: ignore[assignment,misc]


try:  # pragma: no cover - exercised only when the SDK is present
    from mcp.types import ToolAnnotations
except ImportError:  # pragma: no cover
    ToolAnnotations = None  # type: ignore[assignment,misc]


_PROJECT_ROOT_DESCRIPTION = (
    "Local project directory, absolute or relative to the current working directory. "
    "Choose the smallest directory containing the source you want to inspect."
)
_INCLUDE_DESCRIPTION = (
    "Optional case-insensitive project-relative filters. *.py matches basenames at "
    "any depth, src/** matches the src tree, and plain strings match substrings."
)
_EXCLUDE_DESCRIPTION = (
    "Filters to omit, using include syntax, e.g. ['**/tests/**', '*.min.js']. "
    "Applied after include. An empty list omits nothing extra."
)
_APPLICATION_FIELDS_DESCRIPTION = (
    "Application fields. No network access, no disk writes. Validation returns ok, "
    "issue_count and issues instead of exceptions. Keys: software_name (required), "
    "short_name, version (required), category, development_completed (required, YYYY-MM-DD), "
    "development_mode, work_type, publication_status (已发表 or 未发表), first_publication_date "
    "(YYYY-MM-DD), first_publication_place, owner (required), owner_category, owner_country, "
    "owner_province, owner_id_type, owner_id_number, rights_scope, acquisition_mode "
    "(原始取得 or 继受取得), dev_hardware, run_hardware, dev_os, dev_tools, dev_ide, "
    "run_platform, run_support, languages, source_line_count, purpose, domain, "
    "main_functions, tech_features, page_count."
)
_CHAPTERS_DESCRIPTION = (
    "Ordered chapters with title and body. Required titles in order: "
    + " → ".join(MANUAL_REQUIRED_CHAPTERS)
    + ". Extra chapters before the last two need reason and evidence. Optional figures "
    "is an array of {index, caption}, starting at 1 within each chapter. "
    "Legacy image_path values are ignored, no images are read."
)


TOOL_DESCRIPTIONS = {
    "inspect_project": (
        "Run this local read-only inventory before estimate_material or generate_materials. "
        "It skips dependency/build trees, links, private configs, binary/generated files "
        "and files over 2 MiB. See counts by suffix and reason, plus the first 100 "
        "candidates and skips per list. Use an absolute path when the current working directory "
        "is uncertain. For cleaned line counts and page ranges use estimate_material."
    ),
    "estimate_material": (
        "Local dry run after inspect_project. Preview selected lines and file ranges "
        "without rendering a PDF or writing to disk. Uses 50 lines/page, all pages "
        "below 60 or the front and back 30. With both filters, exclude takes precedence. "
        "Match generate_materials filters, output_dir and cleaning options for a "
        "comparable estimate. Use explain_rules for the static rules."
    ),
    "generate_materials": (
        "Write a local code PDF, manifest and audit report. Omit fields to skip form output. "
        "Overwrites same-name files without backups. Preview with inspect_project and "
        "estimate_material, then check_fields and check_environment. Keep mask_secrets "
        "on unless the user has reviewed the source. It masks code only, not the form. "
        "drop_cjk changes extracted text. On ok=false, files may still exist. Resolve "
        "blocking fixes or the error hint before retrying. On success run verify_materials."
    ),
    "check_fields": (
        "Validate a local form before generate_materials. It does not generate or edit "
        "files. Publication status 已发表 requires both first publication date and place. "
        "Explicit dev_tools overrides dev_os plus dev_ide. Correct the reported fields "
        "yourself and recheck. Validation returns issues with blocking flags and "
        "issue_count, no exceptions, no network access and no disk writes."
    ),
    "check_environment": (
        "Check local Python, PDF libraries, fonts and output path before generate_materials. "
        "Read-only. Does not install dependencies, create directories or test writes. "
        "Use the intended output_dir to avoid checking the current working directory. "
        "Only call probe_output_directory if the user requests a real write test."
    ),
    "probe_output_directory": (
        "Test local write access only when explicitly requested, after check_environment. "
        "Creates, writes and removes a unique temporary file in an existing directory. "
        "Never creates the directory or overwrites existing files. Cleanup errors are "
        "reported. Use check_environment for a read-only assessment."
    ),
    "review_manual": (
        "Check a local manual outline and planned page budget before export_manual. "
        "Validates chapter order, extra chapter rationale, FAQ/glossary placement and "
        "figure numbering. Under 60 pages includes all pages, otherwise front and back 30. "
        "Read-only, no disk writes or network access. Use generate_materials for source code."
    ),
    "export_manual": (
        "Create a new local Word draft from supplied chapter text after review_manual. "
        "Requires nonempty bodies and an unused .docx path. Adds headings, contents, "
        "page fields and visible screenshot slots. Never opens image paths or rewrites "
        "the prose. Insert screenshots and update page fields in Word before final review."
    ),
    "verify_materials": (
        "Recheck an existing local generate_materials output without regenerating it. "
        "Compare the manifest, artifact sizes and hashes, PDF page count, form values "
        "when listed, and blocking report status. Review warnings and extra files "
        "before sharing. This checks consistency, not filing approval or authenticity."
    ),
    "explain_rules": (
        "Explain the built-in static layout and form rules with their sources. "
        "This local lookup does not read project files. Use inspect_project for a "
        "specific project and estimate_material for page counts."
    ),
}


_FIELD_ENUMS = {
    "category": SoftwareCategory,
    "development_mode": DevelopmentMode,
    "work_type": WorkType,
    "publication_status": PublicationStatus,
    "rights_scope": RightsScope,
    "acquisition_mode": AcquisitionMode,
}
_FIELD_KEYS = {item.name for item in dataclass_fields(ApplicationFields)} - {"extra"}


class _FieldError(ValueError):
    def __init__(self, field: str, message: str) -> None:
        self.field = field
        super().__init__(message)


def _fields_from_payload(payload: dict[str, Any]) -> ApplicationFields:
    """Handle every documented key, without echoing personal values on failure."""
    if not isinstance(payload, dict):
        raise _FieldError("fields", "请用对象传入申请表字段")
    if payload.keys() - _FIELD_KEYS - {"dev_ide"}:
        raise _FieldError("fields", "存在未识别的字段名，请对照 check_fields 的参数表")
    fields = ApplicationFields()
    for key, value in payload.items():
        if value is None:
            continue
        if not isinstance(value, (str, int, float)) or isinstance(value, bool):
            raise _FieldError(key, f"{key} 应为文本或数字")
        if key == "dev_ide":
            continue
        enum_type = _FIELD_ENUMS.get(key)
        if enum_type is not None:
            if value == "":
                continue
            try:
                setattr(fields, key, enum_type(value))
            except ValueError as exc:
                allowed = "、".join(item.value for item in enum_type)
                raise _FieldError(key, f"{key} 取值无效，可选值为{allowed}") from exc
        else:
            setattr(fields, key, str(value))
    if not fields.dev_tools and (fields.dev_os or payload.get("dev_ide")):
        fields.dev_tools = format_dev_tools(fields.dev_os, str(payload.get("dev_ide") or ""))
    return fields


def _problem(error: str, hint: str, *, retry: str) -> dict[str, Any]:
    return {"ok": False, "error": error, "hint": hint, "next": f"{hint}。请重试 {retry}。"}


def _bad_root(project_root: str, retry: str) -> dict[str, Any]:
    return _problem(
        f"not a directory: {project_root}",
        "请将 project_root 指向已存在且可读取的源码目录",
        retry=retry,
    )


def inspect_project(
    project_root: Annotated[str, Field(description=_PROJECT_ROOT_DESCRIPTION)],
) -> dict[str, Any]:
    """Inventory candidates before cleaning, with bounded, privacy-aware previews."""
    try:
        if not project_root.strip():
            return _bad_root(project_root, "inspect_project")
        root = local_directory(Path(project_root))
        result = discover(root)
    except (OSError, ValueError, RuntimeError):
        return _bad_root(project_root, "inspect_project")

    limit = 100
    preview = {
        "skipped_count": len(result.skipped),
        "skipped_by_reason": dict(Counter(s.reason.value for s in result.skipped)),
        "skipped_truncated": len(result.skipped) > limit,
        "skipped": [
            {"path": s.report_name, "reason": s.reason.value, "detail": s.detail}
            for s in result.skipped[:limit]
        ],
    }
    if not result.sources:
        return {
            **_problem("no source files found", "请核对项目目录与跳过原因", retry="inspect_project"),
            **preview,
            "source_files": 0,
            "candidates": [],
            "candidates_truncated": False,
        }

    return {
        "ok": True,
        "project_root": str(root),
        "source_files": len(result.sources),
        "total_bytes": result.total_bytes,
        "by_suffix": [
            {"suffix": suffix, "files": count, "bytes": size}
            for suffix, count, size in summarize_by_suffix(result.sources)
        ],
        "candidates": [
            {"path": item.rel_path, "bytes": item.size, "raw_lines": len(item.text.splitlines())}
            for item in result.sources[:limit]
        ],
        "candidates_truncated": len(result.sources) > limit,
        **preview,
        "next": "请用 estimate_material 查看清理后的行数和入选范围。",
    }


def estimate_material(
    project_root: Annotated[str, Field(description=_PROJECT_ROOT_DESCRIPTION)],
    include: Annotated[list[str] | None, Field(description=_INCLUDE_DESCRIPTION)] = None,
    exclude: Annotated[list[str] | None, Field(description=_EXCLUDE_DESCRIPTION)] = None,
    output_dir: Annotated[
        str | None,
        Field(description="Intended output directory to exclude from input. No files are created."),
    ] = None,
    drop_cjk: Annotated[
        bool, Field(description="Match generate_materials.drop_cjk when previewing cleaned lines.")
    ] = False,
    mask_secrets: Annotated[
        bool, Field(description="Preview masking before wrapping. Default true, returns no code.")
    ] = True,
) -> dict[str, Any]:
    """Predict the page split without rendering."""
    from .pipeline import run_code_pipeline
    from .render_pdf import FontError, HeaderSpec, RenderError

    try:
        if not project_root.strip():
            return _bad_root(project_root, "estimate_material")
        root = local_directory(Path(project_root))
        out = (local_directory(Path(output_dir), allow_missing=True)
               if output_dir else root / DEFAULT_OUTPUT_DIRNAME)
        excluded = [out / "正式资料" if out == root else out]
        result = run_code_pipeline(
            root,
            root / "unused.pdf",
            HeaderSpec("placeholder", "V1.0"),
            include=include, exclude=exclude, exclude_dirs=excluded,
            drop_cjk=drop_cjk, mask_secrets=mask_secrets, render=False,
        )
    except (PipelineError, FontError, RenderError, OSError, ValueError, RuntimeError) as exc:
        return _problem(
            str(exc), "先用 inspect_project 核对候选文件，再检查筛选条件、字体与脱敏提示",
            retry="estimate_material",
        )

    selection = result.selection
    return {
        "ok": True,
        "mode": selection.mode.value,
        "title": selection.title,
        "front_pages": selection.front_pages,
        "back_pages": selection.back_pages,
        "rendered_pages": selection.rendered_pages,
        "total_lines": selection.total_lines,
        "selected_lines": selection.rendered_lines,
        "selected_files": result.selected_files(),
        "selected_ranges": result.selected_ranges(),
        "masked_rows": result.cleaned.mask_report.total_replacements,
        "masking_enabled": mask_secrets,
        "mask_summary": result.cleaned.mask_report.summary(),
        "next": "请核对入选范围，把同一组筛选和清理参数传给 generate_materials。",
        "lines_per_page": LINES_PER_PAGE,
        "exact_30_30": selection.exact,
        "warnings": list(selection.warnings),
        "files": [
            {"path": f.rel_path, "material_lines": f.line_count}
            for f in result.cleaned.files
        ],
        "skipped_partial": list(result.cleaned.skipped_partial),
    }


def generate_materials(
    project_root: Annotated[str, Field(description=_PROJECT_ROOT_DESCRIPTION)],
    software_name: Annotated[
        str,
        Field(
            description=(
                "Required software full name, e.g. 'Student Information System'; used in "
                "page headers and the output PDF filename."
            )
        ),
    ],
    version: Annotated[
        str,
        Field(
            description=(
                "Required version string, e.g. 'V1.0'; compared verbatim with the "
                "application form."
            )
        ),
    ],
    output_dir: Annotated[
        str | None,
        Field(
            description=(
                "Defaults to project_root/软件著作权申请资料. Relative paths are resolved "
                "from the current working directory. "
                "Writes or overwrites existing same-name files without backups."
            )
        ),
    ] = None,
    fields: Annotated[
        dict[str, Any] | None,
        Field(
            description=(
                "Omit to leave any existing form untouched. If supplied, use check_fields "
                "keys, including owner and development_completed. Names and versions must "
                "match the header. Page count comes from the rendered PDF."
            )
        ),
    ] = None,
    include: Annotated[list[str] | None, Field(description=_INCLUDE_DESCRIPTION)] = None,
    exclude: Annotated[list[str] | None, Field(description=_EXCLUDE_DESCRIPTION)] = None,
    drop_cjk: Annotated[
        bool,
        Field(
            description=(
                "Default false. When true, removes Chinese-only explanation lines with no "
                "code and changes the rendered source; false preserves them."
            )
        ),
    ] = False,
    mask_secrets: Annotated[
        bool,
        Field(
            description=(
                "Default true. Masks secrets/credentials, private IPs, mainland mobile "
                "phone numbers, and email addresses with **** before writing the PDF. "
                "Set false "
                "only after confirming there is no sensitive content; false writes values "
                "verbatim."
            )
        ),
    ] = True,
) -> dict[str, Any]:
    """Generate the PDF, form values and report.

    By default the sixty pages are drawn from whichever files contain the least
    Chinese. `drop_cjk` additionally deletes lines that are Chinese prose with
    no code; that alters the source, so it is opt-in.
    """
    if not project_root.strip():
        return _bad_root(project_root, "generate_materials")
    if not software_name.strip():
        return _problem("software_name is required", "请补充软件全称", retry="generate_materials")
    if (not version.strip() or any(ord(ch) < 32 for ch in version)
            or version.splitlines() != [version]):
        return _problem("version is required", "请填写单行版本号", retry="generate_materials")
    if output_dir is not None and not output_dir.strip():
        return _problem(
            "output_dir is blank", "请指定有效的输出目录或省略 output_dir",
            retry="generate_materials",
        )
    try:
        parsed = _fields_from_payload(fields) if fields is not None else None
    except _FieldError as exc:
        return _problem(str(exc), "请先用 check_fields 校验并修正字段", retry="generate_materials")
    if parsed is not None:
        # Validate supplied values before touching a previous output directory.
        parsed.software_name = parsed.software_name or software_name
        parsed.version = parsed.version or version
        issues = validate(parsed)
        if parsed.software_name != software_name or parsed.version != version:
            return _problem(
                "申请表中的软件全称或版本与页眉不一致", "请统一软件全称和版本",
                retry="generate_materials",
            )
        if issues:
            return {
                "ok": False, "files": [], "form_written": False,
                "blocking": [
                    {"id": "I-14", "name": f"申请表 · {issue.field_name}",
                     "detail": issue.message, "fix": "修正字段后重试"}
                    for issue in issues
                ],
                "next": "未写入文件。请用 check_fields 核对申请表并修正后重试 generate_materials。",
            }
    try:
        built = build_materials(
            Path(project_root),
            software_name,
            version,
            output_dir=Path(output_dir) if output_dir else None,
            fields=parsed,
            include=include,
            exclude=exclude,
            drop_cjk=drop_cjk,
            mask_secrets=mask_secrets,
        )
    except PipelineError as exc:
        return _problem(
            str(exc), "请检查 project_root、软件全称和输出路径是否有效",
            retry="generate_materials",
        )
    except (OSError, ValueError) as exc:
        return _problem(
            f"文件或参数错误：{getattr(exc, 'strerror', None) or exc}",
            "请检查目录权限、文件占用和输入格式，必要时换一个空目录",
            retry="generate_materials",
        )
    except Exception as exc:
        return _problem(
            f"生成失败（{type(exc).__name__}）",
            "请运行 check_environment 并检查输出文件。若仍失败，请记录错误类型",
            retry="generate_materials",
        )

    pipeline = built.pipeline
    if built.ok and parsed is None:
        advice = "本次未生成申请表。请用 verify_materials 复核材料，勿误用旧版表格。"
    elif built.ok:
        advice = "请运行 verify_materials 复核输出目录，再核对报告和申请表信息。"
    elif pipeline is None:
        advice = "请检查 I-2 的失败原因、源码和筛选条件，先运行 estimate_material，再重新生成。"
    elif any(item.check_id == "I-14" for item in built.report.failures):
        advice = "请用 check_fields 核对申请表，逐项修正 blocking 后再调用 generate_materials。"
    else:
        advice = "请按 blocking 中的 fix 提示修正后重新生成，勿提交当前文件。"
    return {
        "ok": built.ok,
        "output_dir": str(built.output_dir),
        "files": [str(p) for p in built.files],
        "form_written": any(p.name == "申请表信息.txt" for p in built.files),
        "rendered_pages": pipeline.rendered_pages if pipeline else 0,
        "front_pages": pipeline.selection.front_pages if pipeline else 0,
        "back_pages": pipeline.selection.back_pages if pipeline else 0,
        "title": pipeline.selection.title if pipeline else "",
        "blocking": [
            {"id": c.check_id, "name": c.name, "detail": c.detail, "fix": c.fix}
            for c in built.report.failures
        ],
        "warnings": [
            {"id": c.check_id, "name": c.name, "detail": c.detail}
            for c in built.report.warnings
        ],
        "report": str(built.output_dir / "校验报告.md"),
        "next": advice,
    }


def check_fields(
    fields: Annotated[dict[str, Any], Field(description=_APPLICATION_FIELDS_DESCRIPTION)],
) -> dict[str, Any]:
    """Validate form values without generating anything."""
    try:
        parsed = _fields_from_payload(fields)
    except _FieldError as exc:
        return {
            "ok": False,
            "error": str(exc),
            "issue_count": 1,
            "issues": [
                {"field": exc.field, "message": str(exc), "authority": "字段格式", "blocking": True}
            ],
            "next": "请修正字段名或取值后重新调用 check_fields。",
        }
    issues = validate(parsed)
    return {
        "ok": not issues,
        "issue_count": len(issues),
        "issues": [
            {
                "field": i.field_name,
                "message": i.message,
                "authority": i.authority,
                "blocking": i.blocking,
            }
            for i in issues
        ],
        "next": (
            "请自行修正 issues 列出的字段后重新调用 check_fields。"
            if issues else "字段检查通过，可以用 generate_materials 生成材料。"
        ),
    }


def review_manual(
    software_name: Annotated[str, Field(description="Full name to use in the manual header.")],
    version: Annotated[str, Field(description="Version matching the application, e.g. V1.0.")],
    chapters: Annotated[list[dict[str, Any]], Field(description=_CHAPTERS_DESCRIPTION)],
    total_pages: Annotated[
        int, Field(description="Positive planned page count from the contents page onwards.")
    ],
) -> dict[str, Any]:
    """Validate a manual outline, without inferring its rendered page count."""
    from .manual import chapter_number

    try:
        manual = from_outline(software_name, version, chapters)
    except ManualError as exc:
        return {
            "ok": False, "problem_count": 1, "problems": [str(exc)],
            "chapters": [], "budget": {},
            "next": "请修正章节或图注字段后重试 review_manual。",
        }
    problems = validate_structure(manual)
    empty = [i for i, chapter in enumerate(manual.chapters, 1) if not chapter.body.strip()]

    budget: dict[str, Any] = {}
    try:
        if type(total_pages) is not int or total_pages < 1:
            raise ManualError("total_pages 应为正整数，请从目录页开始计数")
        planned = plan_pages(total_pages)
        budget = {
            "total_pages": planned.total_pages,
            "submitted_pages": planned.submitted_pages,
            "front_pages": planned.front_pages,
            "back_pages": planned.back_pages,
            "submits_everything": planned.submits_everything,
            "note": planned.note,
        }
    except ManualError as exc:
        problems.append(str(exc))

    return {
        "ok": not problems,
        "problem_count": len(problems),
        "problems": problems,
        "chapters": [
            f"{chapter_number(i)}、{c.title}" for i, c in enumerate(manual.chapters, 1)
        ],
        "budget": budget,
        "missing_bodies": empty,
        "next": (
            "请按 problems 调整大纲或页数，再运行 review_manual。" if problems else
            "请补充 missing_bodies 对应章节的正文后再导出。" if empty else
            "可用 export_manual 排版 Word 草稿，插图后请重新核对实际页数。"
        ),
    }


def export_manual(
    software_name: Annotated[str, Field(description="Full software name used in every header.")],
    version: Annotated[str, Field(description="Exact version, including any leading V.")],
    chapters: Annotated[list[dict[str, Any]], Field(description=_CHAPTERS_DESCRIPTION)],
    output_path: Annotated[
        str, Field(description="New .docx file in an existing local folder. Never overwritten.")
    ],
) -> dict[str, Any]:
    """Format supplied text only. No inferred screenshots, facts or final page counts."""
    from .manual_export import export_draft

    try:
        manual = from_outline(software_name, version, chapters)
        target = Path(output_path)
        slots = export_draft(manual, target)
    except FileExistsError:
        return _problem("文件已存在", "请指定一个未使用的 .docx 文件名", retry="export_manual")
    except ManualError as exc:
        return _problem(str(exc), "请按提示修正章节或导出设置", retry="export_manual")
    except (OSError, ValueError):
        return _problem("无法写入手册草稿", "请检查文件名和目录权限", retry="export_manual")
    return {
        "ok": True,
        "draft": True,
        "output_path": str(target),
        "chapter_count": len(manual.chapters),
        "screenshot_slots": slots,
        "next": (
            f"请在 Word 中补齐 {slots} 处截图，" if slots else "请在 Word 中检查版式，"
        ) + "全选并按 F9 更新页码，核对正文和实际页数后再导出 PDF。",
    }


def check_environment(
    output_dir: Annotated[
        str | None,
        Field(description="Output path to assess, defaulting to the current working directory. "
                          "A missing folder is not created. Permissions are estimated only."),
    ] = None,
) -> dict[str, Any]:
    """Read-only preflight. Probe writes require a separate tool call."""
    from .environment import run_all

    report = run_all(Path(output_dir) if output_dir else None)
    return {
        "ok": report.can_run,
        "checks": [
            {
                "name": i.name,
                "status": i.status.value,
                "detail": i.detail,
                "fix": i.fix,
            }
            for i in report.items
        ],
        "summary": report.to_text(),
        "write_tested": False,
        "next": ("未实际写入。如需实测，请主动选择 probe_output_directory。"
                 if report.can_run else "请按 checks 中的 fix 修正问题后重试。"),
    }


def probe_output_directory(
    output_dir: Annotated[
        str, Field(description="Existing local directory explicitly approved for a temporary write.")
    ],
) -> dict[str, Any]:
    """Opt-in only. Do not default to writing in the server working directory."""
    from .environment import Status, check_output_writable

    if not output_dir.strip():
        return _problem("请选择已有目录", "请指定 output_dir", retry="probe_output_directory")
    item = check_output_writable(Path(output_dir))
    return {
        "ok": item.status is Status.OK,
        "summary": item.detail,
        "next": item.fix or "试写成功，可继续生成材料。",
    }


def verify_materials(
    output_dir: Annotated[
        str,
        Field(description="Existing local output folder containing 代码提取清单.json and "
                          "校验报告.md. Select the parent of 正式资料. Files up to 64 MiB."),
    ],
) -> dict[str, Any]:
    """Check the saved material independently of the source project."""
    from .verification import verify_materials as verify_directory

    if not output_dir.strip():
        return _problem("请选择已有输出目录", "请指定 output_dir", retry="verify_materials")
    return verify_directory(Path(output_dir))


def explain_rules() -> dict[str, Any]:
    """State the layout rules and where each came from."""
    return {
        "lines_per_page": {
            "value": LINES_PER_PAGE,
            "authority": "《计算机软件著作权登记办法》第十条：程序每页不少于50行",
            "note": (
                "This is a floor, not a target. Raising it to 55 does not fit: "
                "A4 with 2cm margins gives 728.5pt of body area, and 55 lines at "
                "14pt need 770pt."
            ),
        },
        "pages": {
            "value": "front 30 + back 30",
            "authority": "第十条；不足60页提交全部",
            "note": "HAG can split a large file at a suitable line boundary after cleaning.",
        },
        "header": {
            "value": "left: software name + version; top right: page number",
            "authority": "中国版权保护中心《问题问答》",
            "note": "The version string is compared exactly, including the V.",
        },
        "comments": {
            "value": "removed",
            "authority": "行业实践（法规未明文规定）",
            "note": (
                "Some languages can only have whole-line comments removed; those "
                "files are reported as warnings for manual review."
            ),
        },
        "application_form": {
            "value": "values only, never the form itself",
            "authority": "中国版权保护中心《申请须知》《办理步骤》",
            "note": (
                "The form is filled in online and the signature page must be "
                "printed and signed by the applicant."
            ),
        },
    }


def create_server() -> Any:
    """Build the MCP server, or raise if the SDK is unavailable."""
    if MCPServer is None:
        raise RuntimeError(
            "the mcp package is not installed; install it with: pip install mcp"
        )

    from inspect import signature
    from . import __version__

    options = {"version": __version__} if "version" in signature(MCPServer).parameters else {}
    server = MCPServer("hag", **options)

    read_only_annotations = (
        ToolAnnotations(
            readOnlyHint=True,
            destructiveHint=False,
            idempotentHint=True,
            openWorldHint=False,
        )
        if ToolAnnotations is not None
        else None
    )
    write_annotations = (
        ToolAnnotations(
            readOnlyHint=False,
            destructiveHint=True,
            idempotentHint=False,
            openWorldHint=False,
        )
        if ToolAnnotations is not None
        else None
    )

    create_annotations = (
        ToolAnnotations(
            readOnlyHint=False,
            destructiveHint=False,
            idempotentHint=False,
            openWorldHint=False,
        )
        if ToolAnnotations is not None
        else None
    )

    for name, func, annotations in (
        ("inspect_project", inspect_project, read_only_annotations),
        ("estimate_material", estimate_material, read_only_annotations),
        ("generate_materials", generate_materials, write_annotations),
        ("check_fields", check_fields, read_only_annotations),
        ("check_environment", check_environment, read_only_annotations),
        ("probe_output_directory", probe_output_directory, create_annotations),
        ("verify_materials", verify_materials, read_only_annotations),
        ("review_manual", review_manual, read_only_annotations),
        ("export_manual", export_manual, create_annotations),
        ("explain_rules", explain_rules, read_only_annotations),
    ):
        server.tool(
            name=name,
            description=TOOL_DESCRIPTIONS[name],
            annotations=annotations,
        )(func)

    return server


def main() -> None:
    """Entry point used by the ``hag`` console script."""
    create_server().run()


__all__ = [
    "check_environment",
    "check_fields",
    "create_server",
    "estimate_material",
    "explain_rules",
    "export_manual",
    "generate_materials",
    "inspect_project",
    "main",
    "probe_output_directory",
    "review_manual",
    "verify_materials",
]
