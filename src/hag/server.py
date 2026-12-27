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

from pathlib import Path
from typing import Annotated, Any

from .application import (
    ApplicationFields,
    DevelopmentMode,
    PublicationStatus,
    RightsScope,
    SoftwareCategory,
    WorkType,
    format_dev_tools,
    validate,
)
from .build import build_materials
from .discovery import discover, summarize_by_suffix
from .layout import LINES_PER_PAGE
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
    "Project directory path; absolute or relative to the current working directory. "
    "Read locally without modifying source files."
)
_INCLUDE_DESCRIPTION = (
    "Optional glob-style include filters, e.g. ['src/**', '*.py']; "
    "exclude takes precedence over include."
)
_EXCLUDE_DESCRIPTION = (
    "Optional glob-style exclude filters, e.g. ['**/tests/**', '*.min.js']; "
    "exclude takes precedence over include."
)
_APPLICATION_FIELDS_DESCRIPTION = (
    "Application form fields mapping validated locally (no network access, no disk "
    "writes, never throws exceptions). Keys: software_name (required), short_name, "
    "version (required), category, development_completed (required, YYYY-MM-DD), "
    "development_mode, work_type, publication_status, first_publication_date "
    "(required when published), first_publication_place (required when published), "
    "owner (required), owner_category, owner_country, owner_province, owner_id_type, "
    "owner_id_number, rights_scope, acquisition_mode, dev_hardware, run_hardware, "
    "dev_os, dev_tools, dev_ide, run_platform, run_support, languages, "
    "source_line_count, purpose, domain, main_functions, tech_features, page_count. "
    "Returns ok, issue_count, and issues."
)


TOOL_DESCRIPTIONS = {
    "inspect_project": (
        "Local read-only scan of a project directory: reports detected languages, "
        "candidate source files with usable line counts, and skipped files with "
        "reasons. project_root may be absolute or relative to the current working "
        "directory. Run this first, then call estimate_material to estimate pages or "
        "generate_materials to generate files. No network access and no disk writes."
    ),
    "estimate_material": (
        "Local read-only dry run that estimates how selected files split into "
        "identifying material as the front 30 pages and back 30 pages (first 30 and "
        "last 30), at 50 lines per page (30+30 = 60 pages total), without rendering or "
        "writing to disk. Run "
        "inspect_project first; call generate_materials to actually generate files. "
        "include/exclude are glob-style filters (e.g. ['src/**', '*.py'] and "
        "['**/tests/**']) and exclude takes precedence."
    ),
    "generate_materials": (
        "Local read/write tool that generates the source-code PDF, application form "
        "values, and verification report in output_dir, overwriting same-name files "
        "without backups. Before a long run, call inspect_project and estimate_material, "
        "plus check_fields and check_environment as needed. Returns ok=false with "
        "blocking reasons instead of raising exceptions. The default output_dir is "
        "软件著作权申请资料 under project_root. mask_secrets defaults to true and "
        "masks secrets/credentials, private IPs, mainland mobile phone numbers, and email "
        "addresses with **** before writing the PDF; set false only after confirming "
        "there is no sensitive content, as false writes values verbatim. drop_cjk "
        "defaults to false; true removes Chinese-only explanation lines with no code "
        "and changes the rendered source."
    ),
    "check_fields": (
        "Local validation of application form fields against built-in rules: no "
        "network access, no disk writes, and no exceptions. Use this to validate and "
        "fix fields before calling generate_materials; it does not generate materials "
        "or files. Returns ok, issue_count, and issues (each with field, message, "
        "authority, and blocking)."
    ),
    "explain_rules": (
        "Local read-only tool returning built-in static layout rules and their "
        "authority (lines per page, 30+30 page limits, headers, comments, and "
        "application form handling); it does not read any project or use the network. "
        "Use inspect_project to analyze a project and estimate_material to estimate "
        "pages."
    ),
    "check_environment": (
        "Local diagnostic to run before a long generate_materials call: checks Python "
        "version, PDF generation/read libraries, fonts, and output-directory "
        "writability. Does not install dependencies or modify project files. Checks "
        "the current working directory when output_dir is omitted, or output_dir when "
        "provided; it may create a missing output directory and briefly writes/removes "
        "a .hag-write-test probe. No network access."
    ),
    "review_manual": (
        "Local read-only validation of a manual outline: checks the six required "
        "chapters, their structure and order, FAQ/glossary placement, project-chapter "
        "reason/evidence, "
        "continuous figure numbering, and the page budget. No disk writes and no "
        "network access. This validates manual structure only and is distinct from "
        "generate_materials, which generates source-code materials and files."
    ),
}


def _enum_value(enum_type: Any, value: Any, field_name: str) -> Any:
    try:
        return enum_type(value)
    except ValueError as exc:
        allowed = "、".join(str(item.value) for item in enum_type)
        raise ValueError(f"{field_name} 取值「{value}」无效，可选值：{allowed}") from exc


def _fields_from_payload(payload: dict[str, Any]) -> ApplicationFields:
    """Build ApplicationFields from loosely-typed tool input."""
    fields = ApplicationFields()

    mapping = {
        "software_name": "software_name",
        "short_name": "short_name",
        "version": "version",
        "development_completed": "development_completed",
        "first_publication_date": "first_publication_date",
        "first_publication_place": "first_publication_place",
        "owner": "owner",
        "owner_category": "owner_category",
        "owner_country": "owner_country",
        "owner_province": "owner_province",
        "owner_id_type": "owner_id_type",
        "owner_id_number": "owner_id_number",
        "dev_hardware": "dev_hardware",
        "run_hardware": "run_hardware",
        "dev_os": "dev_os",
        "run_platform": "run_platform",
        "run_support": "run_support",
        "languages": "languages",
        "source_line_count": "source_line_count",
        "purpose": "purpose",
        "domain": "domain",
        "main_functions": "main_functions",
        "tech_features": "tech_features",
        "page_count": "page_count",
    }
    for key, attr in mapping.items():
        if key in payload and payload[key] is not None:
            setattr(fields, attr, str(payload[key]))

    # Development tools is either given ready-made or composed from OS and IDE.
    if payload.get("dev_tools"):
        fields.dev_tools = str(payload["dev_tools"])
    elif payload.get("dev_os") or payload.get("dev_ide"):
        fields.dev_tools = format_dev_tools(
            str(payload.get("dev_os", "")), str(payload.get("dev_ide", ""))
        )

    if payload.get("category"):
        fields.category = _enum_value(SoftwareCategory, payload["category"], "category")
    if payload.get("development_mode"):
        fields.development_mode = _enum_value(
            DevelopmentMode, payload["development_mode"], "development_mode"
        )
    if payload.get("work_type"):
        fields.work_type = _enum_value(WorkType, payload["work_type"], "work_type")
    if payload.get("publication_status"):
        fields.publication_status = _enum_value(
            PublicationStatus, payload["publication_status"], "publication_status"
        )
    if payload.get("rights_scope"):
        fields.rights_scope = _enum_value(
            RightsScope, payload["rights_scope"], "rights_scope"
        )

    return fields


def inspect_project(
    project_root: Annotated[str, Field(description=_PROJECT_ROOT_DESCRIPTION)],
) -> dict[str, Any]:
    """Scan a project without modifying anything."""
    root = Path(project_root)
    if not root.is_dir():
        return {"ok": False, "error": f"not a directory: {project_root}"}

    result = discover(root)
    if not result.sources:
        return {
            "ok": False,
            "error": "no source files found",
            "skipped": [
                {"path": s.report_name, "reason": s.reason.value, "detail": s.detail}
                for s in result.skipped[:50]
            ],
        }

    summary = summarize_by_suffix(result.sources)
    return {
        "ok": True,
        "project_root": str(root),
        "source_files": len(result.sources),
        "total_bytes": result.total_bytes,
        "by_suffix": [
            {"suffix": suffix, "files": count, "bytes": size}
            for suffix, count, size in summary
        ],
        "skipped_count": len(result.skipped),
        "skipped": [
            {"path": s.report_name, "reason": s.reason.value, "detail": s.detail}
            for s in result.skipped[:100]
        ],
        "next": "call estimate_material to see how these files would be split",
    }


def estimate_material(
    project_root: Annotated[str, Field(description=_PROJECT_ROOT_DESCRIPTION)],
    include: Annotated[list[str] | None, Field(description=_INCLUDE_DESCRIPTION)] = None,
    exclude: Annotated[list[str] | None, Field(description=_EXCLUDE_DESCRIPTION)] = None,
) -> dict[str, Any]:
    """Predict the page split without rendering."""
    from .pipeline import PipelineError, run_code_pipeline
    from .render_pdf import HeaderSpec

    root = Path(project_root)
    if not root.is_dir():
        return {"ok": False, "error": f"not a directory: {project_root}"}

    try:
        result = run_code_pipeline(
            root,
            root / "unused.pdf",
            HeaderSpec("placeholder", "V1.0"),
            include=include,
            exclude=exclude,
            render=False,
        )
    except PipelineError as exc:
        return {"ok": False, "error": str(exc)}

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
                "Optional application form fields mapping (same keys as check_fields). "
                "software_name, version, and rendered page count are enforced by generation."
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
    if not software_name.strip():
        return {"ok": False, "error": "software_name is required"}
    if not version.strip():
        return {"ok": False, "error": "version is required"}

    try:
        parsed = _fields_from_payload(fields or {})
    except ValueError as exc:
        return {"ok": False, "error": f"字段取值无效：{exc}"}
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
        return {"ok": False, "error": str(exc)}
    except OSError as exc:
        return {
            "ok": False,
            "error": f"文件系统错误：{exc.strerror or exc}",
            "hint": "检查输出目录是否可写，以及软件全称是否含有路径非法字符",
        }
    except Exception as exc:
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

    pipeline = built.pipeline
    return {
        "ok": built.ok,
        "output_dir": str(built.output_dir),
        "files": [str(p) for p in built.files],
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
        "next": (
            "review 校验报告.md, then fill the online form using 申请表信息.txt"
            if built.ok
            else "fix the blocking items, then call generate_materials again"
        ),
    }


def check_fields(
    fields: Annotated[dict[str, Any], Field(description=_APPLICATION_FIELDS_DESCRIPTION)],
) -> dict[str, Any]:
    """Validate form values without generating anything."""
    try:
        parsed = _fields_from_payload(fields)
    except ValueError as exc:
        return {
            "ok": False,
            "error": f"字段取值无效：{exc}",
            "issue_count": 0,
            "issues": [],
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
    }


def review_manual(
    software_name: Annotated[
        str,
        Field(
            description=(
                "Required software full name; checked for manual header consistency."
            )
        ),
    ],
    version: Annotated[
        str,
        Field(
            description=(
                "Required version string, e.g. 'V1.0'; checked for manual header consistency."
            )
        ),
    ],
    chapters: Annotated[
        list[dict[str, Any]],
        Field(
            description=(
                "Ordered chapter objects; each has title and body. Project-specific "
                "chapters also require non-empty reason and evidence. Optional figures "
                "is a list of objects with index (1-based, continuous per chapter), "
                "caption (non-empty), and optional image_path."
            )
        ),
    ],
    total_pages: Annotated[
        int,
        Field(
            description=(
                "Planned total manual pages as a positive integer; used for the page "
                "budget (all pages under 60, otherwise front 30 + back 30)."
            )
        ),
    ],
) -> dict[str, Any]:
    """Validate a manual outline and report the page budget.

    A chapter is a dict with ``title`` and ``body``; project-specific chapters
    additionally carry ``reason`` and ``evidence``, and any chapter may carry a
    ``figures`` list of ``{"index": 1, "caption": "..."}``.
    """
    from .manual import (
        Chapter,
        ChapterKind,
        Figure,
        Manual,
        ManualError,
        chapter_number,
        plan_pages,
        validate_structure,
    )

    manual = Manual(software_name=software_name, version=version)
    required = {
        "说明",
        "功能特点",
        "系统要求",
        "各功能页面/模块",
        "常见问题解答",
        "术语表",
    }

    for position, raw in enumerate(chapters, start=1):
        title = str(raw.get("title", "")).strip()
        kind = (
            ChapterKind.REQUIRED if title in required else ChapterKind.PROJECT_SPECIFIC
        )
        figures = [
            Figure(
                chapter_number=str(position),
                index=int(fig.get("index", 0)),
                caption=str(fig.get("caption", "")),
                image_path=fig.get("image_path"),
            )
            for fig in raw.get("figures", []) or []
        ]
        manual.chapters.append(
            Chapter(
                title=title,
                body=str(raw.get("body", "")),
                kind=kind,
                figures=figures,
                reason=str(raw.get("reason", "")),
                evidence=str(raw.get("evidence", "")),
            )
        )

    problems = validate_structure(manual)

    budget: dict[str, Any] = {}
    try:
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
    }


def check_environment(
    output_dir: Annotated[
        str | None,
        Field(
            description=(
                "Optional output directory to check; when omitted, checks the current "
                "working directory. May create a missing directory and briefly "
                "writes/removes a .hag-write-test probe; does not install dependencies "
                "or modify project files."
            )
        ),
    ] = None,
) -> dict[str, Any]:
    """Report whether this machine can produce material.

    Answers the question a user has before a long run: are the PDF library,
    fonts and output directory all usable? A missing font is cheap to fix now
    and expensive to discover halfway through.
    """
    from pathlib import Path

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
    }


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
            "note": "Split points must fall on file boundaries, never mid-function.",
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

    for name, func, annotations in (
        ("inspect_project", inspect_project, read_only_annotations),
        ("estimate_material", estimate_material, read_only_annotations),
        ("generate_materials", generate_materials, write_annotations),
        ("check_fields", check_fields, read_only_annotations),
        ("check_environment", check_environment, read_only_annotations),
        ("review_manual", review_manual, read_only_annotations),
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
    "generate_materials",
    "inspect_project",
    "main",
    "review_manual",
]
