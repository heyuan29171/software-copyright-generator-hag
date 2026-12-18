"""Regressions for the high and medium risks found in the 2026-12-18 audit."""

from __future__ import annotations

from pathlib import Path

import pytest

from hag.audit import Level
from hag.build import build_materials
from hag.discovery import SkipReason, discover
from hag.masking import MaskReport, looks_like_secret_assignment, mask_line
from hag.official import verify_official
from hag.pipeline import run_code_pipeline
from hag.render_pdf import HeaderSpec
from hag.selection import FileSpan, SelectionError, select_material
from hag.server import check_fields, generate_materials


def write(root: Path, rel: str, content: str) -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


class TestEnvAndUnquotedSecrets:
    @pytest.mark.parametrize(
        "name",
        [
            ".env",
            ".env.local",
            ".env.production",
            "prod.env",
            ".envrc",
            "env",
            "prod.env.local",
            "config.env.dev",
        ],
    )
    def test_env_files_are_not_source(self, tmp_path: Path, name: str) -> None:
        write(tmp_path, name, "DB_PASSWORD=supersecret\n")
        write(tmp_path, "main.py", "x = 1\n")
        result = discover(tmp_path)
        assert [s.rel_path for s in result.sources] == ["main.py"]
        skipped = next(s for s in result.skipped if s.path.name == name)
        assert skipped.reason is SkipReason.SECRET

    @pytest.mark.parametrize(
        "name", ["env.py", "env.js", "env.ts", "environment.py", "config.env.py"]
    )
    def test_env_named_source_files_are_kept(self, tmp_path: Path, name: str) -> None:
        write(tmp_path, name, "value = 1\n")
        result = discover(tmp_path)
        assert [s.rel_path for s in result.sources] == [name]

    @pytest.mark.parametrize(
        "line, expected",
        [
            ("DB_PASSWORD=supersecret", "DB_PASSWORD=****"),
            ("api_key = abcdef123456", "api_key = ****"),
            ("SECRET_KEY=abcdef", "SECRET_KEY=****"),
            ("password: hunter2hunter2", "password: ****"),
            ("export DB_PASSWORD=supersecret", "export DB_PASSWORD=****"),
        ],
    )
    def test_unquoted_credentials_are_masked(self, line: str, expected: str) -> None:
        text, fired = mask_line(line)
        assert text == expected
        assert fired
        assert looks_like_secret_assignment(line)

    @pytest.mark.parametrize(
        "line",
        [
            'password = os.getenv("PASSWORD")',
            "os.getenv(PASSWORD)",
            "token = tokenizer.tokenize(text)",
            "password = config.password",
            "config.password",
            "verify(password=pw)",
            "login(user=u, password=pwd)",
            "db.query(User).filter_by(password=x)",
            "const password = form.password;",
            "const token = event.target.value;",
            "password = auth.password",
            "password = user_password",
            "token = access_token",
            "password = $DB_PASSWORD",
            "password = password_hash",
            "password_hash",
            "token = token or default",
            "token or default",
            "password = currentPassword",
            "password = user.profile.password",
            "password = get_password()",
            "password = someObject.someField;",
            "token = other_name;",
        ],
    )
    def test_code_expressions_are_not_masked_as_literals(self, line: str) -> None:
        text, fired = mask_line(line)
        assert text == line
        assert fired == []
        assert not looks_like_secret_assignment(line)

    @pytest.mark.parametrize(
        "line, expected",
        [
            ("DB_PASSWORD=123456", "DB_PASSWORD=****"),
            ("password=654321", "password=****"),
            ("API_KEY=0xdeadbeef", "API_KEY=****"),
            ("password: 4096", "password: ****"),
            ("const password = 123456;", "const password = ****;"),
        ],
    )
    def test_numeric_credentials_are_masked(self, line: str, expected: str) -> None:
        text, fired = mask_line(line)
        assert text == expected
        assert "凭据赋值" in fired
        assert looks_like_secret_assignment(line)

    @pytest.mark.parametrize(
        "line",
        [
            "MAX_TOKEN=4096",
            "TOKEN_LIMIT=3600",
            "PASSWORD_LENGTH=64",
            "MAX_PASSWORD_LENGTH=64",
            "TOKEN_COUNT=3",
            "PASSWORD_MIN_LENGTH=8",
        ],
    )
    def test_numeric_count_keys_are_not_masked(self, line: str) -> None:
        text, fired = mask_line(line)
        assert text == line
        assert fired == []
        assert not looks_like_secret_assignment(line)

    @pytest.mark.parametrize(
        "line, expected",
        [
            ("password: my.secret.value", "password: ****"),
            ("token: eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.sig", "token: ****"),
            ("password=abcd$efgh", "password=****"),
            ("token=abcdef:ghij", "token=****"),
            ("password=$ecret123", "password=****"),
            ("password=abc", "password=****"),
            ("PASSWORD=abc", "PASSWORD=****"),
            ("_API_KEY=abc.def", "_API_KEY=****"),
            ("DB_PASSWORD=abc,def", "DB_PASSWORD=****"),
            ("password=abc;def", "password=****"),
            ("password=abc(def", "password=****"),
            ("password=abc[def", "password=****"),
            ("password: ab(cd", "password: ****"),
            ("password=abc(def)", "password=****"),
            ("password=abc[def]", "password=****"),
            ('{"password": "hunter2"}', '{"password": "****"}'),
        ],
    )
    def test_unquoted_secret_values_are_masked_in_full(
        self, line: str, expected: str
    ) -> None:
        text, fired = mask_line(line)
        assert text == expected
        assert "凭据赋值" in fired

    def test_jwt_url_credentials_and_auth_header_are_masked(self) -> None:
        jwt_line = 'const payload = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.sig";'
        text, fired = mask_line(jwt_line)
        assert "eyJhbGciOiJIUzI1NiJ9" not in text
        assert "JWT" in fired

        url_line = "DATABASE_URL=postgres://user:supersecret@localhost/db"
        text, fired = mask_line(url_line)
        assert text == "DATABASE_URL=postgres://user:****@localhost/db"
        assert "supersecret" not in text
        assert "URL凭据" in fired

        query_line = 'url = "https://x.test?token=abc.def&page=2"'
        text, fired = mask_line(query_line)
        assert text == 'url = "https://x.test?token=****&page=2"'
        assert "凭据赋值" in fired

        multi_query = "https://x.test?token=abc.def&password=supersecret&page=2"
        text, fired = mask_line(multi_query)
        assert text == "https://x.test?token=****&password=****&page=2"
        assert "supersecret" not in text
        assert "凭据赋值" in fired

        header = "Authorization: Bearer abcdef123456"
        text, fired = mask_line(header)
        assert text == "Authorization: Bearer ****"
        assert "认证头" in fired

    @pytest.mark.parametrize(
        "line",
        [
            "MAX_TOKEN=4096",
            "MAX_PASSWORD_LENGTH=64",
            "TOKEN_LIMIT=3600",
            "password: required",
            "token: invalid",
            "password: true",
            "password = false",
            "password = null",
            "password = undefined",
            "password = true",
            "password = required",
            "password = invalid",
            "password = password_hash",
            "token = token or default",
        ],
    )
    def test_non_secret_values_are_not_masked(self, line: str) -> None:
        text, fired = mask_line(line)
        assert text == line
        assert fired == []
        assert not looks_like_secret_assignment(line)

    def test_env_file_never_enters_material_and_secret_is_masked(
        self, tmp_path: Path
    ) -> None:
        project = tmp_path / "proj"
        write(project, "main.ts", "const x = 1;\n")
        write(project, "src/config.ts", "DB_PASSWORD=supersecret\nconst port = 8080;\n")
        write(project, ".env", "DB_PASSWORD=supersecret\n")
        result = run_code_pipeline(
            project, tmp_path / "out.pdf", HeaderSpec("S", "V1.0"), render=False
        )
        paths = [f.rel_path for f in result.cleaned.files]
        assert ".env" not in paths
        config = next(f for f in result.cleaned.files if f.rel_path == "src/config.ts")
        assert "supersecret" not in "\n".join(config.lines)
        assert "DB_PASSWORD=****" in "\n".join(config.lines)
        assert result.cleaned.mask_report.fired

    def test_mask_report_and_w29_cover_fixed_cases(self, tmp_path: Path) -> None:
        project = tmp_path / "proj"
        positives = [
            "DB_PASSWORD=123456",
            "password=654321",
            "API_KEY=0xdeadbeef",
            "DB_PASSWORD=abc,def",
            "password=abc;def",
            "password=abc(def",
            "password=abc[def",
            "password: ab(cd",
        ]
        negatives = [
            "verify(password=pw)",
            "login(user=u, password=pwd)",
            "db.query(User).filter_by(password=x)",
            "const password = form.password;",
            "const token = event.target.value;",
            "password = auth.password",
            "password = user_password",
            "token = access_token",
            "password = $DB_PASSWORD",
            "os.getenv(PASSWORD)",
            "config.password",
            "password_hash",
            "token = token or default",
            "MAX_TOKEN=4096",
            "TOKEN_LIMIT=3600",
            "PASSWORD_LENGTH=64",
        ]
        write(project, "main.py", "\n".join(positives + negatives) + "\n")
        built = build_materials(
            project, "测试系统", "V1.0", output_dir=tmp_path / "out", render=False
        )
        assert built.pipeline is not None
        source = next(f for f in built.pipeline.cleaned.files if f.rel_path == "main.py")
        expected = [
            "DB_PASSWORD=****",
            "password=****",
            "API_KEY=****",
            "DB_PASSWORD=****",
            "password=****",
            "password=****",
            "password=****",
            "password: ****",
            *negatives,
        ]
        assert list(source.lines) == expected
        report = built.pipeline.cleaned.mask_report
        assert report.total_replacements == len(positives)
        assert report.rules == {"凭据赋值": len(positives)}
        assert report.summary().startswith(f"已脱敏 {len(positives)} 行")
        checks = [c for c in built.report.checks if c.check_id == "W-29"]
        assert len(checks) == 1
        assert checks[0].level is Level.WARN
        assert checks[0].name == f"已脱敏 {len(positives)} 行敏感内容"
        assert checks[0].detail == report.summary()

    def test_escaped_quotes_and_method_headers_mask_in_w29(
        self, tmp_path: Path
    ) -> None:
        project = tmp_path / "proj"
        positives = [
            r'password = \"\"\"abc123\"\"\"',
            r'password = f\"def456\"',
            r'password = rf\"ghi789\"',
            r'env_line = "DB_PASSWORD=\"\"\"env123\"\"\""',
            r'env_line = "DB_PASSWORD=f\"env456\""',
            'headers.set("Authorization", "Bearer abc123")',
            "headers.add('Authorization', 'Bearer def456')",
            'req.setHeader("Authorization", "Basic dXNlcjpwYXNz")',
        ]
        expected = [
            r'password = \"\"\"****\"\"\"',
            r'password = f\"****\"',
            r'password = rf\"****\"',
            r'env_line = "DB_PASSWORD=\"\"\"****\"\"\""',
            r'env_line = "DB_PASSWORD=f\"****\""',
            'headers.set("Authorization", "Bearer ****")',
            "headers.add('Authorization', 'Bearer ****')",
            'req.setHeader("Authorization", "Basic ****")',
        ]
        write(project, "main.py", "\n".join(positives) + "\n")
        built = build_materials(
            project, "测试系统", "V1.0", output_dir=tmp_path / "out", render=False
        )
        assert built.pipeline is not None
        source = next(
            f for f in built.pipeline.cleaned.files if f.rel_path == "main.py"
        )
        assert list(source.lines) == expected
        joined = "\n".join(source.lines)
        for secret in ("abc123", "def456", "ghi789", "env123", "env456", "dXNlcjpwYXNz"):
            assert secret not in joined
        report = built.pipeline.cleaned.mask_report
        assert report.total_replacements == len(positives)
        assert report.rules == {"凭据赋值": 5, "认证头": 3}
        checks = [c for c in built.report.checks if c.check_id == "W-29"]
        assert len(checks) == 1
        assert checks[0].level is Level.WARN
        assert checks[0].name == f"已脱敏 {len(positives)} 行敏感内容"
        assert checks[0].detail == report.summary()

    def test_two_segment_attribute_chains_do_not_trigger_w29(
        self, tmp_path: Path
    ) -> None:
        project = tmp_path / "proj"
        lines = [
            "password = foo.bar",
            "token = remote.value",
            "secret = foo.bar",
            "TOKEN = remote.value",
        ]
        write(project, "main.py", "\n".join(lines) + "\n")
        built = build_materials(
            project, "测试系统", "V1.0", output_dir=tmp_path / "out", render=False
        )
        assert built.pipeline is not None
        source = next(
            f for f in built.pipeline.cleaned.files if f.rel_path == "main.py"
        )
        assert list(source.lines) == lines
        report = built.pipeline.cleaned.mask_report
        assert not report.fired
        assert report.total_replacements == 0
        assert report.rules == {}
        checks = [c for c in built.report.checks if c.check_id == "W-29"]
        assert len(checks) == 1
        assert checks[0].level is Level.PASS
        assert checks[0].name == "未发现需要脱敏的内容"


def spans(*counts: int) -> list[FileSpan]:
    return [
        FileSpan(f"f{i}.py", count, safe_cuts=tuple(range(1, count)))
        for i, count in enumerate(counts)
    ]


class TestThirtyPlusThirtyPages:
    def test_twenty_nine_page_side_cannot_pass_as_sixty(self) -> None:
        with pytest.raises(SelectionError):
            select_material(spans(1498, 1450, 1450))

    def test_accepted_split_is_always_sixty_pages(self) -> None:
        files = [
            FileSpan(f"f{i}.py", 2000, safe_cuts=tuple(range(7, 2000, 7)))
            for i in range(5)
        ]
        selection = select_material(files)
        assert selection.rendered_pages == 60
        assert selection.front_pages == 30
        assert selection.back_pages == 30
        assert selection.warnings

    def test_official_check_rejects_fifty_nine_pages(self) -> None:
        findings = verify_official(
            page_width_cm=21.0,
            page_height_cm=29.7,
            orientation="portrait",
            lines_per_page=50,
            manual_min_lines=30,
            header_text="学生信息系统 V1.0",
            software_name="学生信息系统",
            version="V1.0",
            applied_version="V1.0",
            rendered_pages=59,
            front_pages=30,
            back_pages=29,
            submits_everything=False,
            page_number_position="top-right",
            output_format="pdf",
            short_name="",
            published=False,
            first_publication_date="",
            first_publication_place="",
            owner_category="法人",
        )
        failed = {finding.key for finding in findings if not finding.ok}
        assert "front_back_30" in failed

    def test_selection_warnings_reach_the_report(self, tmp_path: Path) -> None:
        project = tmp_path / "proj"
        for i in range(5):
            lines = []
            for n in range(2000):
                if n == 0 or n % 7 == 0:
                    lines.append(f"const v{i}_{n} = {n};")
                else:
                    lines.append(f"    const v{i}_{n} = {n};")
            write(project, f"f{i}.js", "\n".join(lines) + "\n")
        built = build_materials(
            project, "测试系统", "V1.0", output_dir=tmp_path / "out", render=False
        )
        assert built.pipeline is not None
        assert built.pipeline.selection.rendered_pages == 60
        assert built.pipeline.selection.warnings
        checks = [c for c in built.report.checks if c.check_id == "W-30"]
        assert checks
        assert checks[0].level is Level.WARN
        assert built.pipeline.selection.warnings[0] in checks[0].detail

    def test_all_pages_submission_wording_matches_selection_mode(
        self, tmp_path: Path
    ) -> None:
        project = tmp_path / "proj"
        write(project, "main.py", "\n".join(f"x{i} = {i}" for i in range(100)) + "\n")
        built = build_materials(
            project, "测试系统", "V1.0", output_dir=tmp_path / "out", render=False
        )
        assert built.pipeline is not None
        assert built.pipeline.selection.mode.value == "all"
        checks = [c for c in built.report.checks if c.check_id == "W-30"]
        assert checks
        assert checks[0].level is Level.PASS
        assert "全量提交" in checks[0].name
        assert "前 30 页 + 后 30 页" not in checks[0].name


class TestMediumRisks:
    def test_all_comment_file_does_not_block_small_project(self, tmp_path: Path) -> None:
        project = tmp_path / "proj"
        write(
            project,
            "main.py",
            "\n".join(f"x{i} = {i}" for i in range(100)) + "\n",
        )
        write(project, "notes.py", "# only comments\n")
        result = run_code_pipeline(
            project, tmp_path / "out.pdf", HeaderSpec("S", "V1.0"), render=False
        )
        assert result.selection.mode.value == "all"
        assert result.selection.rendered_pages == 2
        assert [f.rel_path for f in result.cleaned.files] == ["main.py"]

    def test_custom_output_dir_is_not_reingested(self, tmp_path: Path) -> None:
        project = tmp_path / "proj"
        for i in range(10):
            write(
                project,
                f"src/module{i}.ts",
                "\n".join(f"const value{i}_{n} = {n};" for n in range(300)) + "\n",
            )
        out = project / "custom_out"
        build_materials(project, "测试系统", "V1.0", output_dir=out, render=False)
        second = build_materials(project, "测试系统", "V1.0", output_dir=out, render=False)
        assert second.pipeline is not None
        paths = [s.rel_path for s in second.pipeline.discovery.sources]
        assert not any(path.startswith("custom_out/") for path in paths)
        assert len(paths) == 10

    def test_project_root_output_dir_is_not_reingested(self, tmp_path: Path) -> None:
        project = tmp_path / "proj"
        for i in range(3):
            write(project, f"src/module{i}.ts", f"const value{i} = {i};\n")
        first = build_materials(
            project, "测试系统", "V1.0", output_dir=project, render=False
        )
        second = build_materials(
            project, "测试系统", "V1.0", output_dir=project, render=False
        )
        assert first.pipeline is not None
        assert second.pipeline is not None
        paths = [s.rel_path for s in second.pipeline.discovery.sources]
        assert sorted(paths) == ["src/module0.ts", "src/module1.ts", "src/module2.ts"]
        assert "代码提取清单.json" not in paths
        assert not any(path.startswith("正式资料/") for path in paths)

    def test_invalid_enum_returns_error_instead_of_raising(self) -> None:
        checked = check_fields({"category": "不存在的分类"})
        assert checked["ok"] is False
        assert "category" in checked["error"]
        generated = generate_materials(
            ".",
            "测试系统",
            "V1.0",
            fields={"category": "不存在的分类"},
        )
        assert generated["ok"] is False
        assert "category" in generated["error"]


def _mask_with_report(
    lines: list[str], *, path: str = "main.py"
) -> tuple[list[tuple[str, list[str]]], MaskReport]:
    report = MaskReport()
    outcomes: list[tuple[str, list[str]]] = []
    for line_no, line in enumerate(lines, start=1):
        masked, fired = mask_line(line)
        outcomes.append((masked, fired))
        if fired:
            report.record(path, line_no, fired)
    return outcomes, report


class TestParenthesizedCredentialLiterals:
    @pytest.mark.parametrize(
        "line, expected",
        [
            ("login(password=123456)", "login(password=****)"),
            (
                "db.query(User).filter_by(password=123456)",
                "db.query(User).filter_by(password=****)",
            ),
            ("Client(token=0xdeadbeef)", "Client(token=****)"),
        ],
    )
    def test_call_parenthesized_literals_are_masked(
        self, line: str, expected: str
    ) -> None:
        text, fired = mask_line(line)
        assert text == expected
        assert "凭据赋值" in fired
        assert looks_like_secret_assignment(line)

    def test_parenthesized_literal_credentials_enter_mask_report(self) -> None:
        lines = [
            "login(password=123456)",
            "db.query(User).filter_by(password=123456)",
            "Client(token=0xdeadbeef)",
        ]
        outcomes, report = _mask_with_report(lines)
        assert [fired for _, fired in outcomes] == [
            ["凭据赋值"],
            ["凭据赋值"],
            ["凭据赋值"],
        ]
        assert report.fired
        assert report.total_replacements == 3
        assert report.rules == {"凭据赋值": 3}
        assert report.samples == [("main.py", 1), ("main.py", 2), ("main.py", 3)]

    @pytest.mark.parametrize(
        "line",
        [
            "verify(password=pw)",
            "login(user=u, password=pwd)",
            "db.query(User).filter_by(password=x)",
            "Client(token=access_token)",
        ],
    )
    def test_call_parenthesized_variable_references_stay_unchanged(
        self, line: str
    ) -> None:
        text, fired = mask_line(line)
        assert text == line
        assert fired == []
        assert not looks_like_secret_assignment(line)
        outcomes, report = _mask_with_report([line])
        assert outcomes == [(line, [])]
        assert not report.fired


class TestQuotedCredentialVariants:
    @pytest.mark.parametrize(
        "line, expected",
        [
            ("password=`abc123`", "password=`****`"),
            ("const password = `abc123`;", "const password = `****`;"),
        ],
    )
    def test_backtick_literals_are_masked(self, line: str, expected: str) -> None:
        text, fired = mask_line(line)
        assert text == expected
        assert "abc123" not in text
        assert "凭据赋值" in fired
        assert looks_like_secret_assignment(line)

    @pytest.mark.parametrize(
        "line, expected",
        [
            ('password = """abc123"""', 'password = """****"""'),
            ("password = '''abc123'''", "password = '''****'''"),
        ],
    )
    def test_triple_quoted_literals_are_masked(
        self, line: str, expected: str
    ) -> None:
        text, fired = mask_line(line)
        assert text == expected
        assert "abc123" not in text
        assert "凭据赋值" in fired
        assert looks_like_secret_assignment(line)

    @pytest.mark.parametrize(
        "line, expected",
        [
            (r'password = \"\"\"abc123\"\"\"', r'password = \"\"\"****\"\"\"'),
            (r"password = \'\'\'abc123\'\'\'", r"password = \'\'\'****\'\'\'"),
            (
                r'env_line = "DB_PASSWORD=\"\"\"abc123\"\"\""',
                r'env_line = "DB_PASSWORD=\"\"\"****\"\"\""',
            ),
        ],
    )
    def test_escaped_triple_quoted_literals_are_masked(
        self, line: str, expected: str
    ) -> None:
        text, fired = mask_line(line)
        assert text == expected
        assert "abc123" not in text
        assert "凭据赋值" in fired
        assert looks_like_secret_assignment(line)

    @pytest.mark.parametrize(
        "line, expected",
        [
            ('password = f"abc123"', 'password = f"****"'),
            ('password = r"abc123"', 'password = r"****"'),
            ('password = b"abc123"', 'password = b"****"'),
            ('password = u"abc123"', 'password = u"****"'),
        ],
    )
    def test_prefixed_literals_are_masked(self, line: str, expected: str) -> None:
        text, fired = mask_line(line)
        assert text == expected
        assert "abc123" not in text
        assert "凭据赋值" in fired
        assert looks_like_secret_assignment(line)

    @pytest.mark.parametrize("prefix", ["f", "r", "b", "u", "rf", "rb", "br", "fr"])
    def test_prefixed_escaped_literals_are_masked(self, prefix: str) -> None:
        line = f'password = {prefix}\\"def456\\"'
        expected = f'password = {prefix}\\"****\\"'
        text, fired = mask_line(line)
        assert text == expected
        assert "def456" not in text
        assert "凭据赋值" in fired
        assert looks_like_secret_assignment(line)

    @pytest.mark.parametrize(
        "line, expected",
        [
            (r'password=\"abc123\"', r'password=\"****\"'),
            (
                r'env_line = "DB_PASSWORD=\"abc123\""',
                r'env_line = "DB_PASSWORD=\"****\""',
            ),
            (
                r'env_line = "DB_PASSWORD=f\"def456\""',
                r'env_line = "DB_PASSWORD=f\"****\""',
            ),
            (
                r'env_line = "DB_PASSWORD=rf\"def456\""',
                r'env_line = "DB_PASSWORD=rf\"****\""',
            ),
        ],
    )
    def test_escaped_quote_literals_are_masked(
        self, line: str, expected: str
    ) -> None:
        text, fired = mask_line(line)
        assert text == expected
        assert "abc123" not in text
        assert "def456" not in text
        assert "凭据赋值" in fired
        assert looks_like_secret_assignment(line)

    def test_quoted_credential_variants_enter_mask_report(self) -> None:
        lines = [
            "password=`abc123`",
            'password = f"abc123"',
            'password = """abc123"""',
            r'password=\"abc123\"',
        ]
        outcomes, report = _mask_with_report(lines)
        assert all("abc123" not in masked for masked, _ in outcomes)
        assert all("凭据赋值" in fired for _, fired in outcomes)
        assert report.fired
        assert report.total_replacements == 4
        assert report.rules == {"凭据赋值": 4}
        assert report.summary() == "已脱敏 4 行：凭据赋值 4 处"

    def test_escaped_quoted_variants_enter_mask_report(self) -> None:
        lines = [
            r'password = \"\"\"abc123\"\"\"',
            r'password = f\"def456\"',
            r'password = rf\"ghi789\"',
            r'env_line = "DB_PASSWORD=\"\"\"abc123\"\"\""',
            r'env_line = "DB_PASSWORD=f\"def456\""',
        ]
        outcomes, report = _mask_with_report(lines)
        assert all(
            secret not in masked
            for masked, _ in outcomes
            for secret in ("abc123", "def456", "ghi789")
        )
        assert all("凭据赋值" in fired for _, fired in outcomes)
        assert report.fired
        assert report.total_replacements == 5
        assert report.rules == {"凭据赋值": 5}
        assert report.summary() == "已脱敏 5 行：凭据赋值 5 处"


class TestExistingBoundariesRemainIntact:
    @pytest.mark.parametrize(
        "line",
        [
            "MAX_TOKEN=4096",
            "TOKEN_LIMIT=3600",
            "PASSWORD_LENGTH=64",
            "MAX_PASSWORD_LENGTH=64",
            "TOKEN_COUNT=3",
            "PASSWORD_MIN_LENGTH=8",
        ],
    )
    def test_count_keys_stay_unchanged(self, line: str) -> None:
        text, fired = mask_line(line)
        assert text == line
        assert fired == []
        assert not looks_like_secret_assignment(line)

    @pytest.mark.parametrize(
        "line",
        [
            "verify(password=pw)",
            "login(user=u, password=pwd)",
            "db.query(User).filter_by(password=x)",
            "const password = form.password;",
            "const token = event.target.value;",
            "password = auth.password",
            "password = user_password",
            "token = access_token",
            "password = $DB_PASSWORD",
            "os.getenv(PASSWORD)",
            "config.password",
            "password_hash",
            "token = token or default",
            "password = true",
            "password = false",
            "password = null",
            "password = undefined",
            "password = required",
            "password = invalid",
        ],
    )
    def test_code_references_and_states_stay_unchanged(self, line: str) -> None:
        text, fired = mask_line(line)
        assert text == line
        assert fired == []
        assert not looks_like_secret_assignment(line)

    def test_standard_jwt_is_still_masked(self) -> None:
        line = 'const payload = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.sig";'
        text, fired = mask_line(line)
        assert text == 'const payload = "****";'
        assert "eyJhbGciOiJIUzI1NiJ9" not in text
        assert "JWT" in fired
        assert not looks_like_secret_assignment(line)
        _, report = _mask_with_report([line])
        assert report.fired
        assert report.total_replacements == 1
        assert report.rules == {"JWT": 1}

    @pytest.mark.parametrize(
        "line, expected",
        [
            ("password: my.secret.value", "password: ****"),
            ("password=abcd$efgh", "password=****"),
            ("token=abcdef:ghij", "token=****"),
            ("password=$ecret123", "password=****"),
            ("_API_KEY=abc.def", "_API_KEY=****"),
            ("DB_PASSWORD=abc,def", "DB_PASSWORD=****"),
            ("password=abc;def", "password=****"),
            ("password=abc(def", "password=****"),
            ("password=abc[def", "password=****"),
            ("password: ab(cd", "password: ****"),
            ("password=abc(def)", "password=****"),
            ("password=abc[def]", "password=****"),
            ("token: eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.sig", "token: ****"),
            ('{"password": "hunter2"}', '{"password": "****"}'),
        ],
    )
    def test_legacy_value_boundaries_still_mask(
        self, line: str, expected: str
    ) -> None:
        text, fired = mask_line(line)
        assert text == expected
        assert "凭据赋值" in fired
        assert looks_like_secret_assignment(line)


class TestQuotedAuthorizationHeaders:
    @pytest.mark.parametrize(
        "line, expected",
        [
            ("Authorization: 'Bearer abc123'", "Authorization: 'Bearer ****'"),
            ('Authorization: "Bearer abc123"', 'Authorization: "Bearer ****"'),
            ("Authorization = 'Bearer abc123'", "Authorization = 'Bearer ****'"),
            (
                "headers = {'Authorization': 'Bearer abc123'}",
                "headers = {'Authorization': 'Bearer ****'}",
            ),
            (
                'headers = {"Authorization": "Bearer abc123"}',
                'headers = {"Authorization": "Bearer ****"}',
            ),
            (
                'headers = dict(Authorization="Bearer abc123")',
                'headers = dict(Authorization="Bearer ****")',
            ),
        ],
    )
    def test_quoted_authorization_and_headers_are_masked(
        self, line: str, expected: str
    ) -> None:
        text, fired = mask_line(line)
        assert text == expected
        assert "abc123" not in text
        assert "Bearer ****" in text
        assert "认证头" in fired

    def test_quoted_authorization_headers_enter_mask_report(self) -> None:
        lines = [
            "Authorization: 'Bearer abc123'",
            'Authorization: "Bearer abc123"',
            'headers = {"Authorization": "Bearer abc123"}',
        ]
        outcomes, report = _mask_with_report(lines)
        assert all("认证头" in fired for _, fired in outcomes)
        assert report.fired
        assert report.total_replacements == 3
        assert report.rules == {"认证头": 3}

    @pytest.mark.parametrize(
        "line, expected",
        [
            (
                'headers.set("Authorization", "Bearer abc123")',
                'headers.set("Authorization", "Bearer ****")',
            ),
            (
                "headers.add('Authorization', 'Bearer def456')",
                "headers.add('Authorization', 'Bearer ****')",
            ),
            (
                'req.setHeader("Authorization", "Basic dXNlcjpwYXNz")',
                'req.setHeader("Authorization", "Basic ****")',
            ),
        ],
    )
    def test_authorization_method_arguments_mask_only_token(
        self, line: str, expected: str
    ) -> None:
        text, fired = mask_line(line)
        assert text == expected
        assert "abc123" not in text
        assert "def456" not in text
        assert "dXNlcjpwYXNz" not in text
        assert "认证头" in fired

    def test_authorization_method_arguments_enter_mask_report(self) -> None:
        lines = [
            'headers.set("Authorization", "Bearer abc123")',
            "headers.add('Authorization', 'Bearer def456')",
            'req.setHeader("Authorization", "Basic dXNlcjpwYXNz")',
        ]
        outcomes, report = _mask_with_report(lines)
        assert all("认证头" in fired for _, fired in outcomes)
        assert report.fired
        assert report.total_replacements == 3
        assert report.rules == {"认证头": 3}


class TestSeparatorAndSameLineAssignments:
    @pytest.mark.parametrize(
        "line, expected",
        [
            ("password=abc123;", "password=****;"),
            ("password=abc123,", "password=****,"),
            ("password=abc123; next=1", "password=****; next=1"),
            ("password=abc123, next=1", "password=****, next=1"),
            (
                "DB_PASSWORD=abc123; MAX_TOKEN=4096",
                "DB_PASSWORD=****; MAX_TOKEN=4096",
            ),
            (
                "DB_PASSWORD=abc123;MAX_TOKEN=4096",
                "DB_PASSWORD=****;MAX_TOKEN=4096",
            ),
        ],
    )
    def test_trailing_separators_and_same_line_assignments_are_preserved(
        self, line: str, expected: str
    ) -> None:
        text, fired = mask_line(line)
        assert text == expected
        assert "abc123" not in text
        assert "凭据赋值" in fired
        assert looks_like_secret_assignment(line)

    @pytest.mark.parametrize(
        "line, expected",
        [
            ("password=abc;def", "password=****"),
            ("password=abc,def", "password=****"),
        ],
    )
    def test_embedded_separators_still_mask_whole_value(
        self, line: str, expected: str
    ) -> None:
        text, fired = mask_line(line)
        assert text == expected
        assert "凭据赋值" in fired
        assert looks_like_secret_assignment(line)

    def test_separator_cases_enter_mask_report(self) -> None:
        lines = [
            "password=abc123;",
            "password=abc123; next=1",
            "DB_PASSWORD=abc123;MAX_TOKEN=4096",
        ]
        outcomes, report = _mask_with_report(lines)
        assert [masked for masked, _ in outcomes] == [
            "password=****;",
            "password=****; next=1",
            "DB_PASSWORD=****;MAX_TOKEN=4096",
        ]
        assert report.fired
        assert report.total_replacements == 3
        assert report.rules == {"凭据赋值": 3}


class TestEnvironmentReferencesArePreserved:
    @pytest.mark.parametrize(
        "line",
        [
            "password: ${DB_PASSWORD}",
            "password=${DB_PASSWORD}",
            'password="$DB_PASSWORD"',
            "password='$DB_PASSWORD'",
            'password="${DB_PASSWORD}"',
            "password='$(printenv DB_PASSWORD)'",
            'password="$(printenv DB_PASSWORD)"',
            "password = $DB_PASSWORD",
        ],
    )
    def test_environment_references_stay_unchanged(self, line: str) -> None:
        text, fired = mask_line(line)
        assert text == line
        assert fired == []
        assert not looks_like_secret_assignment(line)

    def test_environment_references_do_not_enter_mask_report(self) -> None:
        lines = [
            "password: ${DB_PASSWORD}",
            'password="$DB_PASSWORD"',
            "password='$(printenv DB_PASSWORD)'",
        ]
        outcomes, report = _mask_with_report(lines)
        assert outcomes == [(line, []) for line in lines]
        assert not report.fired
        assert report.total_replacements == 0
        assert report.rules == {}
        assert report.samples == []
        assert report.summary() == "未发现需要脱敏的内容"


class TestCommentsAndAnnotations:
    @pytest.mark.parametrize(
        "line, expected",
        [
            ("password=abc123 /* comment */", "password=**** /* comment */"),
            ("password=abc123 (legacy)", "password=**** (legacy)"),
            ("DB_PASSWORD=abc123 [prod]", "DB_PASSWORD=**** [prod]"),
            ("// (password=abc123)", "// (password=****)"),
            ("# (password=abc123)", "# (password=****)"),
            ("-- (password=abc123)", "-- (password=****)"),
            ("/* ( */ password=abc123", "/* ( */ password=****"),
        ],
    )
    def test_block_comments_annotations_and_comment_parentheses_are_masked(
        self, line: str, expected: str
    ) -> None:
        text, fired = mask_line(line)
        assert text == expected
        assert "abc123" not in text
        assert "凭据赋值" in fired
        assert looks_like_secret_assignment(line)

    def test_comment_and_annotation_cases_enter_mask_report(self) -> None:
        lines = [
            "password=abc123 /* comment */",
            "password=abc123 (legacy)",
            "DB_PASSWORD=abc123 [prod]",
            "// (password=abc123)",
        ]
        outcomes, report = _mask_with_report(lines)
        assert all("凭据赋值" in fired for _, fired in outcomes)
        assert report.fired
        assert report.total_replacements == 4
        assert report.rules == {"凭据赋值": 4}


class TestAttributeChainsArePreserved:
    @pytest.mark.parametrize(
        "line",
        [
            "token = credentials.value",
            "password = foo.bar.baz",
            "password = credentials.pass",
            "token = oauth.access",
            "password = auth.password",
            "password = config.password",
            "password = user.profile.password",
            "password = foo.bar",
            "token = remote.value",
            "secret = foo.bar",
            "TOKEN = remote.value",
        ],
    )
    def test_attribute_chains_stay_unchanged(self, line: str) -> None:
        text, fired = mask_line(line)
        assert text == line
        assert fired == []
        assert not looks_like_secret_assignment(line)

    def test_attribute_chains_do_not_enter_mask_report(self) -> None:
        lines = [
            "token = credentials.value",
            "password = foo.bar.baz",
            "password = credentials.pass",
            "token = oauth.access",
            "password = foo.bar",
            "token = remote.value",
            "secret = foo.bar",
        ]
        outcomes, report = _mask_with_report(lines)
        assert outcomes == [(line, []) for line in lines]
        assert not report.fired
        assert report.total_replacements == 0
        assert report.rules == {}
