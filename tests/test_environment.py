"""Environment checks and single-file-component comment handling."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import NamedTemporaryFile
from unittest.mock import patch

import pytest

from hag.comments import strip_comments
from hag.environment import (
    Status,
    check_fonts,
    check_output_directory,
    check_output_writable,
    check_pdf_library,
    check_pdf_reader,
    check_python,
    run_all,
)


class TestEnvironment:
    def test_python_version_reported(self) -> None:
        item = check_python()
        assert item.status is Status.OK
        assert "." in item.detail

    def test_pdf_library_present(self) -> None:
        pytest.importorskip("fpdf")
        assert check_pdf_library().status is Status.OK

    def test_pdf_reader_present(self) -> None:
        pytest.importorskip("pypdf")
        assert check_pdf_reader().status is Status.OK

    def test_fonts_resolved(self) -> None:
        item = check_fonts()
        assert item.status in (Status.OK, Status.WARN)

    def test_run_all_does_not_write_in_cwd(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.chdir(tmp_path)
        sentinel = tmp_path / ".hag-write-test"
        sentinel.write_bytes(b"user data")
        with patch("hag.environment.NamedTemporaryFile", side_effect=AssertionError):
            item = run_all().items[-1]
        assert item.name == "输出目录"
        assert item.status is Status.OK
        assert "未实际写入" in item.detail
        assert sentinel.read_bytes() == b"user data"
        assert list(tmp_path.iterdir()) == [sentinel]

    def test_missing_directory_is_only_advisory(self, tmp_path: Path) -> None:
        target = tmp_path / "missing" / "out"
        item = run_all(target).items[-1]
        assert item.status is Status.WARN
        assert str(target) in item.detail
        assert f"父目录为 {tmp_path}" in item.detail
        assert "未实际写入" in item.detail
        assert "创建" in item.fix
        assert not target.parent.exists()

    @pytest.mark.parametrize("missing", [True, False])
    def test_access_denied_is_blocking(self, tmp_path: Path, missing: bool) -> None:
        target = tmp_path / "missing" if missing else tmp_path
        with patch("hag.environment.os.access", return_value=False) as access:
            assert check_output_directory(target).status is Status.FAIL
        assert access.call_args.args[0] == tmp_path
        assert not list(tmp_path.iterdir())

    def test_stat_error_is_not_treated_as_missing(self, tmp_path: Path) -> None:
        with patch("hag.discovery.is_link", side_effect=PermissionError("denied")):
            for check in (check_output_directory, check_output_writable):
                item = check(tmp_path)
                assert item.status is Status.FAIL
                assert "denied" in item.detail
        assert not list(tmp_path.iterdir())

    @pytest.mark.parametrize("child", [False, True])
    def test_file_blocks_output_directory(self, tmp_path: Path, child: bool) -> None:
        blocker = tmp_path / "file"
        blocker.write_text("x", encoding="utf-8")
        target = blocker / "out" if child else blocker
        assert check_output_directory(target).status is Status.FAIL
        assert check_output_writable(target).status is Status.FAIL
        assert blocker.read_text(encoding="utf-8") == "x"

    def test_write_probe_requires_an_existing_directory(self, tmp_path: Path) -> None:
        item = check_output_writable(tmp_path / "missing" / "out")
        assert item.status is Status.FAIL
        assert not list(tmp_path.iterdir())

    @pytest.mark.parametrize("kind", ["file", "hardlink", "symlink"])
    def test_write_probe_preserves_legacy_name(self, tmp_path: Path, kind: str) -> None:
        sentinel = tmp_path / ".hag-write-test"
        original = sentinel if kind == "file" else tmp_path / "original"
        original.write_bytes(b"user data")
        try:
            if kind == "hardlink":
                sentinel.hardlink_to(original)
            elif kind == "symlink":
                sentinel.symlink_to(original)
        except (OSError, NotImplementedError) as exc:
            pytest.skip(f"{kind} unavailable: {exc}")

        assert check_output_writable(tmp_path).status is Status.OK
        assert sentinel.samefile(original)
        assert sentinel.is_symlink() == (kind == "symlink")
        assert original.read_bytes() == b"user data"
        assert set(tmp_path.iterdir()) == {original, sentinel}

    def test_write_probe_rejects_output_link(self, tmp_path: Path) -> None:
        with patch("hag.discovery.is_link", return_value=True):
            assert check_output_directory(tmp_path).status is Status.FAIL
            assert check_output_writable(tmp_path).status is Status.FAIL
        assert not list(tmp_path.iterdir())

    def test_concurrent_probes_use_distinct_files(self, tmp_path: Path) -> None:
        names: list[Path] = []

        def capture_name(**kwargs):
            probe = NamedTemporaryFile(**kwargs)
            names.append(Path(probe.name))
            return probe

        with patch("hag.environment.NamedTemporaryFile", capture_name):
            with ThreadPoolExecutor(max_workers=4) as pool:
                results = list(pool.map(check_output_writable, [tmp_path] * 12))
        assert all(item.status is Status.OK for item in results)
        assert len(set(names)) == len(results)
        assert all(path.parent == tmp_path for path in names)
        assert not list(tmp_path.iterdir())

    def test_write_failure_cleans_up_probe(self, tmp_path: Path) -> None:
        probe = NamedTemporaryFile(dir=tmp_path)
        with (
            patch("hag.environment.NamedTemporaryFile", return_value=probe),
            patch.object(probe, "flush", side_effect=OSError("disk full")),
        ):
            item = check_output_writable(tmp_path)
        assert item.status is Status.FAIL
        assert "disk full" in item.detail
        assert probe.closed
        assert not list(tmp_path.iterdir())

    def test_run_all_lists_every_check(self) -> None:
        report = run_all()
        names = [i.name for i in report.items]
        assert "字体" in names
        assert "PDF 生成库" in names
        assert len(names) == 5

    def test_can_run_reflects_failures(self) -> None:
        report = run_all()
        assert report.can_run == (not report.failures)

    def test_text_is_readable(self) -> None:
        text = run_all().to_text()
        assert "字体" in text
        assert "处理：" in text or all(i.status is Status.OK for i in run_all().items)


class TestSingleFileComponents:
    """Vue and Svelte files mix HTML, JS and CSS comment styles."""

    def test_html_comment_removed_in_vue(self) -> None:
        src = "<div><!-- hidden --><span>x</span></div>"
        result = strip_comments(src, ".vue")
        assert "hidden" not in result.text
        assert "<span>x</span>" in result.text

    def test_html_comment_removed_in_svelte(self) -> None:
        src = "<div><!-- hidden --><span>x</span></div>"
        result = strip_comments(src, ".svelte")
        assert "hidden" not in result.text

    def test_script_comments_also_removed(self) -> None:
        src = "<script>\n// js\nconst a = 1; /* block */\n</script>"
        result = strip_comments(src, ".vue")
        assert "// js" not in result.text
        assert "block" not in result.text
        assert "const a = 1;" in result.text

    def test_style_comment_removed(self) -> None:
        src = "<style>\n.a { /* hidden */ color: red; }\n</style>"
        result = strip_comments(src, ".vue")
        assert "hidden" not in result.text
        assert "color: red" in result.text

    def test_code_between_comments_survives(self) -> None:
        src = "<template>\n  <div><!-- c --></div>\n</template>"
        result = strip_comments(src, ".vue")
        assert "<template>" in result.text
        assert "<div>" in result.text

    def test_plain_html_still_works(self) -> None:
        src = "<div><!-- c --><span>x</span></div>"
        result = strip_comments(src, ".html")
        assert "c -->" not in result.text


class TestNoFalseDeletion:
    """Deliberately tricky strings: the code must survive intact."""

    @pytest.mark.parametrize(
        ("src", "ext", "must_contain"),
        [
            ('const u = "http://x.com/a"; // c', ".js", "http://x.com/a"),
            ('s = "#fff"  # c', ".py", "#fff"),
            ('s = "/* x */"; // c', ".c", "/* x */"),
            ('s = "<!-- x -->"', ".html", "<!-- x -->"),
        ],
    )
    def test_string_contents_preserved(self, src: str, ext: str, must_contain: str) -> None:
        result = strip_comments(src, ext)
        assert must_contain in result.text

    def test_cpp_raw_string_preserved(self) -> None:
        src = 'auto s = R"(a // b)"; // note'
        result = strip_comments(src, ".cpp")
        assert "a // b" in result.text
        assert "note" not in result.text

    def test_kotlin_triple_quote_preserved(self) -> None:
        src = 'val s = """a // b""" // note'
        result = strip_comments(src, ".kt")
        assert "a // b" in result.text
        assert "note" not in result.text
