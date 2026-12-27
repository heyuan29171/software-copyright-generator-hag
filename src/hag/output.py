"""Keep an existing artefact intact until its replacement is ready."""

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory


@contextmanager
def staged_file(target: Path) -> Iterator[Path]:
    """Stage on the same volume. Exceptions leave the previous file untouched."""
    with TemporaryDirectory(prefix=".hag-stage-", dir=target.parent) as staging:
        candidate = Path(staging) / target.name
        yield candidate
        candidate.replace(target)


def write_text(target: Path, text: str) -> None:
    with staged_file(target) as candidate:
        candidate.write_text(text, encoding="utf-8")
