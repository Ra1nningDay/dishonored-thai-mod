"""Build staged UPK release files from upk_translations.json.

The patcher replaces extracted UE3 FString records and can grow/shrink export
serial data. When Thai cannot fit in the original ASCII string slot, it writes a
UTF-16 FString and updates affected Export.SerialSize/SerialOffset values.
"""

from __future__ import annotations

import argparse
import json
import shutil
import struct
import sys
from dataclasses import dataclass
from collections import defaultdict
from pathlib import Path

from upk_common import (
    DEFAULT_GAME_DIR,
    UPK_STRINGS_PATH,
    UPK_TRANSLATIONS_PATH,
    UPK_WORK_DIR,
    WORK_DIR,
    ensure_uncompressed,
    is_compressed,
    load_json,
    parse_header,
    save_json,
)

RELEASE_DIR = WORK_DIR / "upk_release"
PATCH_REPORT_PATH = WORK_DIR / "upk_patch_report.json"


@dataclass
class ExportRecord:
    index: int
    serial_size: int
    serial_offset: int
    serial_size_off: int


def load_entries(path: Path) -> list[dict]:
    if not path.exists():
        raise SystemExit(f"{path} not found. Run scan_upk_text.py first.")
    rows = []
    with path.open("r", encoding="utf-8") as f:
        for line in f:
            if line.strip():
                rows.append(json.loads(line))
    return rows


def parse_exports(data: bytes) -> list[ExportRecord]:
    header = parse_header(data)
    exports: list[ExportRecord] = []
    q = header.export_offset
    for index in range(header.export_count):
        q += 12  # class, super, package
        q += 8  # object name
        q += 4  # archetype
        q += 8  # object flags
        serial_size_off = q
        serial_size, serial_offset = struct.unpack_from("<ii", data, q)
        q += 8
        q += 4  # export flags
        component_count = struct.unpack_from("<i", data, q)[0]
        q += 4
        if component_count < 0 or component_count > 100000:
            raise ValueError(f"unexpected export component count {component_count} at export {index}")
        q += component_count * 4
        q += 16  # package guid
        q += 4  # package flags
        exports.append(
            ExportRecord(
                index=index,
                serial_size=serial_size,
                serial_offset=serial_offset,
                serial_size_off=serial_size_off,
            )
        )
    return exports


def find_export(exports_by_offset: list[ExportRecord], offset: int) -> ExportRecord | None:
    candidate = None
    for export in exports_by_offset:
        if export.serial_size <= 0:
            continue
        if export.serial_offset > offset:
            break
        candidate = export
    if candidate and candidate.serial_offset <= offset < candidate.serial_offset + candidate.serial_size:
        return candidate
    return None


def encode_fstring_record(entry: dict, translation: str, resize: bool) -> tuple[bytes | None, str | None, str | None]:
    translation = translation.strip()
    encoding = entry["encoding"]
    if encoding == "ascii":
        try:
            raw = translation.encode("latin1")
        except UnicodeEncodeError:
            raw = None
        if raw is not None:
            payload = raw + b"\x00"
            record = struct.pack("<i", len(payload)) + payload
            if resize or len(payload) == entry["byte_length"]:
                return record, "ascii", None
            return None, None, f"byte length changed: {len(payload)} != {entry['byte_length']}"
        if not resize:
            return None, None, "translation is not latin1; resize/unicode patch required"
        raw16 = translation.encode("utf-16-le")
        char_count = len(raw16) // 2 + 1
        return struct.pack("<i", -char_count) + raw16 + b"\x00\x00", "utf-16-le", None
    if encoding == "utf-16-le":
        raw = translation.encode("utf-16-le") + b"\x00\x00"
        record = struct.pack("<i", -(len(raw) // 2)) + raw
        if resize or len(raw) == entry["byte_length"]:
            return record, "utf-16-le", None
        return None, None, f"byte length changed: {len(raw)} != {entry['byte_length']}"
    return None, None, f"unsupported encoding: {encoding}"


def patch_package(data: bytes, package_entries: list[dict], translations: dict, resize: bool) -> tuple[bytes, dict]:
    exports = parse_exports(data)
    exports_by_offset = sorted((e for e in exports if e.serial_size > 0), key=lambda e: e.serial_offset)
    export_by_index = {e.index: e for e in exports}
    patched = bytearray(data)
    deltas_by_export: dict[int, int] = defaultdict(int)
    file_report = {
        "patched": 0,
        "resized": 0,
        "encoding_changed": 0,
        "delta_bytes": 0,
        "skipped": [],
    }

    seen_offsets: set[int] = set()
    for entry in sorted(package_entries, key=lambda item: item["length_offset"], reverse=True):
        if entry["length_offset"] in seen_offsets:
            file_report["skipped"].append({"id": entry["id"], "reason": "duplicate offset"})
            continue
        seen_offsets.add(entry["length_offset"])

        replacement, new_encoding, reason = encode_fstring_record(entry, translations[entry["id"]], resize)
        if reason:
            file_report["skipped"].append({"id": entry["id"], "reason": reason})
            continue
        assert replacement is not None and new_encoding is not None

        export = find_export(exports_by_offset, entry["length_offset"])
        if not export:
            file_report["skipped"].append({"id": entry["id"], "reason": "FString is not inside an export body"})
            continue

        old_start = entry["length_offset"]
        old_end = entry["data_offset"] + entry["byte_length"]
        old_length = struct.unpack_from("<i", patched, old_start)[0]
        if entry["encoding"] == "ascii" and old_length != entry["char_count"]:
            file_report["skipped"].append({"id": entry["id"], "reason": "source length no longer matches entry"})
            continue
        if entry["encoding"] == "utf-16-le" and old_length != -entry["char_count"]:
            file_report["skipped"].append({"id": entry["id"], "reason": "source length no longer matches entry"})
            continue

        old_record_size = old_end - old_start
        delta = len(replacement) - old_record_size
        patched[old_start:old_end] = replacement
        deltas_by_export[export.index] += delta

        file_report["patched"] += 1
        file_report["delta_bytes"] += delta
        if delta:
            file_report["resized"] += 1
        if new_encoding != entry["encoding"]:
            file_report["encoding_changed"] += 1

    for export_index, delta in deltas_by_export.items():
        export = export_by_index[export_index]
        struct.pack_into("<i", patched, export.serial_size_off, export.serial_size + delta)

    pivots = sorted(
        (export_by_index[index].serial_offset, delta)
        for index, delta in deltas_by_export.items()
        if delta
    )
    exports_in_serial_order = sorted(exports_by_offset, key=lambda item: item.serial_offset)
    pivot_index = 0
    running_delta = 0
    for export in exports_in_serial_order:
        while pivot_index < len(pivots) and pivots[pivot_index][0] < export.serial_offset:
            running_delta += pivots[pivot_index][1]
            pivot_index += 1
        if running_delta:
            struct.pack_into("<i", patched, export.serial_size_off + 4, export.serial_offset + running_delta)

    return bytes(patched), file_report


def compress_if_needed(source_path: Path, patched_unc_path: Path, release_path: Path) -> None:
    source_header = parse_header(source_path.read_bytes(), source_path)
    release_path.parent.mkdir(parents=True, exist_ok=True)
    if not is_compressed(source_header):
        shutil.copy2(patched_unc_path, release_path)
        return

    font_work = WORK_DIR / "font_work"
    sys.path.insert(0, str(font_work))
    try:
        from upk_compress import main as compress_upk
    finally:
        try:
            sys.path.remove(str(font_work))
        except ValueError:
            pass
    compress_upk(patched_unc_path, release_path)


def update_toc(game_dir: Path, release_dir: Path) -> bool:
    toc_src = game_dir / "DishonoredGame" / "PCConsoleTOC.txt"
    if not toc_src.exists():
        return False
    toc_text = toc_src.read_text(encoding="utf-8", errors="replace")
    size_by_toc_path: dict[str, int] = {}
    for file_path in (path for path in release_dir.rglob("*") if path.is_file()):
        rel = file_path.relative_to(release_dir).as_posix()
        toc_path = ("../" + rel).replace("/", "\\").lower()
        size_by_toc_path[toc_path] = file_path.stat().st_size

    import re

    pattern = re.compile(r"^(\d+)(\s+\d+\s+\d+\s+)(\.\.[\\/].*?)(\s+\d+)$", re.MULTILINE)

    def repl(match: re.Match[str]) -> str:
        path = match.group(3).replace("/", "\\").lower()
        if path in size_by_toc_path:
            return f"{size_by_toc_path[path]}{match.group(2)}{match.group(3)}{match.group(4)}"
        return match.group(0)

    toc_dst = release_dir / "DishonoredGame" / "PCConsoleTOC.txt"
    toc_dst.parent.mkdir(parents=True, exist_ok=True)
    toc_dst.write_text(pattern.sub(repl, toc_text), encoding="utf-8", newline="")
    return True


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--game-dir", type=Path, default=DEFAULT_GAME_DIR)
    parser.add_argument("--strings", type=Path, default=UPK_STRINGS_PATH)
    parser.add_argument("--translations", type=Path, default=UPK_TRANSLATIONS_PATH)
    parser.add_argument("--release-dir", type=Path, default=RELEASE_DIR)
    parser.add_argument("--report", type=Path, default=PATCH_REPORT_PATH)
    parser.add_argument("--clean", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--update-toc", action="store_true")
    parser.add_argument("--no-resize", action="store_true", help="only patch strings that fit the original FString slot")
    args = parser.parse_args()

    entries = load_entries(args.strings)
    translations = load_json(args.translations, {})
    grouped: dict[str, list[dict]] = defaultdict(list)
    for entry in entries:
        if entry["id"] in translations:
            grouped[entry["source_path"]].append(entry)

    if args.clean and args.release_dir.exists() and not args.dry_run:
        shutil.rmtree(args.release_dir)
    if not args.dry_run:
        args.release_dir.mkdir(parents=True, exist_ok=True)

    report = {
        "packages_considered": len(grouped),
        "patched": 0,
        "resized": 0,
        "encoding_changed": 0,
        "delta_bytes": 0,
        "skipped": 0,
        "missing_translation": len(entries) - sum(1 for entry in entries if entry["id"] in translations),
        "files": [],
    }

    for source_raw, package_entries in grouped.items():
        source_path = Path(source_raw)
        if not source_path.exists():
            report["files"].append({"source": source_raw, "error": "source file missing"})
            report["skipped"] += len(package_entries)
            continue

        unc_path = ensure_uncompressed(source_path)
        data = unc_path.read_bytes()
        try:
            patched_data, file_patch_report = patch_package(
                data=data,
                package_entries=package_entries,
                translations=translations,
                resize=not args.no_resize,
            )
        except Exception as err:  # noqa: BLE001
            report["files"].append({"source": source_raw, "error": str(err)})
            report["skipped"] += len(package_entries)
            continue

        rel_path = package_entries[0]["rel_path"]
        patched_unc_path = UPK_WORK_DIR / "patched_uncompressed" / rel_path
        release_path = args.release_dir / rel_path
        if file_patch_report["patched"] and not args.dry_run:
            patched_unc_path.parent.mkdir(parents=True, exist_ok=True)
            patched_unc_path.write_bytes(patched_data)
            compress_if_needed(source_path, patched_unc_path, release_path)

        report["patched"] += file_patch_report["patched"]
        report["resized"] += file_patch_report["resized"]
        report["encoding_changed"] += file_patch_report["encoding_changed"]
        report["delta_bytes"] += file_patch_report["delta_bytes"]
        report["skipped"] += len(file_patch_report["skipped"])
        report["files"].append(
            {
                "source": source_raw,
                "rel_path": rel_path,
                "patched": file_patch_report["patched"],
                "resized": file_patch_report["resized"],
                "encoding_changed": file_patch_report["encoding_changed"],
                "delta_bytes": file_patch_report["delta_bytes"],
                "skipped": len(file_patch_report["skipped"]),
                "skipped_examples": file_patch_report["skipped"][:20],
                "release_path": str(release_path) if file_patch_report["patched"] else "",
            }
        )

    if args.update_toc and not args.dry_run:
        report["toc_updated"] = update_toc(args.game_dir.resolve(), args.release_dir)
    elif args.update_toc:
        report["toc_updated"] = False

    if not args.dry_run:
        save_json(args.report, report)

    print(f"Packages considered: {report['packages_considered']}")
    print(f"Patched strings: {report['patched']}")
    print(f"Resized strings: {report['resized']}")
    print(f"Encoding changed: {report['encoding_changed']}")
    print(f"Delta bytes: {report['delta_bytes']}")
    print(f"Skipped strings: {report['skipped']}")
    print(f"Missing translations: {report['missing_translation']}")
    if not args.dry_run:
        print(f"Wrote {args.report}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
