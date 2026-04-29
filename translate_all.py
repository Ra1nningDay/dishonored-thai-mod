"""Translate extracted Dishonored strings with Gemini and persist translations.

Run extract_int.py first. Translations are stored in translations.json and can be
used by build_release.py to generate UTF-16 .int files.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import re
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from dotenv import load_dotenv
from tqdm import tqdm

WORK_DIR = Path(__file__).resolve().parent
STRINGS_PATH = WORK_DIR / "strings.jsonl"
GLOSSARY_PATH = WORK_DIR / "glossary.json"
STYLE_PATH = WORK_DIR / "style_prompt.md"
TRANSLATIONS_PATH = WORK_DIR / "translations.json"
STATE_PATH = WORK_DIR / "_translation_state.json"
LOG_PATH = WORK_DIR / "translate.log"

THAI_RE = re.compile(r"[\u0E00-\u0E7F]")
PLACEHOLDER_RE = re.compile(
    r"(`[^`]+`|§C(?:_[A-Z]+)?§|\\n|<br>|<i>|</i>|<b>|</b>|<color=[^>]+>|</color>|\{\d+\}|%\w+%|%[sd]|%\d+%)"
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
    handlers=[
        logging.FileHandler(LOG_PATH, encoding="utf-8"),
        logging.StreamHandler(sys.stdout),
    ],
)
log = logging.getLogger("dishonored-translate")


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


def load_entries(only: str = "") -> list[Entry]:
    if not STRINGS_PATH.exists():
        raise SystemExit(f"{STRINGS_PATH} not found. Run extract_int.py first.")
    entries: list[Entry] = []
    with STRINGS_PATH.open("r", encoding="utf-8") as f:
        for line in f:
            if not line.strip():
                continue
            item = json.loads(line)
            entry = Entry(**item)
            haystack = f"{entry.rel_path} {entry.section} {entry.key} {entry.field}"
            if only and only.lower() not in haystack.lower():
                continue
            entries.append(entry)
    return entries


def load_json(path: Path, default):
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    return default


def save_json(path: Path, data) -> None:
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def build_system_prompt() -> str:
    style = STYLE_PATH.read_text(encoding="utf-8")
    glossary = json.loads(GLOSSARY_PATH.read_text(encoding="utf-8"))
    keep = ", ".join(glossary["keep_english"])
    translations = "\n".join(f'- "{k}" -> "{v}"' for k, v in glossary["translations"].items())
    return (
        style
        + "\n\n## glossary.keep_english\n"
        + keep
        + "\n\n## glossary.translations\n"
        + translations
    )


RESPONSE_SCHEMA = {
    "type": "ARRAY",
    "items": {
        "type": "OBJECT",
        "properties": {
            "id": {"type": "STRING"},
            "translation": {"type": "STRING"},
        },
        "required": ["id", "translation"],
    },
}


def parse_retry_delay(err: Exception) -> Optional[float]:
    msg = str(err)
    match = re.search(r"'retryDelay':\s*'(\d+(?:\.\d+)?)s'", msg)
    if match:
        return float(match.group(1))
    match = re.search(r"retry in (\d+(?:\.\d+)?)s", msg)
    if match:
        return float(match.group(1))
    return None


def call_gemini(client, model: str, system_prompt: str, batch: list[Entry]) -> dict[str, str]:
    from google.genai import types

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

    last_err: Optional[Exception] = None
    for attempt in range(8):
        try:
            response = client.models.generate_content(
                model=model,
                contents=json.dumps(payload, ensure_ascii=False),
                config=types.GenerateContentConfig(
                    system_instruction=system_prompt,
                    response_mime_type="application/json",
                    response_schema=RESPONSE_SCHEMA,
                    temperature=0.25,
                ),
            )
            if not response.text:
                raise RuntimeError("empty response")
            data = json.loads(response.text)
            if not isinstance(data, list):
                raise RuntimeError(f"expected list, got {type(data).__name__}")
            return {item["id"]: item["translation"] for item in data if "id" in item}
        except Exception as err:  # noqa: BLE001
            last_err = err
            server_delay = parse_retry_delay(err)
            wait = server_delay + 2 if server_delay is not None else min(2**attempt, 60)
            log.warning("Gemini call failed (attempt %d): %s; retrying in %.1fs", attempt + 1, str(err)[:200], wait)
            time.sleep(wait)
    raise RuntimeError(f"Gemini failed after 8 attempts: {last_err}")


def validate(entry: Entry, translation: str) -> Optional[str]:
    if not translation or not translation.strip():
        return "empty translation"
    src_placeholders = PLACEHOLDER_RE.findall(entry.text)
    out_placeholders = PLACEHOLDER_RE.findall(translation)
    for placeholder in src_placeholders:
        if placeholder not in out_placeholders:
            return f"missing placeholder {placeholder!r}"
    if '"' in translation and '"' not in entry.text:
        return "introduced double quote"
    return None


def normalize_translation(entry: Entry, translation: str) -> str:
    if "\\n" in entry.text:
        translation = translation.replace("\r\n", "\\n").replace("\n", "\\n")
    return translation


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--only", default="", help="substring filter for file/section/key/field")
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--model", default="gemini-2.5-flash")
    parser.add_argument("--batch-size", type=int, default=40)
    parser.add_argument("--rpm", type=int, default=4)
    parser.add_argument("--concurrency", type=int, default=1)
    parser.add_argument("--retry-failed", action="store_true")
    args = parser.parse_args()

    load_dotenv(WORK_DIR / ".env")
    load_dotenv(WORK_DIR.parent / "source" / ".env")
    api_key = os.environ.get("GEMINI_API_KEY")
    if not api_key and not args.dry_run:
        log.error("GEMINI_API_KEY not set. Put it in dishonored/.env or source/.env.")
        return 2

    translations: dict[str, str] = load_json(TRANSLATIONS_PATH, {})
    state = load_json(STATE_PATH, {"failed": []})
    entries = load_entries(args.only)

    if args.retry_failed:
        failed_ids = {item["id"] for item in state.get("failed", [])}
        entries = [entry for entry in entries if entry.id in failed_ids]
    else:
        entries = [entry for entry in entries if entry.id not in translations]

    if args.limit:
        entries = entries[: args.limit]

    log.info("%d strings pending", len(entries))
    if args.dry_run:
        for entry in entries[:20]:
            log.info("%s => %s", entry.id, entry.text[:160])
        return 0
    if not entries:
        log.info("Nothing to translate")
        return 0

    from google import genai

    client = genai.Client(api_key=api_key)
    system_prompt = build_system_prompt()
    batches = [entries[i : i + args.batch_size] for i in range(0, len(entries), args.batch_size)]
    min_interval = 60.0 / max(args.rpm, 1)
    last_call = [0.0]
    rate_lock = threading.Lock()
    state_lock = threading.Lock()
    pbar = tqdm(total=len(entries), desc="translating", unit="string")

    def worker(batch: list[Entry]):
        with rate_lock:
            elapsed = time.time() - last_call[0]
            if elapsed < min_interval:
                time.sleep(min_interval - elapsed)
            last_call[0] = time.time()
        try:
            return batch, call_gemini(client, args.model, system_prompt, batch), None
        except Exception as err:  # noqa: BLE001
            return batch, None, err

    def apply_result(batch: list[Entry], result: Optional[dict[str, str]], err: Optional[Exception]) -> None:
        with state_lock:
            if err is not None:
                log.error("Hard failure: %s", str(err)[:200])
                for entry in batch:
                    state.setdefault("failed", []).append({"id": entry.id, "reason": f"api: {err}"})
                pbar.update(len(batch))
                save_json(STATE_PATH, state)
                return
            assert result is not None
            for entry in batch:
                translation = result.get(entry.id)
                if translation is None:
                    state.setdefault("failed", []).append({"id": entry.id, "reason": "missing in response"})
                    pbar.update(1)
                    continue
                translation = normalize_translation(entry, translation)
                reason = validate(entry, translation)
                if reason:
                    state.setdefault("failed", []).append(
                        {"id": entry.id, "reason": reason, "source": entry.text, "translation": translation}
                    )
                    pbar.update(1)
                    continue
                translations[entry.id] = translation
                pbar.update(1)
            completed_ids = set(translations)
            state["failed"] = [item for item in state.get("failed", []) if item.get("id") not in completed_ids]
            save_json(TRANSLATIONS_PATH, translations)
            save_json(STATE_PATH, state)

    if args.concurrency <= 1:
        for batch in batches:
            apply_result(*worker(batch))
    else:
        with ThreadPoolExecutor(max_workers=args.concurrency) as executor:
            futures = [executor.submit(worker, batch) for batch in batches]
            for future in as_completed(futures):
                apply_result(*future.result())

    pbar.close()
    log.info("Done. translations=%d failed=%d", len(translations), len(state.get("failed", [])))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
