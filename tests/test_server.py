"""Tools must return usable answers, including when things go wrong."""

from __future__ import annotations

import asyncio
from dataclasses import fields as dataclass_fields
from pathlib import Path
from typing import Any

import pytest

from hag.application import ApplicationFields
from hag.server import (
    check_fields,
    create_server,
    estimate_material,
    explain_rules,
    generate_materials,
    inspect_project,
)

EXPECTED_TOOL_NAMES = {
    "inspect_project",
    "estimate_material",
    "generate_materials",
    "check_fields",
    "check_environment",
    "probe_output_directory",
    "review_manual",
    "export_manual",
    "verify_materials",
    "explain_rules",
}
READ_ONLY_ANNOTATIONS = (True, False, True, False)
WRITE_ANNOTATIONS = (False, True, False, False)
CREATE_ANNOTATIONS = (False, False, False, False)
EXPECTED_TOOL_ANNOTATIONS = {
    name: (WRITE_ANNOTATIONS if name == "generate_materials" else
           CREATE_ANNOTATIONS if name in {"export_manual", "probe_output_directory"} else
           READ_ONLY_ANNOTATIONS)
    for name in EXPECTED_TOOL_NAMES
}


def listed_tools() -> dict[str, Any]:
    pytest.importorskip("mcp")
    tools = asyncio.run(create_server().list_tools())
    return {tool.name: tool for tool in tools}


def input_properties(tool: Any) -> dict[str, dict[str, Any]]:
    schema = tool.model_dump(by_alias=True)["inputSchema"]
    return schema.get("properties", {})


def write(root: Path, rel: str, content: str) -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


def make_project(root: Path, files: int = 10, lines_each: int = 300) -> Path:
    for index in range(files):
        body = "\n".join(f"const value{index}_{n} = {n};" for n in range(lines_each))
        write(root, f"src/module{index}.ts", body + "\n")
    return root


def valid_field_payload(**overrides: object) -> dict[str, object]:
    payload: dict[str, object] = {
        "software_name": "学生信息管理系统",
        "version": "V1.0",
        "owner": "某某科技有限公司",
        "owner_category": "法人",
        "development_completed": "2025-03-01",
        "dev_os": "Windows 11",
        "dev_ide": "Visual Studio Code",
        "main_functions": "本系统用于记录学生信息。" * 60,
        "source_line_count": "30000",
        "purpose": "用于学校日常学生信息管理",
        "domain": "教育",
    }
    payload.update(overrides)
    return payload


class TestInspectProject:
    def test_reports_sources(self, tmp_path: Path) -> None:
        make_project(tmp_path, files=3, lines_each=10)
        result = inspect_project(str(tmp_path))
        assert result["ok"] is True
        assert result["source_files"] == 3
        assert result["by_suffix"][0]["suffix"] == ".ts"

    def test_missing_directory(self, tmp_path: Path) -> None:
        result = inspect_project(str(tmp_path / "nope"))
        assert result["ok"] is False
        assert "not a directory" in result["error"]

    def test_empty_directory(self, tmp_path: Path) -> None:
        result = inspect_project(str(tmp_path))
        assert result["ok"] is False

    def test_skipped_are_explained(self, tmp_path: Path) -> None:
        write(tmp_path, "a.ts", "const x = 1;\n")
        write(tmp_path, "logo.png", "not really a png")
        result = inspect_project(str(tmp_path))
        assert result["skipped_count"] >= 1
        assert all("reason" in s for s in result["skipped"])


class TestEstimate:
    def test_predicts_sixty_pages(self, tmp_path: Path) -> None:
        make_project(tmp_path)
        result = estimate_material(str(tmp_path))
        assert result["ok"] is True
        assert result["rendered_pages"] == 60
        assert result["front_pages"] == 30
        assert result["back_pages"] == 30

    def test_does_not_write_a_pdf(self, tmp_path: Path) -> None:
        make_project(tmp_path)
        estimate_material(str(tmp_path))
        assert not (tmp_path / "unused.pdf").exists()

    def test_short_project_reported(self, tmp_path: Path) -> None:
        make_project(tmp_path, files=2, lines_each=30)
        result = estimate_material(str(tmp_path))
        assert result["ok"] is True
        assert result["mode"] == "all"
        assert result["rendered_pages"] < 60

    def test_missing_directory(self, tmp_path: Path) -> None:
        assert estimate_material(str(tmp_path / "nope"))["ok"] is False


class TestGenerate:
    def test_full_generation(self, tmp_path: Path) -> None:
        project = make_project(tmp_path / "proj")
        out = tmp_path / "out"
        result = generate_materials(
            str(project),
            "学生信息管理系统",
            "V1.0",
            output_dir=str(out),
            fields=valid_field_payload(),
        )
        assert result["ok"] is True, result["blocking"]
        assert result["rendered_pages"] == 60
        assert Path(result["report"]).is_file()

    def test_form_values_written(self, tmp_path: Path) -> None:
        project = make_project(tmp_path / "proj")
        out = tmp_path / "out"
        generate_materials(
            str(project), "学生信息管理系统", "V1.0", output_dir=str(out),
            fields=valid_field_payload(),
        )
        text = (out / "正式资料" / "申请表信息.txt").read_text(encoding="utf-8")
        assert "学生信息管理系统" in text
        assert "V1.0" in text
        assert "60" in text

    def test_requires_name(self, tmp_path: Path) -> None:
        project = make_project(tmp_path / "proj")
        assert generate_materials(str(project), "  ", "V1.0")["ok"] is False

    def test_requires_version(self, tmp_path: Path) -> None:
        project = make_project(tmp_path / "proj")
        assert generate_materials(str(project), "Sys", "")["ok"] is False

    def test_page_count_comes_from_rendering(self, tmp_path: Path) -> None:
        """A caller-supplied page count must not override the rendered value."""
        project = make_project(tmp_path / "proj")
        out = tmp_path / "out"
        result = generate_materials(
            str(project),
            "学生信息管理系统",
            "V1.0",
            output_dir=str(out),
            fields=valid_field_payload(page_count="999"),
        )
        text = (out / "正式资料" / "申请表信息.txt").read_text(encoding="utf-8")
        assert "999" not in text

    def test_invalid_fields_reported(self, tmp_path: Path) -> None:
        project = make_project(tmp_path / "proj")
        result = generate_materials(
            str(project),
            "学生信息管理系统",
            "V1.0",
            output_dir=str(tmp_path / "out"),
            fields=valid_field_payload(owner=""),
        )
        assert result["ok"] is False
        assert any("申请表" in item["name"] for item in result["blocking"])

    def test_pipeline_failure_returns_error(self, tmp_path: Path) -> None:
        empty = tmp_path / "empty"
        empty.mkdir()
        result = generate_materials(str(empty), "Sys", "V1.0")
        assert result["ok"] is False
        assert result["blocking"]

    def test_report_written_even_on_failure(self, tmp_path: Path) -> None:
        empty = tmp_path / "empty"
        empty.mkdir()
        out = tmp_path / "out"
        generate_materials(str(empty), "Sys", "V1.0", output_dir=str(out))
        assert (out / "校验报告.md").is_file()


class TestFailureReporting:
    """A failed write must never be reported as success."""

    def test_illegal_filename_characters_rejected(self, tmp_path: Path) -> None:
        project = make_project(tmp_path / "proj", files=2, lines_each=10)
        result = generate_materials(
            str(project), "A/B:C*D?", "V1.0", output_dir=str(tmp_path / "out")
        )
        assert result["ok"] is False
        assert "error" in result

    def test_illegal_name_produces_no_pdf(self, tmp_path: Path) -> None:
        project = make_project(tmp_path / "proj", files=2, lines_each=10)
        out = tmp_path / "out"
        generate_materials(str(project), "Bad/Name", "V1.0", output_dir=str(out))
        official = out / "正式资料"
        assert not list(official.glob("*.pdf")) if official.is_dir() else True

    def test_output_path_is_a_file(self, tmp_path: Path) -> None:
        project = make_project(tmp_path / "proj", files=2, lines_each=10)
        blocker = tmp_path / "blocker"
        blocker.write_text("x", encoding="utf-8")
        result = generate_materials(
            str(project), "Sys", "V1.0", output_dir=str(blocker)
        )
        assert result["ok"] is False
        assert "not a directory" in result["error"]

    def test_control_character_in_name_rejected(self, tmp_path: Path) -> None:
        project = make_project(tmp_path / "proj", files=2, lines_each=10)
        result = generate_materials(
            str(project), "Sys\x01Name", "V1.0", output_dir=str(tmp_path / "o")
        )
        assert result["ok"] is False

    def test_successful_run_really_has_a_pdf(self, tmp_path: Path) -> None:
        """The counterpart: ok=True must mean the file is on disk."""
        project = make_project(tmp_path / "proj")
        out = tmp_path / "out"
        result = generate_materials(
            str(project),
            "学生信息管理系统",
            "V1.0",
            output_dir=str(out),
            fields=valid_field_payload(),
        )
        assert result["ok"] is True
        pdfs = list((out / "正式资料").glob("*.pdf"))
        assert len(pdfs) == 1
        assert pdfs[0].stat().st_size > 0


class TestCheckFields:
    def test_valid_payload(self) -> None:
        result = check_fields(valid_field_payload())
        assert result["ok"] is True

    def test_missing_owner(self) -> None:
        result = check_fields(valid_field_payload(owner=""))
        assert result["ok"] is False
        assert any(i["field"] == "著作权人" for i in result["issues"])

    def test_short_name_wu_rejected(self) -> None:
        result = check_fields(valid_field_payload(short_name="无"))
        assert any(i["field"] == "软件简称" for i in result["issues"])

    def test_issues_carry_authority(self) -> None:
        result = check_fields(valid_field_payload(purpose="短"))
        assert all("authority" in i for i in result["issues"])


class TestExplainRules:
    def test_mentions_fifty_lines(self) -> None:
        rules = explain_rules()
        assert rules["lines_per_page"]["value"] == 50

    def test_states_authority(self) -> None:
        rules = explain_rules()
        assert "第十条" in rules["lines_per_page"]["authority"]

    def test_notes_why_fifty_five_fails(self) -> None:
        rules = explain_rules()
        assert "55" in rules["lines_per_page"]["note"]

    def test_comments_are_not_claimed_as_law(self) -> None:
        """Comments are practice, not statute; saying otherwise would be false."""
        rules = explain_rules()
        assert "未明文" in rules["comments"]["authority"]


class TestReviewManual:
    def outline(self) -> list[dict[str, object]]:
        return [
            {"title": "说明", "body": "x"},
            {"title": "功能特点", "body": "x"},
            {"title": "系统要求", "body": "x"},
            {"title": "各功能页面/模块", "body": "x", "figures": [{"index": 1, "caption": "列表状态"}]},
            {"title": "常见问题解答", "body": "x"},
            {"title": "术语表", "body": "x"},
        ]

    def test_complete_outline_passes(self) -> None:
        from hag.server import review_manual

        result = review_manual("学生信息系统", "V1.0", self.outline(), 40)
        assert result["ok"] is True
        assert result["problems"] == []

    def test_missing_chapter_reported(self) -> None:
        from hag.server import review_manual

        result = review_manual("S", "V1.0", [{"title": "说明", "body": "x"}], 40)
        assert result["ok"] is False
        assert result["problem_count"] > 0

    def test_budget_trimmed_over_sixty(self) -> None:
        from hag.server import review_manual

        result = review_manual("S", "V1.0", self.outline(), 75)
        assert result["budget"]["front_pages"] == 30
        assert result["budget"]["back_pages"] == 30
        assert result["budget"]["submits_everything"] is False

    def test_budget_whole_under_sixty(self) -> None:
        from hag.server import review_manual

        result = review_manual("S", "V1.0", self.outline(), 40)
        assert result["budget"]["submits_everything"] is True

    def test_custom_chapter_needs_reason(self) -> None:
        from hag.server import review_manual

        outline = self.outline()
        outline.insert(4, {"title": "指标与口径", "body": "x"})
        result = review_manual("S", "V1.0", outline, 40)
        assert any("理由" in p for p in result["problems"])

    def test_chapter_headings_use_chinese_numerals(self) -> None:
        from hag.server import review_manual

        result = review_manual("S", "V1.0", self.outline(), 40)
        assert result["chapters"][0].startswith("一、")


class TestServerConstruction:
    def test_server_builds(self) -> None:
        pytest.importorskip("mcp")
        assert create_server() is not None


class TestToolMetadata:
    def test_exact_tool_names(self) -> None:
        assert set(listed_tools()) == EXPECTED_TOOL_NAMES

    def test_every_top_level_parameter_has_description(self) -> None:
        tools = listed_tools()
        total_parameters = 0
        for tool_name, tool in tools.items():
            for parameter, schema in input_properties(tool).items():
                total_parameters += 1
                description = schema.get("description")
                assert isinstance(description, str) and description.strip(), (
                    f"{tool_name}.{parameter} has no schema description"
                )
        assert total_parameters == 28

    def test_tool_annotations_match_read_write_contract(self) -> None:
        tools = listed_tools()
        for tool_name, expected in EXPECTED_TOOL_ANNOTATIONS.items():
            annotations = tools[tool_name].annotations
            assert annotations is not None, tool_name
            actual = (
                annotations.read_only_hint,
                annotations.destructive_hint,
                annotations.idempotent_hint,
                annotations.open_world_hint,
            )
            assert actual == expected, tool_name

    def test_generate_materials_safety_semantics(self) -> None:
        tool = listed_tools()["generate_materials"]
        properties = input_properties(tool)

        output_description = properties["output_dir"]["description"].lower()
        assert "overwrite" in output_description
        assert "backup" in output_description
        assert "current working directory" in output_description

        mask_description = properties["mask_secrets"]["description"].lower()
        assert "default true" in mask_description
        assert "****" in mask_description
        for term in (
            "secret",
            "credential",
            "private ip",
            "phone",
            "email",
            "verbatim",
        ):
            assert term in mask_description

        drop_description = properties["drop_cjk"]["description"].lower()
        assert "default false" in drop_description
        assert "chinese" in drop_description
        assert "rendered source" in drop_description

    def test_check_fields_lists_real_keys_and_return_shape(self) -> None:
        tool = listed_tools()["check_fields"]
        description = input_properties(tool)["fields"]["description"].lower()

        real_keys = {
            item.name
            for item in dataclass_fields(ApplicationFields)
            if item.name != "extra"
        }
        real_keys.add("dev_ide")
        for key in sorted(real_keys):
            assert key in description, f"missing key in fields description: {key}"

        for required in ("software_name", "version", "owner", "development_completed"):
            assert f"{required} (required" in description
        for term in ("ok", "issue_count", "issues", "no network", "no disk", "exceptions"):
            assert term in description

        tool_description = (tool.description or "").lower()
        assert "generate_materials" in tool_description
        assert "does not generate" in tool_description
        assert "pass" not in tool_description
        assert "warn" not in tool_description
        assert "fail" not in tool_description

    def test_review_manual_chapters_schema_documents_shape(self) -> None:
        tool = listed_tools()["review_manual"]
        chapters = input_properties(tool)["chapters"]["description"].lower()
        for term in (
            "title",
            "body",
            "reason",
            "evidence",
            "figures",
            "index",
            "caption",
            "image_path",
        ):
            assert term in chapters

    def test_tool_descriptions_explain_local_siblings_and_io(self) -> None:
        tools = listed_tools()
        descriptions = {name: (tool.description or "") for name, tool in tools.items()}
        for name, text in descriptions.items():
            assert "local" in text.lower(), name

        inspect = descriptions["inspect_project"].lower()
        assert "read-only" in inspect
        assert "absolute" in inspect and "current working directory" in inspect
        assert "estimate_material" in inspect and "generate_materials" in inspect

        estimate = descriptions["estimate_material"].lower()
        assert "dry run" in estimate
        assert "30" in estimate and "50" in estimate and "60" in estimate
        assert "without rendering" in estimate and "writing to disk" in estimate
        assert "inspect_project" in estimate and "generate_materials" in estimate
        assert "exclude takes precedence" in estimate

        generate = descriptions["generate_materials"].lower()
        for sibling in (
            "inspect_project",
            "estimate_material",
            "check_fields",
            "check_environment",
        ):
            assert sibling in generate
        assert "ok=false" in generate and "blocking" in generate
        assert "without backups" in generate
        assert "mask_secrets" in generate and "drop_cjk" in generate

        fields_description = descriptions["check_fields"].lower()
        assert "no network" in fields_description
        assert "no disk writes" in fields_description
        assert "no exceptions" in fields_description
        assert "issue_count" in fields_description and "issues" in fields_description

        environment = descriptions["check_environment"].lower()
        assert "generate_materials" in environment
        assert "current working directory" in environment
        assert "does not install dependencies" in environment
        assert "read-only" in environment
        assert "probe_output_directory" in environment
        assert ".hag-write-test" not in environment
        probe = descriptions["probe_output_directory"].lower()
        assert "temporary file" in probe and "explicitly requested" in probe
        assert "existing directory" in probe and "overwrites" in probe
        assert "verify_materials" in generate and "retry" in generate
        assert "existing" in descriptions["verify_materials"]
        assert "docx" in descriptions["export_manual"]
        assert "2 mib" in inspect and "100" in inspect
        assert "review_manual" in descriptions["export_manual"]

        manual = descriptions["review_manual"].lower()
        assert "read-only" in manual
        assert "no disk writes" in manual and "network access" in manual
        assert "export_manual" in manual
        assert "generate_materials" in manual

        rules = descriptions["explain_rules"].lower()
        assert "static" in rules and "does not read" in rules
        assert "inspect_project" in rules and "estimate_material" in rules


class TestFieldsPayload:
    def test_dev_tools_composed_from_os_and_ide(self) -> None:
        fields = ApplicationFields()
        from hag.server import _fields_from_payload

        parsed = _fields_from_payload({"dev_os": "macOS", "dev_ide": "Xcode"})
        assert parsed.dev_tools == "开发环境: macOS/开发工具: Xcode"
        _ = fields

    def test_explicit_dev_tools_wins(self) -> None:
        from hag.server import _fields_from_payload

        parsed = _fields_from_payload({"dev_tools": "开发环境: Linux/开发工具: Vim"})
        assert parsed.dev_tools == "开发环境: Linux/开发工具: Vim"
