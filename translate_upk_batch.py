"""Translate UPK-extracted dialogue strings with Gemini Batch API."""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

from translate_all import PLACEHOLDER_RE, RESPONSE_SCHEMA, build_system_prompt
from upk_common import UPK_STATE_PATH, UPK_STRINGS_PATH, UPK_TRANSLATIONS_PATH, WORK_DIR, load_json, save_json

BATCH_DIR = WORK_DIR / "upk_batch_jobs"
LOG_PATH = WORK_DIR / "translate_upk_batch.log"
MAX_INLINE_BYTES = 18 * 1024 * 1024
COMPLETED_STATES = {
    "JOB_STATE_SUCCEEDED",
    "JOB_STATE_FAILED",
    "JOB_STATE_CANCELLED",
    "JOB_STATE_EXPIRED",
}

log = logging.getLogger("dishonored-upk-translate-batch")
log.setLevel(logging.INFO)
log.handlers.clear()
log.propagate = False
_formatter = logging.Formatter("%(asctime)s %(levelname)s %(message)s")
_file_handler = logging.FileHandler(LOG_PATH, encoding="utf-8")
_file_handler.setFormatter(_formatter)
_stream_handler = logging.StreamHandler(sys.stdout)
_stream_handler.setFormatter(_formatter)
log.addHandler(_file_handler)
log.addHandler(_stream_handler)


def utc_stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")


def load_entries(path: Path, include_uncertain: bool) -> list[dict[str, Any]]:
    if not path.exists():
        raise SystemExit(f"{path} not found. Run scan_upk_text.py first.")
    rows: list[dict[str, Any]] = []
    with path.open("r", encoding="utf-8") as f:
        for line in f:
            if not line.strip():
                continue
            item = json.loads(line)
            if item.get("status") == "accepted" or include_uncertain:
                rows.append(item)
    return rows


def pending_entries(args: argparse.Namespace) -> list[dict[str, Any]]:
    translations = load_json(UPK_TRANSLATIONS_PATH, {})
    state = load_json(UPK_STATE_PATH, {"failed": []})
    entries = load_entries(args.input, args.include_uncertain)
    if args.only:
        needle = args.only.lower()
        entries = [
            entry
            for entry in entries
            if needle in f"{entry.get('rel_path','')} {entry.get('id','')} {entry.get('text','')}".lower()
        ]
    if args.retry_failed:
        failed_ids = {item["id"] for item in state.get("failed", [])}
        entries = [entry for entry in entries if entry["id"] in failed_ids]
    else:
        entries = [entry for entry in entries if entry["id"] not in translations]
    if args.limit:
        entries = entries[: args.limit]
    return entries


def chunked(entries: list[dict[str, Any]], size: int) -> list[list[dict[str, Any]]]:
    return [entries[i : i + size] for i in range(0, len(entries), size)]


def dedupe_entries(entries: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], dict[str, list[str]]]:
    representatives: list[dict[str, Any]] = []
    by_text: dict[str, dict[str, Any]] = {}
    aliases: dict[str, list[str]] = {}

    for entry in entries:
        key = entry["text"].strip()
        representative = by_text.get(key)
        if representative:
            aliases[representative["id"]].append(entry["id"])
            continue
        by_text[key] = entry
        representatives.append(entry)
        aliases[entry["id"]] = [entry["id"]]

    return representatives, aliases


def system_prompt() -> str:
    return (
        build_system_prompt()
        + "\n\n## UPK dialogue mode\n"
        + "These strings were extracted from Dishonored UPK packages. Prefer natural spoken Thai for dialogue, "
        + "combat barks, and subtitle-like lines. Keep proper names and placeholders exactly as instructed."
    )


def request_for_batch(prompt: str, batch: list[dict[str, Any]], temperature: float) -> dict[str, Any]:
    payload = [
        {
            "id": entry["id"],
            "text": entry["text"],
            "context": {
                "file": entry.get("rel_path", ""),
                "offset": entry.get("offset", 0),
                "confidence": entry.get("confidence", 0),
                "reason": entry.get("reason", ""),
            },
        }
        for entry in batch
    ]
    return {
        "contents": [{"role": "user", "parts": [{"text": json.dumps(payload, ensure_ascii=False)}]}],
        "config": {
            "system_instruction": prompt,
            "response_mime_type": "application/json",
            "response_schema": RESPONSE_SCHEMA,
            "temperature": temperature,
        },
    }


def resolve_run(run: str) -> Path:
    if not run:
        raise SystemExit("--run is required")
    path = Path(run)
    if not path.is_absolute():
        path = WORK_DIR / path
    if path.is_file():
        path = path.parent
    if not path.exists():
        raise SystemExit(f"Batch run not found: {path}")
    return path.resolve()


def load_run_state(run_path: Path) -> dict[str, Any]:
    state_path = run_path / "job.json"
    if not state_path.exists():
        raise SystemExit(f"Batch state not found: {state_path}")
    return json.loads(state_path.read_text(encoding="utf-8"))


def save_run_state(run_path: Path, state: dict[str, Any]) -> None:
    state["updated_at"] = datetime.now(timezone.utc).isoformat()
    (run_path / "job.json").write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")


def create_run(args: argparse.Namespace) -> Path:
    source_entries = pending_entries(args)
    if not source_entries:
        raise SystemExit("No pending UPK strings to batch")
    entries, aliases = dedupe_entries(source_entries)

    BATCH_DIR.mkdir(parents=True, exist_ok=True)
    run_path = BATCH_DIR / (args.name or f"upk_batch_{utc_stamp()}")
    run_path.mkdir(parents=True, exist_ok=False)
    chunks = chunked(entries, args.batch_size)
    prompt = system_prompt()
    request_path = run_path / "requests.jsonl"
    chunk_meta = []

    with request_path.open("w", encoding="utf-8", newline="\n") as f:
        for index, batch in enumerate(chunks):
            key = f"chunk-{index + 1:06d}"
            f.write(json.dumps({"key": key, "request": request_for_batch(prompt, batch, args.temperature)}, ensure_ascii=False) + "\n")
            chunk_meta.append({"key": key, "ids": [entry["id"] for entry in batch]})

    state = {
        "created_at": datetime.now(timezone.utc).isoformat(),
        "model": args.model,
        "input": str(args.input),
        "include_uncertain": args.include_uncertain,
        "temperature": args.temperature,
        "batch_size": args.batch_size,
        "source_entry_count": len(source_entries),
        "entry_count": len(entries),
        "deduplicated": True,
        "aliases": aliases,
        "request_count": len(chunks),
        "request_path": str(request_path.relative_to(WORK_DIR)),
        "request_bytes": request_path.stat().st_size,
        "job_name": None,
        "status": "prepared",
        "chunks": chunk_meta,
    }
    save_run_state(run_path, state)
    log.info(
        "Prepared %d unique UPK strings from %d rows in %d requests: %s",
        len(entries),
        len(source_entries),
        len(chunks),
        run_path,
    )
    return run_path


def read_inline_requests(run_path: Path) -> list[dict[str, Any]]:
    state = load_run_state(run_path)
    request_path = WORK_DIR / state["request_path"]
    if request_path.stat().st_size > MAX_INLINE_BYTES:
        raise SystemExit(
            f"Batch request file is {request_path.stat().st_size} bytes, above {MAX_INLINE_BYTES}. "
            "Split with --limit/--only or lower --batch-size."
        )
    with request_path.open("r", encoding="utf-8") as f:
        return [json.loads(line)["request"] for line in f if line.strip()]


def gemini_client():
    load_dotenv(WORK_DIR / ".env")
    load_dotenv(WORK_DIR.parent / "source" / ".env")
    api_key = os.environ.get("GEMINI_API_KEY")
    if not api_key:
        raise SystemExit("GEMINI_API_KEY not set. Put it in dishonored/.env or source/.env.")
    from google import genai

    return genai.Client(api_key=api_key)


def submit_run(args: argparse.Namespace) -> Path:
    run_path = resolve_run(args.run) if getattr(args, "run", "") else create_run(args)
    state = load_run_state(run_path)
    if state.get("job_name") and not getattr(args, "resubmit", False):
        raise SystemExit(f"Run already has a batch job: {state['job_name']} (use --resubmit to create another)")
    client = gemini_client()
    job = client.batches.create(
        model=state["model"],
        src=read_inline_requests(run_path),
        config={"display_name": args.display_name or run_path.name},
    )
    state["job_name"] = job.name
    state["status"] = getattr(getattr(job, "state", None), "name", "submitted")
    state["submitted_at"] = datetime.now(timezone.utc).isoformat()
    save_run_state(run_path, state)
    log.info("Submitted UPK batch job %s for %s", job.name, run_path)
    return run_path


def get_job_state(client, job_name: str):
    job = client.batches.get(name=job_name)
    state_name = getattr(getattr(job, "state", None), "name", None) or str(getattr(job, "state", "unknown"))
    return job, state_name


def status_run(args: argparse.Namespace) -> str | None:
    run_path = resolve_run(args.run)
    state = load_run_state(run_path)
    if not state.get("job_name"):
        raise SystemExit(f"No submitted job for run: {run_path}")
    client = gemini_client()
    started = time.time()
    while True:
        job, state_name = get_job_state(client, state["job_name"])
        state["status"] = state_name
        if getattr(job, "completion_stats", None):
            state["completion_stats"] = job.completion_stats.model_dump(mode="json", exclude_none=True)
        if getattr(job, "error", None):
            state["error"] = str(job.error)
        save_run_state(run_path, state)
        log.info("UPK batch %s status: %s", state["job_name"], state_name)
        if not args.wait or state_name in COMPLETED_STATES:
            return state_name
        if args.max_wait and time.time() - started >= args.max_wait:
            log.info("Stopped waiting after %ds; batch is still %s", args.max_wait, state_name)
            return state_name
        time.sleep(args.poll_interval)


def validate_translation(source: str, translation: str) -> str | None:
    if not translation or not translation.strip():
        return "empty translation"
    for placeholder in PLACEHOLDER_RE.findall(source):
        if placeholder not in PLACEHOLDER_RE.findall(translation):
            return f"missing placeholder {placeholder!r}"
    return None


def parse_response(text: str) -> list[dict[str, str]]:
    data = json.loads(text)
    if not isinstance(data, list):
        raise RuntimeError(f"expected list, got {type(data).__name__}")
    return [item for item in data if isinstance(item, dict) and "id" in item and "translation" in item]


def import_run(args: argparse.Namespace) -> dict[str, int]:
    run_path = resolve_run(args.run)
    state = load_run_state(run_path)
    if not state.get("job_name"):
        raise SystemExit(f"No submitted job for run: {run_path}")
    client = gemini_client()
    job, state_name = get_job_state(client, state["job_name"])
    if state_name != "JOB_STATE_SUCCEEDED":
        raise SystemExit(f"Batch job is not ready: {state_name}")
    if not (job.dest and getattr(job.dest, "inlined_responses", None)):
        raise SystemExit("Expected inline batch responses, but none were found")

    source_entries = {entry["id"]: entry for entry in load_entries(UPK_STRINGS_PATH, True)}
    translations = load_json(UPK_TRANSLATIONS_PATH, {})
    translation_state = load_json(UPK_STATE_PATH, {"failed": []})
    aliases: dict[str, list[str]] = state.get("aliases", {})
    added = 0
    failed = 0

    for index, inline_response in enumerate(job.dest.inlined_responses):
        chunk = state["chunks"][index] if index < len(state.get("chunks", [])) else {"ids": []}
        if getattr(inline_response, "error", None):
            for entry_id in chunk["ids"]:
                for target_id in aliases.get(entry_id, [entry_id]):
                    translation_state.setdefault("failed", []).append({"id": target_id, "reason": str(inline_response.error)})
                    failed += 1
            continue
        if not getattr(inline_response, "response", None):
            for entry_id in chunk["ids"]:
                for target_id in aliases.get(entry_id, [entry_id]):
                    translation_state.setdefault("failed", []).append({"id": target_id, "reason": "missing response"})
                    failed += 1
            continue
        try:
            items = parse_response(inline_response.response.text)
        except Exception as err:  # noqa: BLE001
            for entry_id in chunk["ids"]:
                for target_id in aliases.get(entry_id, [entry_id]):
                    translation_state.setdefault("failed", []).append({"id": target_id, "reason": f"parse: {err}"})
                    failed += 1
            continue

        returned_ids = set()
        for item in items:
            entry_id = item["id"]
            returned_ids.add(entry_id)
            source = source_entries.get(entry_id, {}).get("text", "")
            reason = validate_translation(source, item["translation"])
            if reason:
                for target_id in aliases.get(entry_id, [entry_id]):
                    translation_state.setdefault("failed", []).append(
                        {"id": target_id, "reason": reason, "source": source, "translation": item["translation"]}
                    )
                    failed += 1
                continue
            for target_id in aliases.get(entry_id, [entry_id]):
                translations[target_id] = item["translation"]
                added += 1
        for entry_id in set(chunk["ids"]) - returned_ids:
            for target_id in aliases.get(entry_id, [entry_id]):
                translation_state.setdefault("failed", []).append({"id": target_id, "reason": "missing in response"})
                failed += 1

    completed = set(translations)
    translation_state["failed"] = [item for item in translation_state.get("failed", []) if item.get("id") not in completed]
    save_json(UPK_TRANSLATIONS_PATH, translations)
    save_json(UPK_STATE_PATH, translation_state)
    state["status"] = "imported"
    state["imported_at"] = datetime.now(timezone.utc).isoformat()
    state["import_summary"] = {"added": added, "failed": failed}
    save_run_state(run_path, state)
    log.info("Imported UPK batch results: added=%d failed=%d", added, failed)
    return {"added": added, "failed": failed}


def print_plan(run_path: Path) -> None:
    state = load_run_state(run_path)
    hidden = {"aliases", "chunks"}
    print(json.dumps({key: value for key, value in state.items() if key not in hidden}, ensure_ascii=False, indent=2))


def add_selection_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--input", type=Path, default=UPK_STRINGS_PATH)
    parser.add_argument("--include-uncertain", action="store_true")
    parser.add_argument("--only", default="")
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--retry-failed", action="store_true")
    parser.add_argument("--model", default="gemini-2.5-flash")
    parser.add_argument("--batch-size", type=int, default=40)
    parser.add_argument("--temperature", type=float, default=0.25)
    parser.add_argument("--name", default="")


def main() -> int:
    parser = argparse.ArgumentParser()
    subparsers = parser.add_subparsers(dest="command", required=True)

    prepare_parser = subparsers.add_parser("prepare")
    add_selection_args(prepare_parser)

    submit_parser = subparsers.add_parser("submit")
    add_selection_args(submit_parser)
    submit_parser.add_argument("--run", default="")
    submit_parser.add_argument("--display-name", default="")
    submit_parser.add_argument("--resubmit", action="store_true")

    status_parser = subparsers.add_parser("status")
    status_parser.add_argument("--run", required=True)
    status_parser.add_argument("--wait", action="store_true")
    status_parser.add_argument("--poll-interval", type=int, default=30)
    status_parser.add_argument("--max-wait", type=int, default=0)

    import_parser = subparsers.add_parser("import")
    import_parser.add_argument("--run", required=True)

    run_parser = subparsers.add_parser("run")
    add_selection_args(run_parser)
    run_parser.add_argument("--display-name", default="")
    run_parser.add_argument("--poll-interval", type=int, default=30)
    run_parser.add_argument("--max-wait", type=int, default=0)

    args = parser.parse_args()
    if args.command == "prepare":
        run_path = create_run(args)
        print_plan(run_path)
        return 0
    if args.command == "submit":
        run_path = submit_run(args)
        print_plan(run_path)
        return 0
    if args.command == "status":
        status_run(args)
        return 0
    if args.command == "import":
        import_run(args)
        return 0
    if args.command == "run":
        run_path = submit_run(args)
        state_name = status_run(
            argparse.Namespace(run=str(run_path), wait=True, poll_interval=args.poll_interval, max_wait=args.max_wait)
        )
        if state_name == "JOB_STATE_SUCCEEDED":
            import_run(argparse.Namespace(run=str(run_path)))
            return 0
        if state_name in {"JOB_STATE_FAILED", "JOB_STATE_CANCELLED", "JOB_STATE_EXPIRED"}:
            return 1
        log.info("Batch is still %s; import it later with: python translate_upk_batch.py import --run %s", state_name, run_path)
        return 0
    raise SystemExit(f"Unknown command: {args.command}")


if __name__ == "__main__":
    raise SystemExit(main())
