"""Project discovery.

Identify source files by **content**, not by a fixed extension whitelist. A
Godot project, a GameMaker script or a language invented next year should not
need a code change to be picked up. Only explicit exclusions (build output,
dependencies, binary assets, minified bundles) are name-based.

Every skipped file is reported with a reason. Silent skipping is how material
ends up inexplicably short, which then pushes a project below the 60-page
threshold and forces an arbitrary fallback.
"""

from __future__ import annotations

import json
import os
import stat
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path

# Directories never walked. Matched on plain name at any depth.
SKIP_DIRS = frozenset(
    {
        ".git",
        ".ssh",
        ".aws",
        ".azure",
        ".gnupg",
        ".kube",
        ".hg",
        ".svn",
        ".idea",
        ".vscode",
        ".vs",
        "__pycache__",
        "node_modules",
        "bower_components",
        "vendor",
        "dist",
        "build",
        "out",
        "target",
        "coverage",
        ".next",
        ".nuxt",
        ".output",
        ".svelte-kit",
        ".turbo",
        ".cache",
        ".venv",
        "venv",
        "env",
        ".eggs",
        ".tox",
        ".mypy_cache",
        ".ruff_cache",
        ".pytest_cache",
        # Generated materials must never be re-ingested.
        "软件著作权申请资料",
    }
)

# Filenames never included.
SKIP_FILES = frozenset(
    {
        # Version-control housekeeping. These are configuration for git, not
        # part of the software, and their `#` lines are comments that would
        # otherwise survive into the material.
        ".gitignore",
        ".gitattributes",
        ".gitmodules",
        ".dockerignore",
        ".eslintignore",
        ".prettierignore",
        ".npmignore",
        ".editorconfig",
        "package-lock.json",
        "yarn.lock",
        "pnpm-lock.yaml",
        "poetry.lock",
        "Pipfile.lock",
        "Cargo.lock",
        "composer.lock",
        "Gemfile.lock",
        "go.sum",
        "代码提取清单.json",
        "选材变化.json",
        ".DS_Store",
        "Thumbs.db",
    }
)

SKIP_SUFFIXES = frozenset(
    {
        # binary / media
        ".png",
        ".jpg",
        ".jpeg",
        ".gif",
        ".bmp",
        ".ico",
        ".webp",
        ".svg",
        ".ttf",
        ".otf",
        ".woff",
        ".woff2",
        ".eot",
        ".mp3",
        ".mp4",
        ".wav",
        ".avi",
        ".mov",
        ".zip",
        ".tar",
        ".gz",
        ".7z",
        ".rar",
        ".exe",
        ".dll",
        ".so",
        ".dylib",
        ".class",
        ".jar",
        ".pyc",
        ".o",
        ".a",
        ".wasm",
        # generated / minified
        ".map",
        ".min.js",
        ".min.css",
        # docs and formats that are not source
        ".md",
        ".txt",
        ".pdf",
        ".doc",
        ".docx",
        ".xls",
        ".xlsx",
        ".ppt",
        ".pptx",
    }
)

# Treated as binary if a NUL byte appears in the first block.
_BINARY_SNIFF_BYTES = 8192
_MAX_FILE_BYTES = 2 * 1024 * 1024


class SkipReason(str, Enum):
    BINARY = "binary"
    TOO_LARGE = "too_large"
    EMPTY = "empty"
    LOCK_FILE = "lock_file"
    GENERATED = "generated"
    SECRET = "secret"
    LINK = "link"
    UNREADABLE = "unreadable"


_ENV_SOURCE_SUFFIXES = frozenset(
    {
        ".py",
        ".pyi",
        ".pyx",
        ".js",
        ".jsx",
        ".mjs",
        ".cjs",
        ".ts",
        ".tsx",
        ".mts",
        ".cts",
        ".vue",
        ".svelte",
        ".go",
        ".rs",
        ".java",
        ".kt",
        ".kts",
        ".scala",
        ".groovy",
        ".c",
        ".h",
        ".cc",
        ".cpp",
        ".cxx",
        ".hpp",
        ".hh",
        ".cs",
        ".fs",
        ".vb",
        ".swift",
        ".m",
        ".mm",
        ".rb",
        ".php",
        ".pl",
        ".pm",
        ".lua",
        ".r",
        ".sh",
        ".bash",
        ".zsh",
        ".ps1",
        ".psm1",
        ".bat",
        ".cmd",
        ".sql",
        ".dart",
        ".ex",
        ".exs",
        ".erl",
        ".clj",
        ".hs",
        ".ml",
        ".nim",
        ".zig",
        ".v",
        ".asm",
        ".s",
        ".html",
        ".css",
        ".scss",
        ".less",
    }
)


_PRIVATE_NAMES = frozenset({
    ".npmrc", ".pypirc", ".netrc", ".git-credentials", ".dockercfg", "auth.json",
    "credentials.json", "secrets.json", "id_rsa", "id_ed25519", "id_ecdsa", "id_dsa",
})
_PRIVATE_SUFFIXES = (
    ".hag.json", ".pem", ".key", ".pfx", ".p12", ".jks", ".keystore", ".ppk", ".kdbx",
)


def _is_private_name(name: str) -> bool:
    name = name.casefold()
    return (
        _is_env_file(name)
        or name in _PRIVATE_NAMES
        or name.endswith(_PRIVATE_SUFFIXES)
        or (name.startswith(("client_secret_", "service-account", "service_account"))
            and name.endswith(".json"))
    )


def _private_json(text: str) -> bool:
    # Profiles may have been saved under a user-chosen name instead of *.hag.json.
    if not text.lstrip().startswith("{"):
        return False
    try:
        data = json.loads(text)
    except (ValueError, RecursionError):
        return False
    if not isinstance(data, dict):
        return False
    return (
        {"project_root", "software_name", "owner", "main_functions"} <= data.keys()
        or {"private_key", "client_email"} <= data.keys()
        or {"auths", "credsStore"} <= data.keys()
    )


def is_link(path: Path) -> bool:
    """Skip links, directory junctions and other Windows reparse points."""
    info = path.lstat()
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )


def local_directory(directory: Path, *, allow_missing: bool = False) -> Path:
    """Validate each ancestor before accessing a child. Never resolve a link first."""
    if str(directory).replace("\\", "/").startswith("//"):
        raise ValueError("请选择本机目录，不支持网络或设备路径")
    target = Path(os.path.abspath(directory))
    if target.anchor.startswith(("\\\\", "//")):
        raise ValueError("请选择本机目录")
    if os.name == "nt":
        import ctypes

        if ctypes.windll.kernel32.GetDriveTypeW(target.anchor) == 4:  # DRIVE_REMOTE
            raise ValueError("请选择本机磁盘上的目录")
    for current in (*reversed(target.parents), target):
        try:
            linked = is_link(current)
        except FileNotFoundError:
            if allow_missing and current != current.parent:
                break
            raise
        if linked:
            raise ValueError("路径含有链接或目录联接，请选择普通目录")
        if not current.is_dir():
            raise NotADirectoryError(f"not a directory: {current}")
    return target


def _is_env_file(name: str) -> bool:
    """Environment files hold deployment credentials, not program source."""
    lowered = name.lower()
    if lowered in {".env", ".envrc", "env"}:
        return True
    if Path(lowered).suffix in _ENV_SOURCE_SUFFIXES:
        return False
    return (
        lowered.startswith((".env.", ".envrc.", "env."))
        or lowered.endswith(".env")
        or ".env." in lowered
    )


@dataclass(frozen=True, slots=True)
class SkippedFile:
    path: Path
    reason: SkipReason
    detail: str = ""

    @property
    def report_name(self) -> str:
        if self.reason in {SkipReason.SECRET, SkipReason.LINK}:
            return "[private]"
        return self.path.name


@dataclass(slots=True)
class SourceFile:
    path: Path
    rel_path: str
    suffix: str
    size: int
    text: str
    encoding: str = "utf-8"


@dataclass(slots=True)
class DiscoveryResult:
    sources: list[SourceFile] = field(default_factory=list)
    skipped: list[SkippedFile] = field(default_factory=list)

    @property
    def total_bytes(self) -> int:
        return sum(f.size for f in self.sources)


def _looks_generated(name: str) -> bool:
    lowered = name.lower()
    return (
        lowered.endswith(".min.js")
        or lowered.endswith(".min.css")
        or lowered.endswith(".bundle.js")
        or "_pb2.py" in lowered
        or lowered.endswith(".pb.go")
        or lowered.endswith(".designer.cs")
        or lowered.endswith(".g.dart")
    )


def decode_bytes(data: bytes) -> tuple[str, str]:
    """Decode source bytes, trying the encodings that appear in real repos.

    Returns (text, encoding_name). Raises UnicodeDecodeError only if every
    candidate fails.
    """
    if data.startswith(b"\xef\xbb\xbf"):
        return data.decode("utf-8-sig"), "utf-8-sig"
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16"), "utf-16"

    for encoding in ("utf-8", "gb18030", "big5"):
        try:
            return data.decode(encoding), encoding
        except UnicodeDecodeError:
            continue
    raise UnicodeDecodeError("utf-8", data, 0, len(data), "no candidate encoding decoded the file")


def _is_binary(data: bytes) -> bool:
    return b"\x00" in data[:_BINARY_SNIFF_BYTES]


def iter_files(
    root: Path, *, excluded_dirs: frozenset[Path] = frozenset(),
    skipped: list[SkippedFile] | None = None,
) -> Iterator[Path]:
    """Walk `root`, pruning dependency and build directories."""
    for entry in sorted(root.iterdir(), key=lambda p: p.name.lower()):
        try:
            if is_link(entry):
                if skipped is not None:
                    skipped.append(SkippedFile(entry, SkipReason.LINK, "link or reparse point"))
                continue
        except OSError:
            if skipped is not None:
                skipped.append(SkippedFile(entry, SkipReason.UNREADABLE, "metadata unavailable"))
            continue
        if entry.is_dir():
            if entry.name.casefold() in SKIP_DIRS:
                continue
            if excluded_dirs:
                try:
                    if entry.resolve() in excluded_dirs:
                        continue
                except OSError:
                    pass
            yield from iter_files(entry, excluded_dirs=excluded_dirs, skipped=skipped)
        elif entry.is_file():
            yield entry


def discover(
    root: Path,
    *,
    max_bytes: int = _MAX_FILE_BYTES,
    exclude_dirs: Iterable[Path] = (),
) -> DiscoveryResult:
    """Scan `root` and return decodable source files plus skip reasons."""
    root = root.resolve()
    if not root.is_dir():
        raise NotADirectoryError(root)

    excluded_dirs = frozenset(Path(path).resolve() for path in exclude_dirs)
    result = DiscoveryResult()

    for path in iter_files(root, excluded_dirs=excluded_dirs, skipped=result.skipped):
        name = path.name
        rel = path.relative_to(root).as_posix()

        if _is_private_name(name):
            result.skipped.append(SkippedFile(path, SkipReason.SECRET, "private configuration"))
            continue

        if name in SKIP_FILES:
            result.skipped.append(SkippedFile(path, SkipReason.LOCK_FILE))
            continue

        lowered = name.lower()
        if any(lowered.endswith(suffix) for suffix in SKIP_SUFFIXES):
            result.skipped.append(SkippedFile(path, SkipReason.GENERATED, "excluded by suffix"))
            continue

        if _looks_generated(name):
            result.skipped.append(SkippedFile(path, SkipReason.GENERATED, "generated/minified"))
            continue

        try:
            size = path.stat().st_size
        except OSError as exc:
            result.skipped.append(SkippedFile(path, SkipReason.UNREADABLE, exc.strerror or "read failed"))
            continue

        if size == 0:
            result.skipped.append(SkippedFile(path, SkipReason.EMPTY))
            continue
        if size > max_bytes:
            result.skipped.append(
                SkippedFile(path, SkipReason.TOO_LARGE, f"{size} bytes > {max_bytes}")
            )
            continue

        try:
            data = path.read_bytes()
        except OSError as exc:
            result.skipped.append(SkippedFile(path, SkipReason.UNREADABLE, exc.strerror or "read failed"))
            continue

        if _is_binary(data) and not data.startswith((b"\xff\xfe", b"\xfe\xff")):
            result.skipped.append(SkippedFile(path, SkipReason.BINARY))
            continue

        try:
            text, encoding = decode_bytes(data)
        except UnicodeDecodeError as exc:
            result.skipped.append(SkippedFile(path, SkipReason.UNREADABLE, exc.reason))
            continue

        if _private_json(text):
            result.skipped.append(SkippedFile(path, SkipReason.SECRET, "private configuration"))
            continue

        result.sources.append(
            SourceFile(
                path=path,
                rel_path=rel,
                suffix=path.suffix.lower(),
                size=size,
                text=text,
                encoding=encoding,
            )
        )

    return result


def summarize_by_suffix(sources: Iterable[SourceFile]) -> list[tuple[str, int, int]]:
    """Aggregate (suffix, file count, total bytes) sorted by byte volume."""
    buckets: dict[str, list[int]] = {}
    for source in sources:
        bucket = buckets.setdefault(source.suffix or "<none>", [0, 0])
        bucket[0] += 1
        bucket[1] += source.size
    return [(suffix, count, size) for suffix, (count, size) in sorted(buckets.items(), key=lambda kv: -kv[1][1])]
