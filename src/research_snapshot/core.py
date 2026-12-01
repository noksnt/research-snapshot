"""Snapshot format v1. Only regular files and ordinary directories are supported."""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import stat
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Literal

Mode = Literal["copy", "reference"]
MANIFEST = "snapshot.json"
SCHEMA_VERSION = 1


@dataclass(frozen=True)
class FileRecord:
    path: str
    size: int
    sha256: str


@dataclass(frozen=True)
class Snapshot:
    directory: Path
    name: str
    created_at: str
    mode: Mode
    source_root: str
    paths: tuple[str, ...]
    exclude: tuple[str, ...]
    files: tuple[FileRecord, ...]

    @property
    def manifest_path(self) -> Path:
        return self.directory / MANIFEST

    @property
    def files_root(self) -> Path:
        """Default verification root; reference paths are local to the source host."""
        return (
            self.directory / "files" if self.mode == "copy" else Path(self.source_root)
        )


@dataclass(frozen=True)
class VerificationResult:
    missing: tuple[str, ...]
    changed: tuple[str, ...]
    unexpected: tuple[str, ...]

    @property
    def ok(self) -> bool:
        return not (self.missing or self.changed or self.unexpected)


def _relative(value: str | Path) -> str:
    """Accept portable, root-relative paths; never silently interpret '..'."""
    s = value.as_posix() if isinstance(value, Path) else value
    if not isinstance(s, str) or not s or "\\" in s or ":" in s or "\x00" in s:
        raise ValueError(f"Invalid relative path: {s!r}")
    p = PurePosixPath(s)
    if p.is_absolute() or ".." in p.parts:
        raise ValueError(f"Invalid relative path: {s!r}")
    return p.as_posix()


def _selection(values: Iterable[str | Path]) -> tuple[str, ...]:
    if isinstance(values, (str, Path)):
        raise TypeError("Pass a sequence of paths, e.g. ['common/'], not a single path")
    return tuple(sorted({_relative(value) for value in values}))


def _under(path: str, parent: str) -> bool:
    return parent == "." or path == parent or path.startswith(parent + "/")


def _kind(path: Path) -> str:
    info = path.lstat()
    # Reject symlinks and Windows reparse points (including junctions).
    if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & getattr(
        stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400
    ):
        raise ValueError(f"Links/reparse points are not supported: {path}")
    if stat.S_ISDIR(info.st_mode):
        return "dir"
    if stat.S_ISREG(info.st_mode):
        return "file"
    raise ValueError(f"Not a regular file or directory: {path}")


def _root(path: str | Path) -> Path:
    p = Path(path).expanduser().absolute()
    if _kind(p) != "dir":
        raise NotADirectoryError(str(p))
    return p.resolve(strict=True)


def _scan(
    root: Path,
    paths: tuple[str, ...],
    exclude: tuple[str, ...],
    *,
    allow_missing: bool = False,
) -> tuple[list[str], list[str]]:
    """Return selected file and directory paths, without following links."""
    files: set[str] = set()
    dirs: set[str] = set()

    def excluded(rel: str) -> bool:
        return any(_under(rel, item) for item in exclude)

    def visit(rel: str) -> None:
        if excluded(rel) or rel in dirs or rel in files:
            return
        p = root / rel
        try:
            kind = _kind(p)
        except FileNotFoundError:
            if allow_missing:
                return
            raise
        if kind == "file":
            files.add(rel)
            return
        dirs.add(rel)
        for child in sorted(p.iterdir(), key=lambda item: item.name):
            visit(_relative(child.relative_to(root)))

    for rel in paths:
        if excluded(rel):
            continue
        # Explicit deep paths must not bypass a symlink in an ancestor.
        parts = PurePosixPath(rel).parts
        try:
            for i in range(1, len(parts)):
                parent = root.joinpath(*parts[:i])
                if _kind(parent) != "dir":
                    raise NotADirectoryError(str(parent))
        except (FileNotFoundError, NotADirectoryError):
            if allow_missing:
                continue
            raise
        visit(rel)
    return sorted(files), sorted(dirs)


def _fingerprint(path: Path, relative: str) -> FileRecord:
    digest = hashlib.sha256()
    size = 0
    with path.open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            digest.update(chunk)
            size += len(chunk)
    return FileRecord(relative, size, digest.hexdigest())


def snapshot(
    *,
    root: str | Path,
    destination: str | Path,
    paths: Iterable[str | Path] = (".",),
    mode: Mode = "copy",
    exclude: Iterable[str | Path] = (),
) -> Snapshot:
    """Record selected files under root, optionally copying their bytes.

    Paths/exclusions are exact root-relative paths (directory means subtree).
    A new destination is required, outside all selected, non-excluded trees.
    Do not modify source files while creating a snapshot.
    """
    if mode not in ("copy", "reference"):
        raise ValueError(f"Invalid mode: {mode!r}")
    base = _root(root)
    selected = _selection(paths)
    excluded = _selection(exclude)
    if not selected:
        raise ValueError("At least one selected path is required")
    dest = Path(destination).expanduser().absolute()
    # Resolve existing parents for containment check; preserve final name for mkdir.
    dest = dest.parent.resolve() / dest.name
    if dest.exists() or dest.is_symlink():
        raise FileExistsError(str(dest))
    if dest.is_relative_to(base):
        rel = dest.relative_to(base).as_posix()
        if any(_under(rel, item) for item in selected) and not any(
            _under(rel, item) for item in excluded
        ):
            raise ValueError("Destination must not be inside the selected source tree")
    files, dirs = _scan(base, selected, excluded)
    if not files:
        raise ValueError("Snapshot selection contains no files")
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.mkdir(exist_ok=False)  # reserve name; never overwrite an existing snapshot
    try:
        target = dest / "files"
        if mode == "copy":
            target.mkdir()
            for rel in dirs:
                (target / rel).mkdir(parents=True, exist_ok=True)
        records = []
        for rel in files:
            src = base / rel
            if mode == "copy":
                dst = target / rel
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(src, dst)
                # Fingerprint the bytes that are actually retained.
                records.append(_fingerprint(dst, rel))
            else:
                records.append(_fingerprint(src, rel))
        manifest = {
            "schema_version": SCHEMA_VERSION,
            "name": dest.name,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "mode": mode,
            "source_root": str(base),
            "paths": list(selected),
            "exclude": list(excluded),
            "files": [dict(path=r.path, size=r.size, sha256=r.sha256) for r in records],
        }
        # Manifest is published last. An interrupted/incomplete directory has no manifest.
        tmp = dest / (MANIFEST + ".tmp")
        tmp.write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        tmp.replace(dest / MANIFEST)
        return load_snapshot(dest)
    except BaseException:
        shutil.rmtree(dest)
        raise


def load_snapshot(directory: str | Path) -> Snapshot:
    """Read a v1 manifest; does not read or hash the recorded files."""
    directory = Path(directory).expanduser().resolve(strict=True)
    obj = json.loads((directory / MANIFEST).read_text(encoding="utf-8"))
    if (
        not isinstance(obj, dict)
        or type(obj.get("schema_version")) is not int
        or obj["schema_version"] != SCHEMA_VERSION
    ):
        raise ValueError("Unsupported snapshot schema")
    try:
        for key in ("name", "created_at", "source_root"):
            if not isinstance(obj[key], str) or not obj[key]:
                raise ValueError(f"Invalid {key}")
        if obj["mode"] not in ("copy", "reference"):
            raise ValueError("Invalid mode")
        if not isinstance(obj["paths"], list) or not isinstance(obj["exclude"], list):
            raise ValueError("Invalid selection")
        paths, exclude = _selection(obj["paths"]), _selection(obj["exclude"])
        if not paths or not isinstance(obj["files"], list) or not obj["files"]:
            raise ValueError("Empty selection or file list")
        records = []
        seen = set()
        for entry in obj["files"]:
            rel = _relative(entry["path"])
            size, sha = entry["size"], entry["sha256"]
            if (
                rel == "."
                or rel != entry["path"]
                or rel in seen
                or not any(_under(rel, item) for item in paths)
                or any(_under(rel, item) for item in exclude)
                or type(size) is not int
                or size < 0
                or not isinstance(sha, str)
                or not re.fullmatch(r"[0-9a-f]{64}", sha)
            ):
                raise ValueError(f"Invalid file record: {entry!r}")
            seen.add(rel)
            records.append(FileRecord(rel, size, sha))
        return Snapshot(
            directory,
            obj["name"],
            obj["created_at"],
            obj["mode"],
            obj["source_root"],
            paths,
            exclude,
            tuple(sorted(records, key=lambda r: r.path)),
        )
    except (KeyError, TypeError) as exc:
        raise ValueError("Invalid snapshot manifest") from exc


def verify(snap: Snapshot, *, root: str | Path | None = None) -> VerificationResult:
    """Compare selected files with the manifest, including additions and removals.

    For a relocated reference/copy, pass its physical root explicitly.
    I/O failures, links and unsupported file types raise rather than report success.
    """
    base = _root(snap.files_root if root is None else root)
    actual, _ = _scan(base, snap.paths, snap.exclude, allow_missing=True)
    expected = {r.path: r for r in snap.files}
    actual_set = set(actual)
    changed = []
    for rel in sorted(actual_set & expected.keys()):
        p = base / rel
        if (
            p.stat().st_size != expected[rel].size
            or _fingerprint(p, rel) != expected[rel]
        ):
            changed.append(rel)
    return VerificationResult(
        tuple(sorted(expected.keys() - actual_set)),
        tuple(changed),
        tuple(sorted(actual_set - expected.keys())),
    )
