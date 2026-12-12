"""List, download, and delete files in the captures directory."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Literal

CaptureKind = Literal["image", "audio", "video", "photo", "timelapse"]

MEDIA_EXTENSIONS = {".jpg", ".jpeg", ".png", ".wav", ".mp4", ".avi", ".webm"}


def _classify(path: Path) -> CaptureKind:
    name = path.name.lower()
    ext = path.suffix.lower()
    if ext in {".jpg", ".jpeg", ".png"}:
        if name.endswith("_timelapse.jpg"):
            return "timelapse"
        if name.endswith("_photo.jpg"):
            return "photo"
        return "image"
    if ext == ".wav":
        return "audio"
    return "video"


def _matches_kind(kind: str | None, item_kind: CaptureKind) -> bool:
    if not kind:
        return True
    if kind == item_kind:
        return True
    if kind == "image" and item_kind in {"image", "photo", "timelapse"}:
        return True
    return False


def safe_capture_path(captures_dir: Path, name: str) -> Path | None:
    safe = Path(name).name
    if not safe or safe.startswith("."):
        return None
    path = (captures_dir / safe).resolve()
    try:
        path.relative_to(captures_dir.resolve())
    except ValueError:
        return None
    return path


def list_captures(
    captures_dir: Path,
    *,
    kind: str | None = None,
    since: float | None = None,
) -> list[dict[str, Any]]:
    if not captures_dir.is_dir():
        return []

    items: list[dict[str, Any]] = []
    for path in captures_dir.iterdir():
        if not path.is_file() or path.name.startswith("."):
            continue
        if path.suffix.lower() not in MEDIA_EXTENSIONS:
            continue
        stat = path.stat()
        if since is not None and stat.st_mtime < since:
            continue
        item_kind = _classify(path)
        if not _matches_kind(kind, item_kind):
            continue
        items.append(
            {
                "name": path.name,
                "kind": item_kind,
                "size": stat.st_size,
                "mtime": stat.st_mtime,
                "url": f"/api/captures/{path.name}",
            }
        )
    items.sort(key=lambda item: item["mtime"], reverse=True)
    return items


def delete_capture(captures_dir: Path, name: str) -> bool:
    path = safe_capture_path(captures_dir, name)
    if path is None or not path.is_file():
        return False
    path.unlink()
    return True
