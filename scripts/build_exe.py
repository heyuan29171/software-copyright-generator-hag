"""Build a single-file Windows executable.

Checked in so the build is reproducible and reviewable rather than a command
someone pasted once. Run it with::

    python scripts/build_exe.py

The result is ``dist/软著申请材料生成软件.exe``: one file, no console window,
no Python installation required on the target machine.
"""

from __future__ import annotations

import os
import hashlib
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APP_NAME = "软著申请材料生成软件"
ENTRY = ROOT / "src" / "hag" / "app.py"
DIST = ROOT / "dist"
BUILD = ROOT / "build"

# Modules imported lazily or through the mcp SDK that PyInstaller cannot see
# by scanning alone. Missing any of these shows up as a crash at runtime.
HIDDEN_IMPORTS = [
    "fpdf",
    "fontTools",
    "fontTools.ttLib",
    "fontTools.pens",
    "fontTools.pens.recordingPen",
    "pypdf",
    "pypdf._reader",
    # The mcp server is reachable only through ``hag.app --mcp``. PyInstaller
    # follows imports statically, so the whole package is named explicitly.
    "mcp",
    "mcp.server",
    "mcp.server.mcpserver",
    "mcp.server.stdio",
    "mcp.types",
]

# Packages whose submodules are reached dynamically.
COLLECT_SUBMODULES = ["fpdf", "fontTools", "pypdf", "mcp"]

EXCLUDES = [
    # Not used by either entry point, and large.
    "pytest",
    "numpy",
    "pandas",
    "matplotlib",
    "PySide6",
    "PyQt5",
    "PyQt6",
]


def build(*, console: bool = False, lite: bool = False) -> Path:
    """Build the executable.

    `console=True` produces a variant that keeps its console, used only by the
    self-test: a windowed build has no stdout, so verification output would be
    invisible.

    `lite=True` omits the MCP server and its dependencies. The MCP SDK brings in
    cryptography, Pillow, lxml and pydantic, which is most of the file size; a
    buyer using the window needs none of it. The lite build keeps the whole GUI
    and generation pipeline, and `--mcp` reports that the server is unavailable
    rather than failing obscurely.
    """
    DIST.mkdir(exist_ok=True)
    BUILD.mkdir(exist_ok=True)

    if console:
        name = f"{APP_NAME}-verify"
    elif lite:
        name = f"{APP_NAME}-lite"
    else:
        name = APP_NAME
    # Both variants use the real entry point, so the verify build exercises the
    # same code paths as the shipped one. Earlier the verify build pointed at
    # the self-test script instead, which meant it could not be used to check
    # that ``--mcp`` works — the flag was swallowed by an unrelated argparse.
    entry = ENTRY

    args = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        # No console: this is the flag that stops a black window appearing.
        *([] if console else ["--windowed"]),
        "--onefile",
        # UPX can corrupt bundled runtime DLLs and is never used for releases.
        "--noupx",
        "--name",
        name,
        "--distpath",
        str(DIST),
        "--workpath",
        str(BUILD),
        "--specpath",
        str(BUILD),
        "--paths",
        str(ROOT / "src"),
        # Pull in the icon if one exists; skip silently otherwise.
        *(["--icon", str(ROOT / "assets" / "app.ico")] if (ROOT / "assets" / "app.ico").is_file() else []),
        # Windows file properties: author, copyright and version, shown on the
        # Details tab of the executable.
        *(
            ["--version-file", str(ROOT / "scripts" / "version_info.txt")]
            if (ROOT / "scripts" / "version_info.txt").is_file()
            else []
        ),
    ]

    hidden = list(HIDDEN_IMPORTS)
    collect = list(COLLECT_SUBMODULES)
    excludes = list(EXCLUDES)

    if lite:
        hidden = [m for m in hidden if not m.startswith("mcp")]
        collect = [p for p in collect if p != "mcp"]
        # The MCP SDK's own dependencies are the bulk of the size, and nothing
        # else in the application imports them.
        excludes += [
            "mcp",
            "cryptography",
            "pydantic",
            "pydantic_core",
            "PIL",
            "lxml",
            "httpx",
            "httpcore",
            "h11",
            "certifi",
            "jsonschema",
            "referencing",
            "rpds",
        ]

    for module in hidden:
        args.extend(["--hidden-import", module])

    for package in collect:
        args.extend(["--collect-submodules", package])

    for module in excludes:
        args.extend(["--exclude-module", module])

    args.append(str(entry))

    # PyInstaller resolves binary dependencies through PATH. Keep that lookup
    # on the Python installation and Windows system directories so unrelated
    # copies of runtime DLLs elsewhere on PATH (for example under WindowsApps)
    # are not bundled into the executable.
    system_root = os.environ.get("SystemRoot", r"C:\Windows")
    env = os.environ.copy()
    env["PATH"] = os.pathsep.join(
        [
            sys.base_prefix,
            str(Path(system_root) / "System32"),
            system_root,
        ]
    )

    print("building:", " ".join(args[:6]), "...")
    subprocess.run(args, check=True, cwd=ROOT, env=env)

    produced = DIST / f"{name}.exe"
    if not produced.is_file():
        raise SystemExit(f"build did not produce {produced}")
    return produced


def verify(exe: Path) -> None:
    """Sanity-check the artefact rather than trusting the build's own report."""
    size_mb = exe.stat().st_size / (1024 * 1024)
    print(f"built {exe.name} ({size_mb:.1f} MB)")
    if size_mb < 5:
        raise SystemExit(
            "the executable is implausibly small; the application was probably "
            "not bundled. Check that the entry point imports the GUI."
        )


def verify_release(exe: Path, lite: bool) -> None:
    verify(exe)
    subprocess.run([str(exe), "--self-test"], check=True, timeout=240)
    if not lite:
        subprocess.run([sys.executable, str(ROOT / "scripts/probe_mcp.py"), str(exe)],
                       check=True, timeout=360)
    with exe.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    exe.with_suffix(".exe.sha256").write_text(f"{digest}  {exe.name}\n", encoding="utf8")


if __name__ == "__main__":
    lite = "--lite" in sys.argv
    verify_release(build(console="--console" in sys.argv, lite=lite), lite)
