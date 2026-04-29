"""Scan Dishonored UPK packages for likely dialogue/subtitle FStrings.

The scanner is conservative: it only extracts length-prefixed FString values
found outside the package header, then classifies them as accepted, uncertain,
or rejected. The default JSONL output contains accepted strings only so it can
be sent to Gemini Batch API without translating asset names and editor metadata.
"""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from dataclasses import asdict
from pathlib import Path

from upk_common import (
    COOKED_REL,
    DEFAULT_GAME_DIR,
    UPK_REPORT_PATH,
    UPK_STRINGS_PATH,
    ensure_uncompressed,
    parse_header,
    rel_for_game_path,
    save_json,
    scan_fstrings,
    write_jsonl,
)

DEFAULT_PATTERNS = ["L_*Audio.upk", "L_*Script*.upk"]


def discover_paths(game_dir: Path, patterns: list[str]) -> list[Path]:
    cooked = game_dir / COOKED_REL
    paths: list[Path] = []
    for pattern in patterns:
        paths.extend(sorted(cooked.glob(pattern)))
    unique: dict[str, Path] = {}
    for path in paths:
        if path.is_file():
            unique[str(path.resolve()).lower()] = path
    return list(unique.values())


def parse_paths(raw_paths: list[str], game_dir: Path, patterns: list[str]) -> list[Path]:
    if raw_paths:
        return [Path(path).resolve() for path in raw_paths]
    return discover_paths(game_dir, patterns)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--game-dir", type=Path, default=DEFAULT_GAME_DIR)
    parser.add_argument("--path", action="append", default=[], help="specific UPK file to scan; can be repeated")
    parser.add_argument("--pattern", action="append", default=[], help="CookedPCConsole glob; defaults to L_*Audio and L_*Script*")
    parser.add_argument("--output", type=Path, default=UPK_STRINGS_PATH)
    parser.add_argument("--report", type=Path, default=UPK_REPORT_PATH)
    parser.add_argument("--include-uncertain", action="store_true", help="also write uncertain strings to JSONL")
    parser.add_argument("--dry-run", action="store_true", help="scan and print summary without writing output files")
    parser.add_argument("--limit-files", type=int, default=0)
    args = parser.parse_args()

    game_dir = args.game_dir.resolve()
    patterns = args.pattern or DEFAULT_PATTERNS
    paths = parse_paths(args.path, game_dir, patterns)
    if args.limit_files:
        paths = paths[: args.limit_files]
    if not paths:
        raise SystemExit("No UPK files found")

    accepted = []
    uncertain = []
    rejected_count = 0
    file_reports = []
    status_counts = Counter()
    reason_counts = Counter()
    by_pattern = defaultdict(Counter)

    for src_path in paths:
        unc_path = ensure_uncompressed(src_path)
        data = unc_path.read_bytes()
        header = parse_header(data, unc_path)
        rel_path = rel_for_game_path(src_path, game_dir)
        entries = scan_fstrings(
            data=data,
            rel_path=rel_path,
            source_path=str(src_path),
            start_offset=header.total_header_size,
        )

        counts = Counter(entry.status for entry in entries)
        status_counts.update(counts)
        reason_counts.update(entry.reason for entry in entries)
        bucket = "audio" if "audio" in src_path.name.lower() else "script"
        by_pattern[bucket].update(counts)

        accepted.extend(entry for entry in entries if entry.status == "accepted")
        uncertain.extend(entry for entry in entries if entry.status == "uncertain")
        rejected_count += counts["rejected"]

        file_reports.append(
            {
                "path": rel_path,
                "source": str(src_path),
                "uncompressed": str(unc_path),
                "bytes": len(data),
                "header": asdict(header),
                "accepted": counts["accepted"],
                "uncertain": counts["uncertain"],
                "rejected": counts["rejected"],
            }
        )

    output_rows = accepted + (uncertain if args.include_uncertain else [])
    report = {
        "file_count": len(paths),
        "strings_written": len(output_rows),
        "accepted": len(accepted),
        "uncertain": len(uncertain),
        "rejected": rejected_count,
        "status_counts": dict(status_counts),
        "reason_counts": dict(reason_counts.most_common(30)),
        "by_package_kind": {key: dict(value) for key, value in by_pattern.items()},
        "output": str(args.output),
        "include_uncertain": args.include_uncertain,
        "files": file_reports,
    }

    print(f"Scanned {len(paths)} UPK files")
    print(f"Accepted: {len(accepted)}")
    print(f"Uncertain: {len(uncertain)}")
    print(f"Rejected: {rejected_count}")
    print(f"Will write: {len(output_rows)}")

    if not args.dry_run:
        write_jsonl(args.output, output_rows)
        save_json(args.report, report)
        print(f"Wrote {args.output}")
        print(f"Wrote {args.report}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
