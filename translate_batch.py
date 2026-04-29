"""Translate extracted Dishonored strings with Gemini Batch API.

The normal translate_all.py path is still useful for small interactive runs and
retrying a few failed strings. This script is for large non-urgent jobs: it
chunks pending strings, submits one Gemini Batch job, then imports the finished
responses back into translations.json.
"""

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

from translate_all import (
    RESPONSE_SCHEMA,
    STATE_PATH,
    TRANSLATIONS_PATH,
    WORK_DIR,
    Entry,
    build_system_prompt,
    load_entries,
    load_json,
    normalize_translation,
    save_json,
    validate,
)

BATCH_DIR = WORK_DIR / "batch_jobs"
LOG_PATH = WORK_DIR / "translate_batch.log"
MAX_INLINE_BYTES = 18 * 1024 * 1024
COMPLETED_STATES = {
    "JOB_STATE_SUCCEEDED",
    "JOB_STATE_FAILED",
    "JOB_STATE_CANCELLED",
    "JOB_STATE_EXPIRED",
}

log = logging.getLogger("dishonored-translate-batch")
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


def resolve_run(run: str | None) -> Path:
    if not run:
        raise SystemExit("--run is required")
    run_path = Path(run)
    if not run_path.is_absolute():
        run_path = WORK_DIR / run_path
    if run_path.is_file():
        run_path = run_path.parent
    if not run_path.exists():
        raise SystemExit(f"Batch run not found: {run_path}")
    return run_path.resolve()


def load_run_state(run_path: Path) -> dict[str, Any]:
    state_path = run_path / "job.json"
    if not state_path.exists():
        raise SystemExit(f"Batch job state not found: {state_path}")
    return json.loads(state_path.read_text(encoding="utf-8"))


def save_run_state(run_path: Path, state: dict[str, Any]) -> None:
    state["updated_at"] = datetime.now(timezone.utc).isoformat()
    (run_path / "job.json").write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")


def chunked(entries: list[Entry], size: int) -> list[list[Entry]]:
    return [entries[i : i + size] for i in range(0, len(entries), size)]


def pending_entries(only: str, limit: int, retry_failed: bool) -> list[Entry]:
    translations: dict[str, str] = load_json(TRANSLATIONS_PATH, {})
    state = load_json(STATE_PATH, {"failed": []})
    entries = load_entries(only)

    if retry_failed:
        failed_ids = {item["id"] for item in state.get("failed", [])}
        entries = [entry for entry in entries if entry.id in failed_ids]
    else:
        entries = [entry for entry in entries if entry.id not in translations]

    if limit:
        entries = entries[:limit]
    return entries


def request_for_batch(system_prompt: str, batch: list[Entry], temperature: float) -> dict[str, Any]:
    payload = [
        {
            "id": entry.id,
            "text": entry.text,
            "context": {
                "file": entry.rel_path,
                "section": entry.section,
                "key": entry.key,
                "field": entry.field,
            },
        }
        for entry in batch
    ]
    return {
        "contents": [
            {
                "role": "user",
                "parts": [{"text": json.dumps(payload, ensure_ascii=False)}],
            }
        ],
        "config": {
            "system_instruction": system_prompt,
            "response_mime_type": "application/json",
            "response_schema": RESPONSE_SCHEMA,
            "temperature": temperature,
        },
    }


def write_requests(
    run_path: Path,
    entries: list[Entry],
    batch_size: int,
    model: str,
    only: str,
    retry_failed: bool,
    temperature: float,
) -> dict[str, Any]:
    run_path.mkdir(parents=True, exist_ok=False)
    system_prompt = build_system_prompt()
    chunks = chunked(entries, batch_size)
    request_path = run_path / "requests.jsonl"
    chunk_meta: list[dict[str, Any]] = []

    with request_path.open("w", encoding="utf-8", newline="\n") as f:
        for index, batch in enumerate(chunks):
            key = f"chunk-{index + 1:06d}"
            request = request_for_batch(system_prompt, batch, temperature)
            f.write(json.dumps({"key": key, "request": request}, ensure_ascii=False) + "\n")
            chunk_meta.append({"key": key, "ids": [entry.id for entry in batch]})

    state = {
        "created_at": datetime.now(timezone.utc).isoformat(),
        "mode": "inline",
        "model": model,
        "only": only,
        "retry_failed": retry_failed,
        "temperature": temperature,
        "batch_size": batch_size,
        "entry_count": len(entries),
        "request_count": len(chunks),
        "request_path": str(request_path.relative_to(WORK_DIR)),
        "request_bytes": request_path.stat().st_size,
        "job_name": None,
        "status": "prepared",
        "chunks": chunk_meta,
    }
    save_run_state(run_path, state)
    return state


def create_run(args: argparse.Namespace) -> Path:
    entries = pending_entries(args.only, args.limit, args.retry_failed)
    if not entries:
        raise SystemExit("No pending strings to batch")

    BATCH_DIR.mkdir(parents=True, exist_ok=True)
    run_name = args.name or f"batch_{utc_stamp()}"
    run_path = BATCH_DIR / run_name
    state = write_requests(
        run_path=run_path,
        entries=entries,
        batch_size=args.batch_size,
        model=args.model,
        only=args.only,
        retry_failed=args.retry_failed,
        temperature=args.temperature,
    )
    log.info(
        "Prepared %d strings in %d requests: %s",
        state["entry_count"],
        state["request_count"],
        run_path,
    )
    return run_path


def read_inline_requests(run_path: Path) -> list[dict[str, Any]]:
    state = load_run_state(run_path)
    request_path = WORK_DIR / state["request_path"]
    if request_path.stat().st_size > MAX_INLINE_BYTES:
        raise SystemExit(
            f"Batch request file is {request_path.stat().st_size} bytes, above the inline safety limit "
            f"({MAX_INLINE_BYTES}). Split it with --limit/--only or lower --batch-size."
        )

    requests: list[dict[str, Any]] = []
    with request_path.open("r", encoding="utf-8") as f:
        for line in f:
            if line.strip():
                requests.append(json.loads(line)["request"])
    return requests


def gemini_client():
    load_dotenv(WORK_DIR / ".env")
    load_dotenv(WORK_DIR.parent / "source" / ".env")
    api_key = os.environ.get("GEMINI_API_KEY")
    if not api_key:
        raise SystemExit("GEMINI_API_KEY not set. Put it in dishonored/.env or source/.env.")

    from google import genai

    return genai.Client(api_key=api_key)


def submit_run(args: argparse.Namespace) -> Path:
    run_arg = getattr(args, "run", "")
    run_path = resolve_run(run_arg) if run_arg else create_run(args)
    state = load_run_state(run_path)
    if state.get("job_name") and not getattr(args, "resubmit", False):
        raise SystemExit(f"Run already has a batch job: {state['job_name']} (use --resubmit to create another)")

    requests = read_inline_requests(run_path)
    client = gemini_client()
    job = client.batches.create(
        model=state["model"],
        src=requests,
        config={"display_name": args.display_name or run_path.name},
    )

    state["job_name"] = job.name
    state["status"] = getattr(getattr(job, "state", None), "name", "submitted")
    state["submitted_at"] = datetime.now(timezone.utc).isoformat()
    save_run_state(run_path, state)
    log.info("Submitted batch job %s for %s", job.name, run_path)
    return run_path


def get_job_state(client, job_name: str):
    job = client.batches.get(name=job_name)
    state_name = getattr(getattr(job, "state", None), "name", None) or str(getattr(job, "state", "unknown"))
    return job, state_name


def status_run(args: argparse.Namespace) -> str | None:
    run_path = resolve_run(args.run)
    state = load_run_state(run_path)
    job_name = state.get("job_name")
    if not job_name:
        raise SystemExit(f"No submitted job for run: {run_path}")

    client = gemini_client()
    started = time.time()
    while True:
        job, state_name = get_job_state(client, job_name)
        state["status"] = state_name
        if getattr(job, "completion_stats", None):
            stats = job.completion_stats
            state["completion_stats"] = stats.model_dump(mode="json", exclude_none=True)
        if getattr(job, "error", None):
            state["error"] = str(job.error)
        save_run_state(run_path, state)
        log.info("Batch %s status: %s", job_name, state_name)
        if not args.wait or state_name in COMPLETED_STATES:
            return state_name
        max_wait = getattr(args, "max_wait", 0)
        if max_wait and time.time() - started >= max_wait:
            log.info("Stopped waiting after %ds; batch is still %s", max_wait, state_name)
            return state_name
        time.sleep(args.poll_interval)


def parse_response_items(text: str) -> list[dict[str, str]]:
    data = json.loads(text)
    if not isinstance(data, list):
        raise RuntimeError(f"expected list, got {type(data).__name__}")
    return [item for item in data if isinstance(item, dict) and "id" in item and "translation" in item]


def response_text_from_jsonl_item(item: dict[str, Any]) -> tuple[str | None, str | None, str | None]:
    key = item.get("key")
    if item.get("error"):
        return key, None, json.dumps(item["error"], ensure_ascii=False)
    response = item.get("response")
    if not response:
        return key, None, "missing response"
    try:
        parts = response["candidates"][0]["content"]["parts"]
        text = "".join(part.get("text", "") for part in parts)
    except (KeyError, IndexError, TypeError) as err:
        return key, None, f"unexpected response shape: {err}"
    return key, text, None


def collect_job_responses(client, run_path: Path, state: dict[str, Any]) -> list[tuple[str, str | None, str | None]]:
    job_name = state.get("job_name")
    if not job_name:
        raise SystemExit(f"No submitted job for run: {run_path}")
    job, state_name = get_job_state(client, job_name)
    if state_name != "JOB_STATE_SUCCEEDED":
        raise SystemExit(f"Batch job is not ready: {state_name}")

    responses: list[tuple[str, str | None, str | None]] = []
    if job.dest and getattr(job.dest, "inlined_responses", None):
        for index, inline_response in enumerate(job.dest.inlined_responses):
            key = state["chunks"][index]["key"] if index < len(state["chunks"]) else f"chunk-{index + 1:06d}"
            if getattr(inline_response, "response", None):
                responses.append((key, inline_response.response.text, None))
            elif getattr(inline_response, "error", None):
                responses.append((key, None, str(inline_response.error)))
            else:
                responses.append((key, None, "missing inline response"))
        return responses

    if job.dest and getattr(job.dest, "file_name", None):
        result_bytes = client.files.download(file=job.dest.file_name)
        result_path = run_path / "responses.jsonl"
        result_path.write_bytes(result_bytes)
        for line in result_bytes.decode("utf-8").splitlines():
            if not line.strip():
                continue
            responses.append(response_text_from_jsonl_item(json.loads(line)))
        state["responses_path"] = str(result_path.relative_to(WORK_DIR))
        return responses

    raise SystemExit("Batch job succeeded but no inline or file responses were found")


def entries_by_id() -> dict[str, Entry]:
    return {entry.id: entry for entry in load_entries("")}


def import_responses(run_path: Path, responses: list[tuple[str, str | None, str | None]], state: dict[str, Any]) -> dict[str, int]:
    translations: dict[str, str] = load_json(TRANSLATIONS_PATH, {})
    translation_state = load_json(STATE_PATH, {"failed": []})
    entry_lookup = entries_by_id()
    chunk_lookup = {chunk["key"]: set(chunk["ids"]) for chunk in state.get("chunks", [])}

    added = 0
    failed = 0
    seen_ids: set[str] = set()

    for key, text, err in responses:
        chunk_ids = chunk_lookup.get(key or "", set())
        if err:
            failed += len(chunk_ids) or 1
            for entry_id in chunk_ids:
                translation_state.setdefault("failed", []).append({"id": entry_id, "reason": f"batch: {err}"})
            continue

        assert text is not None
        try:
            items = parse_response_items(text)
        except Exception as parse_err:  # noqa: BLE001
            failed += len(chunk_ids) or 1
            for entry_id in chunk_ids:
                translation_state.setdefault("failed", []).append(
                    {"id": entry_id, "reason": f"batch parse: {parse_err}"}
                )
            continue

        returned_ids = set()
        for item in items:
            entry_id = item["id"]
            returned_ids.add(entry_id)
            entry = entry_lookup.get(entry_id)
            if not entry:
                failed += 1
                translation_state.setdefault("failed", []).append({"id": entry_id, "reason": "unknown batch id"})
                continue
            translation = normalize_translation(entry, item["translation"])
            reason = validate(entry, translation)
            if reason:
                failed += 1
                translation_state.setdefault("failed", []).append(
                    {"id": entry_id, "reason": reason, "source": entry.text, "translation": translation}
                )
                continue
            translations[entry_id] = translation
            seen_ids.add(entry_id)
            added += 1

        missing_ids = chunk_ids - returned_ids
        failed += len(missing_ids)
        for entry_id in missing_ids:
            translation_state.setdefault("failed", []).append({"id": entry_id, "reason": "missing in batch response"})

    completed_ids = set(translations)
    translation_state["failed"] = [item for item in translation_state.get("failed", []) if item.get("id") not in completed_ids]
    save_json(TRANSLATIONS_PATH, translations)
    save_json(STATE_PATH, translation_state)

    state["status"] = "imported"
    state["imported_at"] = datetime.now(timezone.utc).isoformat()
    state["import_summary"] = {"added": added, "failed": failed, "seen_ids": len(seen_ids)}
    save_run_state(run_path, state)
    return {"added": added, "failed": failed, "seen_ids": len(seen_ids)}


def import_run(args: argparse.Namespace) -> dict[str, int]:
    run_path = resolve_run(args.run)
    state = load_run_state(run_path)
    client = gemini_client()
    responses = collect_job_responses(client, run_path, state)
    summary = import_responses(run_path, responses, state)
    log.info("Imported batch results: added=%d failed=%d", summary["added"], summary["failed"])
    return summary


def print_plan(run_path: Path) -> None:
    state = load_run_state(run_path)
    print(json.dumps({k: v for k, v in state.items() if k != "chunks"}, ensure_ascii=False, indent=2))


def main() -> int:
    parser = argparse.ArgumentParser()
    subparsers = parser.add_subparsers(dest="command", required=True)

    def add_selection_args(p: argparse.ArgumentParser) -> None:
        p.add_argument("--only", default="", help="substring filter for file/section/key/field")
        p.add_argument("--limit", type=int, default=0)
        p.add_argument("--retry-failed", action="store_true")
        p.add_argument("--model", default="gemini-2.5-flash")
        p.add_argument("--batch-size", type=int, default=40)
        p.add_argument("--temperature", type=float, default=0.25)
        p.add_argument("--name", default="", help="batch_jobs subdirectory name")

    prepare_parser = subparsers.add_parser("prepare", help="write a local batch request set without API calls")
    add_selection_args(prepare_parser)

    submit_parser = subparsers.add_parser("submit", help="submit a prepared or newly-created batch job")
    add_selection_args(submit_parser)
    submit_parser.add_argument("--run", default="", help="existing batch_jobs path to submit")
    submit_parser.add_argument("--display-name", default="")
    submit_parser.add_argument("--resubmit", action="store_true")

    status_parser = subparsers.add_parser("status", help="poll a submitted batch job")
    status_parser.add_argument("--run", required=True)
    status_parser.add_argument("--wait", action="store_true")
    status_parser.add_argument("--poll-interval", type=int, default=30)
    status_parser.add_argument("--max-wait", type=int, default=0, help="maximum seconds to wait; 0 means unlimited")

    import_parser = subparsers.add_parser("import", help="import a succeeded batch job into translations.json")
    import_parser.add_argument("--run", required=True)

    run_parser = subparsers.add_parser("run", help="prepare, submit, wait, and import in one command")
    add_selection_args(run_parser)
    run_parser.add_argument("--display-name", default="")
    run_parser.add_argument("--poll-interval", type=int, default=30)
    run_parser.add_argument("--max-wait", type=int, default=0, help="maximum seconds to wait; 0 means unlimited")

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
        status_args = argparse.Namespace(
            run=str(run_path),
            wait=True,
            poll_interval=args.poll_interval,
            max_wait=args.max_wait,
        )
        state_name = status_run(status_args)
        if state_name == "JOB_STATE_SUCCEEDED":
            import_args = argparse.Namespace(run=str(run_path))
            import_run(import_args)
            return 0
        if state_name in {"JOB_STATE_FAILED", "JOB_STATE_CANCELLED", "JOB_STATE_EXPIRED"}:
            return 1
        log.info("Batch is still %s; import it later with: python translate_batch.py import --run %s", state_name, run_path)
        return 0
    raise SystemExit(f"Unknown command: {args.command}")


if __name__ == "__main__":
    raise SystemExit(main())
