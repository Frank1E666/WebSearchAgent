"""Locate retained artifact bytes in this checkout, without rewriting old records.

Historical captures contain the original machine's absolute WebSearchAgent path.
This explicit relocation is only for offline fixtures, never for runtime results.
"""
from pathlib import Path, PurePosixPath, PureWindowsPath


ROOT = Path(__file__).resolve().parents[1]
ARCHIVE_MARKER = "/WebSearchAgent/artifacts/"


def archived_artifact_path(recorded: str, *, root: Path = ROOT) -> Path:
    normalized = recorded.replace("\\", "/")
    if normalized.startswith("artifacts/"):
        relative = normalized
    elif (PurePosixPath(normalized).is_absolute() or PureWindowsPath(normalized).is_absolute()) and normalized.count(ARCHIVE_MARKER) == 1:
        relative = "artifacts/" + normalized.split(ARCHIVE_MARKER, 1)[1]
    else:
        raise ValueError("Expected an artifacts path or an archived WebSearchAgent path")
    parts = PurePosixPath(relative).parts
    if ".." in parts or any(":" in part for part in parts):
        raise ValueError("Archived path must stay inside the checkout's artifacts directory")
    path = root.joinpath(*parts).resolve()
    if not path.is_relative_to((root / "artifacts").resolve()):
        raise ValueError("Archived path resolves outside the checkout's artifacts directory")
    return path
