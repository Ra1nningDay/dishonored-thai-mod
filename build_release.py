"""Build installable Dishonored Thai localization files from translations.json."""

from __future__ import annotations

import argparse
import json
import re
import shutil
from pathlib import Path

from extract_int import LOC_SRC, WORK_DIR, extract_spans, line_body, read_text

DEFAULT_GAME_DIR = Path(r"D:\Steam\steamapps\common\Dishonored")
TRANSLATIONS_PATH = WORK_DIR / "translations.json"
STRINGS_PATH = WORK_DIR / "strings.jsonl"
RELEASE_DIR = WORK_DIR / "release"
MANIFEST_PATH = WORK_DIR / "manifest.json"


def write_utf16(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-16", newline="") as f:
        f.write(text)


def load_target_ids() -> set[str]:
    if not STRINGS_PATH.exists():
        return set()
    ids: set[str] = set()
    with STRINGS_PATH.open("r", encoding="utf-8") as f:
        for line in f:
            if line.strip():
                ids.add(json.loads(line)["id"])
    return ids


def build_file(src: Path, dst: Path, rel_path: str, translations: dict[str, str], target_ids: set[str]) -> tuple[int, int]:
    text = read_text(src)
    lines = text.splitlines(keepends=True)
    applied = 0
    missing = 0
    out_lines: list[str] = []

    for idx, line in enumerate(lines, start=1):
        body, newline = line_body(line)
        spans = extract_spans(line)
        if not spans:
            out_lines.append(line)
            continue

        replacements: list[tuple[int, int, str]] = []
        for span_index, (field, start, end) in enumerate(spans):
            entry_id = f"{rel_path}:{idx}:{span_index}:{field}"
            if entry_id in translations:
                replacements.append((start, end, translations[entry_id]))
                applied += 1
            elif entry_id in target_ids:
                missing += 1

        if replacements:
            new_body = body
            for start, end, replacement in sorted(replacements, reverse=True):
                new_body = new_body[:start] + replacement + new_body[end:]
            out_lines.append(new_body + newline)
        else:
            out_lines.append(line)

    write_utf16(dst, "".join(out_lines))
    return applied, missing


def update_toc(game_dir: Path, release_dir: Path) -> bool:
    toc_src = game_dir / "DishonoredGame" / "PCConsoleTOC.txt"
    if not toc_src.exists():
        return False
    toc_text = toc_src.read_text(encoding="utf-8", errors="replace")
    size_by_toc_path: dict[str, int] = {}
    for file_path in (path for path in release_dir.rglob("*") if path.is_file() and path.suffix.lower() == ".int"):
        rel = file_path.relative_to(release_dir).as_posix()
        if rel.startswith("Engine/"):
            toc_path = "../" + rel
        else:
            toc_path = "../" + rel
        toc_path = toc_path.replace("/", "\\")
        size_by_toc_path[toc_path.lower()] = file_path.stat().st_size

    pattern = re.compile(r"^(\d+)(\s+\d+\s+\d+\s+)(\.\.[\\/].*?)(\s+\d+)$", re.MULTILINE)

    def repl(match: re.Match[str]) -> str:
        path = match.group(3).replace("/", "\\").lower()
        if path in size_by_toc_path:
            return f"{size_by_toc_path[path]}{match.group(2)}{match.group(3)}{match.group(4)}"
        return match.group(0)

    updated = pattern.sub(repl, toc_text)
    toc_dst = release_dir / "DishonoredGame" / "PCConsoleTOC.txt"
    toc_dst.parent.mkdir(parents=True, exist_ok=True)
    toc_dst.write_text(updated, encoding="utf-8", newline="")
    return True


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--game-dir", type=Path, default=DEFAULT_GAME_DIR)
    parser.add_argument("--clean", action="store_true")
    parser.add_argument("--update-toc", action="store_true", help="write DishonoredGame/PCConsoleTOC.txt with updated sizes")
    args = parser.parse_args()

    if not LOC_SRC.exists():
        raise SystemExit(f"{LOC_SRC} not found. Run extract_int.py first.")
    translations = json.loads(TRANSLATIONS_PATH.read_text(encoding="utf-8")) if TRANSLATIONS_PATH.exists() else {}
    target_ids = load_target_ids()
    if args.clean and RELEASE_DIR.exists():
        shutil.rmtree(RELEASE_DIR)
    RELEASE_DIR.mkdir(parents=True, exist_ok=True)

    manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8")) if MANIFEST_PATH.exists() else {}
    manifest_files = manifest.get("files", [])
    rel_paths = [item["path"] for item in manifest_files] if manifest_files else [
        path.relative_to(LOC_SRC).as_posix() for path in LOC_SRC.rglob("*.int")
    ]

    total_applied = 0
    total_missing = 0
    file_count = 0
    for rel_path in rel_paths:
        src = LOC_SRC / Path(rel_path)
        if not src.exists():
            continue
        dst = RELEASE_DIR / Path(rel_path)
        applied, missing = build_file(src, dst, rel_path, translations, target_ids)
        total_applied += applied
        total_missing += missing
        file_count += 1

    toc_written = update_toc(args.game_dir.resolve(), RELEASE_DIR) if args.update_toc else False
    print(f"Built {file_count} files in {RELEASE_DIR}")
    print(f"Applied translations: {total_applied}")
    print(f"Missing translations left as English: {total_missing}")
    if args.update_toc:
        print(f"Updated PCConsoleTOC.txt: {'yes' if toc_written else 'no'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
