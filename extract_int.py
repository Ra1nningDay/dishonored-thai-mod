"""Copy Dishonored UE3 localization files and extract translatable strings.

The source files are UTF-16 UE3 .int files. This script only reads the game
directory and writes a working copy under dishonored/loc_src.
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path

WORK_DIR = Path(__file__).resolve().parent
LOC_SRC = WORK_DIR / "loc_src"
STRINGS_PATH = WORK_DIR / "strings.jsonl"
MANIFEST_PATH = WORK_DIR / "manifest.json"

DEFAULT_GAME_DIR = Path(r"D:\Steam\steamapps\common\Dishonored")
GAME_SOURCE_DIRS = [
    Path("DishonoredGame/Localization/INT"),
]
ENGINE_SOURCE_DIRS = [
    Path("Engine/Localization/INT"),
]

THAI_RE = re.compile(r"[\u0E00-\u0E7F]")
LETTER_RE = re.compile(r"[A-Za-z]")
FIELD_SKIP_RE = re.compile(
    r"(PackageName|FontName|ImageName|MovieName|ClassName|PathName|SoundCue|BankName|EventName|TextureName)",
    re.IGNORECASE,
)
CODELIKE_RE = re.compile(r"^[A-Za-z0-9_./:\\-]+$")


@dataclass
class Entry:
    id: str
    rel_path: str
    line_no: int
    section: str
    key: str
    field: str
    span_index: int
    text: str


def read_text(path: Path) -> str:
    data = path.read_bytes()
    if data.startswith(b"\xff\xfe") or data.startswith(b"\xfe\xff"):
        return data.decode("utf-16")
    return data.decode("utf-8-sig")


def is_probably_text_int(path: Path) -> bool:
    data = path.read_bytes()[:256]
    if data.startswith(b"\xff\xfe") or data.startswith(b"\xfe\xff"):
        return True
    try:
        sample = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return False
    return "[" in sample and "=" in sample


def should_translate(text: str, key: str, field: str) -> bool:
    stripped = text.strip()
    if not stripped:
        return False
    if THAI_RE.search(stripped):
        return False
    if not LETTER_RE.search(stripped):
        return False
    if stripped.startswith("`") and " " not in stripped:
        return False
    if FIELD_SKIP_RE.search(key) or FIELD_SKIP_RE.search(field):
        return False
    if stripped.startswith(("UI_", "L_", "Dis", "Engine.", "DishonoredGame.")):
        return False
    if stripped.startswith("(Name=") and ("Class=" in stripped or "MetaClass=" in stripped):
        return False
    if "_" in stripped and CODELIKE_RE.fullmatch(stripped):
        return False
    return True


def line_body(line: str) -> tuple[str, str]:
    if line.endswith("\r\n"):
        return line[:-2], "\r\n"
    if line.endswith("\n") or line.endswith("\r"):
        return line[:-1], line[-1]
    return line, ""


def find_string_end(value: str, start: int) -> int:
    last_quote = value.rfind('"')
    i = start
    while i < len(value):
        ch = value[i]
        if ch == "\\":
            i += 2
            continue
        if ch == '"':
            j = i + 1
            while j < len(value) and value[j].isspace():
                j += 1
            if j >= len(value) or value[j] in ",)]":
                return i
        i += 1
    return last_quote


def field_name_before(value: str, eq_index: int, default: str) -> str:
    i = eq_index - 1
    while i >= 0 and (value[i].isalnum() or value[i] in "_[]"):
        i -= 1
    name = value[i + 1 : eq_index].strip()
    return name or default


def quoted_whole_value_span(value: str) -> tuple[int, int] | None:
    left = len(value) - len(value.lstrip())
    right = len(value.rstrip())
    if right - left >= 2 and value[left] == '"' and value[right - 1] == '"':
        return left + 1, right - 1
    return None


def extract_spans(line: str) -> list[tuple[str, int, int]]:
    body, _newline = line_body(line)
    stripped = body.lstrip()
    if not body.strip() or stripped.startswith(";") or stripped.startswith("#") or stripped.startswith("["):
        return []
    eq = body.find("=")
    if eq <= 0:
        return []

    key = body[:eq].strip()
    value_start = eq + 1
    value = body[value_start:]

    whole = quoted_whole_value_span(value)
    if whole is not None:
        start, end = whole
        return [(key, value_start + start, value_start + end)]

    spans: list[tuple[str, int, int]] = []
    i = 0
    while i < len(value):
        nested_eq = value.find("=", i)
        if nested_eq == -1:
            break
        j = nested_eq + 1
        while j < len(value) and value[j].isspace():
            j += 1
        if j < len(value) and value[j] == '"':
            end = find_string_end(value, j + 1)
            if end > j:
                field = field_name_before(value, nested_eq, key)
                spans.append((field, value_start + j + 1, value_start + end))
                i = end + 1
                continue
        i = nested_eq + 1

    if spans:
        return spans

    left = value_start + (len(value) - len(value.lstrip()))
    right = value_start + len(value.rstrip())
    if right > left:
        return [(key, left, right)]
    return []


def parse_entries(path: Path, rel_path: str) -> list[Entry]:
    text = read_text(path)
    lines = text.splitlines(keepends=True)
    section = ""
    entries: list[Entry] = []
    for idx, line in enumerate(lines, start=1):
        body, _newline = line_body(line)
        stripped = body.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            section = stripped[1:-1]
            continue
        eq = body.find("=")
        key = body[:eq].strip() if eq > 0 else ""
        span_index = 0
        for field, start, end in extract_spans(line):
            source = body[start:end]
            if should_translate(source, key, field):
                entry_id = f"{rel_path}:{idx}:{span_index}:{field}"
                entries.append(
                    Entry(
                        id=entry_id,
                        rel_path=rel_path,
                        line_no=idx,
                        section=section,
                        key=key,
                        field=field,
                        span_index=span_index,
                        text=source,
                    )
                )
            span_index += 1
    return entries


def collect_files(game_dir: Path, include_engine: bool) -> list[Path]:
    files: list[Path] = []
    source_dirs = GAME_SOURCE_DIRS + (ENGINE_SOURCE_DIRS if include_engine else [])
    for rel_dir in source_dirs:
        src_dir = game_dir / rel_dir
        if not src_dir.exists():
            continue
        for path in sorted(src_dir.iterdir()):
            if path.name.lower() == "dishonorededitor.int":
                continue
            if path.is_file() and path.suffix.lower() == ".int" and is_probably_text_int(path):
                files.append(path)
    return files


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--game-dir", type=Path, default=DEFAULT_GAME_DIR)
    parser.add_argument("--clean", action="store_true", help="remove loc_src before copying")
    parser.add_argument("--include-engine", action="store_true", help="also extract Engine/Localization/INT developer/system strings")
    args = parser.parse_args()

    game_dir = args.game_dir.resolve()
    if not game_dir.exists():
        raise SystemExit(f"Game directory not found: {game_dir}")

    if args.clean and LOC_SRC.exists():
        shutil.rmtree(LOC_SRC)
    LOC_SRC.mkdir(parents=True, exist_ok=True)

    source_files = collect_files(game_dir, args.include_engine)
    all_entries: list[Entry] = []
    manifest_files: list[dict] = []

    for src in source_files:
        rel = src.relative_to(game_dir)
        rel_posix = rel.as_posix()
        dst = LOC_SRC / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
        entries = parse_entries(dst, rel_posix)
        all_entries.extend(entries)
        manifest_files.append(
            {
                "path": rel_posix,
                "bytes": src.stat().st_size,
                "strings": len(entries),
            }
        )

    with STRINGS_PATH.open("w", encoding="utf-8", newline="\n") as f:
        for entry in all_entries:
            f.write(json.dumps(asdict(entry), ensure_ascii=False) + "\n")

    manifest = {
        "game_dir": str(game_dir),
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "file_count": len(source_files),
        "string_count": len(all_entries),
        "files": manifest_files,
    }
    MANIFEST_PATH.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"Copied {len(source_files)} localization files to {LOC_SRC}")
    print(f"Extracted {len(all_entries)} translatable strings to {STRINGS_PATH}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
