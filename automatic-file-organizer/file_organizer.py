#!/usr/bin/env python3
"""Automatic File Organizer.

Sort the files in a folder into subfolders by category, by extension,
or by modification date. Every run can be previewed with ``--dry-run``
first, and a real run writes an undo log so the whole batch can be
reversed with one command.

Safety rules built in:

- Nothing is overwritten. If the destination name is taken, the moved
  file gets a `` (1)``, `` (2)`` ... suffix.
- Hidden files, symlinks, and directories are skipped unless hidden
  files are explicitly included.
- Files already sitting in their destination folder are left alone,
  so re-running the organizer is a no-op.
- The undo log itself is never moved.

Standard library only.
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

CATEGORIES: dict[str, set[str]] = {
    "Images": {".jpg", ".jpeg", ".png", ".gif", ".bmp", ".svg", ".webp",
               ".ico", ".tiff", ".tif", ".heic"},
    "Documents": {".pdf", ".doc", ".docx", ".txt", ".md", ".odt", ".rtf",
                  ".xls", ".xlsx", ".ppt", ".pptx", ".csv", ".epub"},
    "Audio": {".mp3", ".wav", ".flac", ".ogg", ".m4a", ".aac"},
    "Video": {".mp4", ".mkv", ".avi", ".mov", ".webm", ".wmv"},
    "Archives": {".zip", ".tar", ".gz", ".bz2", ".xz", ".7z", ".rar"},
    "Code": {".py", ".js", ".ts", ".html", ".css", ".java", ".c", ".cpp",
             ".h", ".rs", ".go", ".rb", ".php", ".sh", ".json", ".xml",
             ".yaml", ".yml", ".toml"},
    "Installers": {".exe", ".msi", ".dmg", ".deb", ".rpm", ".appimage"},
}

EXTENSION_TO_CATEGORY = {
    ext: category for category, exts in CATEGORIES.items() for ext in exts
}

MODES = ("category", "extension", "date")
DEFAULT_LOG_NAME = ".organizer-undo.json"


@dataclass(frozen=True)
class Move:
    source: Path
    destination: Path


def category_for(path: Path) -> str:
    """Return the category folder name for a file."""
    return EXTENSION_TO_CATEGORY.get(path.suffix.lower(), "Other")


def destination_folder(root: Path, path: Path, mode: str) -> Path:
    """Where a file belongs under ``root`` for the given mode."""
    if mode == "category":
        return root / category_for(path)
    if mode == "extension":
        ext = path.suffix.lower().lstrip(".")
        return root / (ext if ext else "no-extension")
    if mode == "date":
        stamp = datetime.fromtimestamp(path.stat().st_mtime)
        return root / f"{stamp.year:04d}" / f"{stamp.month:02d}"
    raise ValueError(f"unknown mode: {mode!r} (choose from {', '.join(MODES)})")


def _is_hidden(path: Path, root: Path) -> bool:
    return any(part.startswith(".") for part in path.relative_to(root).parts)


def iter_files(root: Path, recursive: bool, include_hidden: bool):
    """Yield regular files under root, honouring the skip rules."""
    candidates = root.rglob("*") if recursive else root.iterdir()
    for path in sorted(candidates):
        if path.is_symlink() or not path.is_file():
            continue
        if not include_hidden and _is_hidden(path, root):
            continue
        yield path


def unique_destination(destination: Path, reserved: set[Path]) -> Path:
    """Return destination, or a ``name (n).ext`` variant if taken."""
    if destination not in reserved and not destination.exists():
        return destination
    stem, suffix, parent = destination.stem, destination.suffix, destination.parent
    counter = 1
    while True:
        candidate = parent / f"{stem} ({counter}){suffix}"
        if candidate not in reserved and not candidate.exists():
            return candidate
        counter += 1


def plan_moves(
    root: Path,
    mode: str = "category",
    recursive: bool = False,
    include_hidden: bool = False,
    exclude: Path | None = None,
) -> list[Move]:
    """Work out every move without touching the filesystem."""
    root = root.expanduser().resolve()
    if not root.is_dir():
        raise NotADirectoryError(f"not a directory: {root}")
    if mode not in MODES:
        raise ValueError(f"unknown mode: {mode!r} (choose from {', '.join(MODES)})")
    excluded = exclude.resolve() if exclude else None

    moves: list[Move] = []
    reserved: set[Path] = set()
    for path in iter_files(root, recursive, include_hidden):
        if excluded is not None and path.resolve() == excluded:
            continue
        folder = destination_folder(root, path, mode)
        if path.parent == folder:
            continue  # already organised
        destination = unique_destination(folder / path.name, reserved)
        reserved.add(destination)
        moves.append(Move(source=path, destination=destination))
    return moves


def apply_moves(moves: list[Move]) -> list[Move]:
    """Perform planned moves, creating folders as needed."""
    done: list[Move] = []
    for move in moves:
        move.destination.parent.mkdir(parents=True, exist_ok=True)
        # Re-check at move time in case something appeared since planning.
        destination = unique_destination(move.destination, set())
        shutil.move(str(move.source), str(destination))
        done.append(Move(source=move.source, destination=destination))
    return done


def write_undo_log(log_path: Path, root: Path, mode: str, moves: list[Move]) -> None:
    payload = {
        "version": 1,
        "root": str(root),
        "mode": mode,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "moves": [
            {"from": str(m.source), "to": str(m.destination)} for m in moves
        ],
    }
    log_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = log_path.with_suffix(log_path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    tmp.replace(log_path)


def undo(log_path: Path) -> tuple[int, list[str]]:
    """Reverse the moves recorded in an undo log.

    Returns ``(restored_count, problems)``. A file that is missing, or
    whose original spot is now occupied, is reported as a problem and
    left where it is rather than overwriting anything.
    """
    try:
        payload = json.loads(log_path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise FileNotFoundError(f"undo log not found: {log_path}") from None
    except json.JSONDecodeError as exc:
        raise ValueError(f"undo log is not valid JSON: {exc}") from None
    entries = payload.get("moves")
    if not isinstance(entries, list):
        raise ValueError("undo log has no 'moves' list")

    restored, problems = 0, []
    for entry in reversed(entries):
        original, current = Path(entry["from"]), Path(entry["to"])
        if not current.is_file():
            problems.append(f"missing, cannot restore: {current}")
            continue
        if original.exists():
            problems.append(f"original location occupied, left in place: {current}")
            continue
        original.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(current), str(original))
        restored += 1
    return restored, problems


def summarise(moves: list[Move], root: Path) -> dict[str, int]:
    counts: dict[str, int] = {}
    for move in moves:
        folder = str(move.destination.parent.relative_to(root))
        counts[folder] = counts.get(folder, 0) + 1
    return dict(sorted(counts.items()))


def cmd_organize(args: argparse.Namespace) -> int:
    root = Path(args.path).expanduser().resolve()
    log_path = (
        Path(args.log).expanduser().resolve()
        if args.log else root / DEFAULT_LOG_NAME
    )
    try:
        moves = plan_moves(
            root, mode=args.mode, recursive=args.recursive,
            include_hidden=args.include_hidden, exclude=log_path,
        )
    except (NotADirectoryError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    if not moves:
        print(f"Nothing to organise in {root} — everything is already in place.")
        return 0

    for move in moves:
        print(f"  {move.source.relative_to(root)} -> "
              f"{move.destination.relative_to(root)}")
    summary = ", ".join(f"{folder}: {n}" for folder, n in summarise(moves, root).items())

    if args.dry_run:
        print(f"\nDry run: {len(moves)} file(s) would move ({summary}).")
        print("Nothing was changed. Re-run without --dry-run to apply.")
        return 0

    done = apply_moves(moves)
    write_undo_log(log_path, root, args.mode, done)
    print(f"\nMoved {len(done)} file(s) ({summary}).")
    print(f"Undo log: {log_path}")
    print(f"To reverse: python3 file_organizer.py undo \"{log_path}\"")
    return 0


def cmd_undo(args: argparse.Namespace) -> int:
    try:
        restored, problems = undo(Path(args.log).expanduser())
    except (FileNotFoundError, ValueError, KeyError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    for problem in problems:
        print(f"  ! {problem}")
    print(f"Restored {restored} file(s)."
          + (f" {len(problems)} could not be restored." if problems else ""))
    return 0 if not problems else 1


def cmd_categories(_args: argparse.Namespace) -> int:
    for category, extensions in CATEGORIES.items():
        print(f"{category}: {', '.join(sorted(extensions))}")
    print("Other: everything else")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="file_organizer.py",
        description="Sort a folder's files into subfolders, with dry-run and undo.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    org = sub.add_parser("organize", help="organise a folder")
    org.add_argument("path", help="folder to organise")
    org.add_argument("--mode", choices=MODES, default="category",
                     help="group by category (default), extension, or date")
    org.add_argument("--dry-run", action="store_true",
                     help="show what would move, change nothing")
    org.add_argument("--recursive", action="store_true",
                     help="also pull files out of subfolders")
    org.add_argument("--include-hidden", action="store_true",
                     help="include hidden files (skipped by default)")
    org.add_argument("--log", help="undo log path "
                     f"(default: <folder>/{DEFAULT_LOG_NAME})")
    org.set_defaults(func=cmd_organize)

    und = sub.add_parser("undo", help="reverse a previous organise run")
    und.add_argument("log", help="path to the undo log JSON")
    und.set_defaults(func=cmd_undo)

    cat = sub.add_parser("categories", help="list category -> extensions")
    cat.set_defaults(func=cmd_categories)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
