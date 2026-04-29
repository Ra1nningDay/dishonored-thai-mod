"""Shared helpers for Dishonored UE3 UPK text extraction.

This module intentionally implements only the low-level pieces that are stable
enough for the current pipeline: header inspection, optional whole-package
decompression through the existing font_work helper, and length-prefixed FString
candidate handling.
"""

from __future__ import annotations

import json
import re
import shutil
import struct
import sys
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Iterable

WORK_DIR = Path(__file__).resolve().parent
DEFAULT_GAME_DIR = Path(r"D:\Steam\steamapps\common\Dishonored")
COOKED_REL = Path("DishonoredGame/CookedPCConsole")
UPK_WORK_DIR = WORK_DIR / "upk_work"
UPK_STRINGS_PATH = WORK_DIR / "upk_strings.jsonl"
UPK_REPORT_PATH = WORK_DIR / "upk_scan_report.json"
UPK_TRANSLATIONS_PATH = WORK_DIR / "upk_translations.json"
UPK_STATE_PATH = WORK_DIR / "_upk_translation_state.json"

PACKAGE_FILE_TAG = 0x9E2A83C1
COMPRESSION_FLAG_MASK = 0x02000000

ASCII_FSTRING_RE = re.compile(rb"[\x20-\x7e]{3,}\x00")
LETTER_RE = re.compile(r"[A-Za-z]")
THAI_RE = re.compile(r"[\u0E00-\u0E7F]")
CODELIKE_RE = re.compile(r"^[A-Za-z0-9_./:\\\-]+$")
I_WORD_RE = re.compile(r"\bI\b")
DIALOG_WORD_RE = re.compile(
    r"\b(I'm|I've|I'll|you|you're|you've|your|we|we're|they|he|she|my|me|us|"
    r"Corvo|Emily|Empress|Lord|Regent|Outsider|Daud|Delilah)\b",
    re.IGNORECASE,
)
ENGLISH_WORD_RE = re.compile(
    r"\b(the|this|that|there|where|what|when|why|how|and|but|not|nothing|"
    r"everything|someone|something|seems|order|after|all|come|back|with|"
    r"for|from|into|about|have|has|had|were|would|could|should|"
    r"damn|yes|please|help|stop|wait|look|listen|sir|lady|lord)\b",
    re.IGNORECASE,
)
SENTENCE_PUNCT_RE = re.compile(r"[.!?]")
METADATA_TEXT_RE = re.compile(
    r"\b(NPC|player|patrolling|alert|remark|noticing|detected|audio|solo|"
    r"suspicion|generic|generic lines?|medium distance|low alert|high alert|OVERSEER ONLY|"
    r"final blow|dies in pain|attacking someone|about to shoot|warns nearby ally|"
    r"guard tells|spread out|enemy audio|high chaos scenes|low chaos scenes|"
    r"mutters to himself|makes his way|secret room|generic reactions|"
    r"ideally|a little delay|delay before|set regent enemy|coinvo)\b",
    re.IGNORECASE,
)
FOREIGN_ACCENT_RE = re.compile(r"[\u00A1\u00BF\u00C0-\u017F]")
FOREIGN_TEXT_RE = re.compile(
    r"\b("
    r"ich|nicht|bitte|gesehen|gibt|haben|machen|mutter|heiratest|"
    r"mal sehen|was gesehen|was gibt|was soll|was haben|was machen|was zum|"
    r"vous|votre|paierez|encore|pour|por favor|siento|debo|madre|seras|esto|"
    r"per favore|favore|non(?!-)|devo|mamma|ancora|basta|fermo|secondo|"
    r"bardzo|zmieszany|zdezorientowany|gdzie|jestem|nem|tudom|kerem|"
    r"saputo|aiuteranno|chiederai|stai|lo siento|no lo|corvo per|"
    r"lo|las|los|les|il|du|tu"
    r")\b",
    re.IGNORECASE,
)
WORD_RE = re.compile(r"[A-Za-z]+(?:'[A-Za-z]+)?")
PROPER_TOKEN_SET = set(
    "burrows campbell corvo daud delilah dunwall emily empress hiram jessamine "
    "martin outsider pendleton piero regent samuel sokolov slackjaw".split()
)
ENGLISH_TOKEN_SET = set(
    """
    a about again all allowed am ammo an and another any anyone are area around as
    assassin at away back bad be because been before being better bit bleed boil
    boyle bring but by can cannot care carry case check citizens come coming
    could cut damn did didn't do don't down drink duty else everything feel find
    for from get go going good guards guy had has have he he's help her here him
    his how i if in into is it it's journal kill killed know last leave leaving
    let's like listen look lord man me men more move must my need new no not
    nothing now of off oh okay on one order our out over party please promotion
    public rats reason reported required right river rounds see seen seems she
    sir someone something sorry spirit stand stop supposed take that that's the
    their them there they they're thing this though to tonight too treated tries
    type under us void wait want was water we we're what whatever when where
    wherever whiskey who why will with won't work would write wrong yes you
    you'll you're you've your
    """.split()
)
FOREIGN_TOKEN_SET = set(
    """
    abajo acqua aiuteranno allez alles ancora aqui arrogante attento avez bagne
    bardzo basta bien buona chaque chiederai chiunque comme contrarier croyons
    debo devo dire dites dove du duele enfants encore eres est este esto fait
    faire faites ferai fermo fini fortuna garde gesehen gibt hagan hecho hier
    hijos ho hozta ici ich il isten itt je jour ki la las le legyek les lo ma
    madre mal maschera mondani mondja nak ne nem nicht nichts non nos nous ott
    parli parle parmi pas payer peux por porte pour pourquoi presque quand que
    quelque rendben revoir risque robe ruhig saputo sar secondo sera seras
    siento soir soll souvenez stai szeretne tan tes ti togliti tout tu tuez uram
    valamit van vais vie vite votre vous zdezorientowany zmieszany
    """.split()
)

REJECT_TEXT_RE = re.compile(
    r"(LOCALIZATION MISSING|LOC MISSING|^None$|^True$|^False$|^NULL$|"
    r"Package|Texture|Material|Anim|SkeletalMesh|StaticMesh|SoundCue|Bank_|"
    r"DisTweaks_|Kismet|Interp|Matinee|SeqAct_|SeqVar_|SeqEvent_)",
    re.IGNORECASE,
)
NON_ENGLISH_CONTEXT_RE = re.compile(r"(LOCALIZATION MISSING|LOC MISSING|TION MISSING|OC MISSING)", re.IGNORECASE)


@dataclass
class UpkHeader:
    path: str
    file_ver: int
    license_ver: int
    total_header_size: int
    package_flags: int
    name_count: int
    name_offset: int
    export_count: int
    export_offset: int
    import_count: int
    import_offset: int
    compression_flags: int
    chunk_count: int


@dataclass
class UpkString:
    id: str
    rel_path: str
    source_path: str
    offset: int
    length_offset: int
    data_offset: int
    byte_length: int
    char_count: int
    encoding: str
    text: str
    status: str
    confidence: int
    reason: str
    context: str


def read_fstring(buf: bytes, p: int) -> tuple[str, int]:
    n = struct.unpack_from("<i", buf, p)[0]
    p += 4
    if n == 0:
        return "", p
    if n > 0:
        s = buf[p : p + n].rstrip(b"\x00").decode("latin1", "ignore")
        p += n
        return s, p
    s = buf[p : p + (-n) * 2].decode("utf-16-le", "ignore").rstrip("\x00")
    p += -n * 2
    return s, p


def parse_header(data: bytes, path: Path | str = "") -> UpkHeader:
    p = 0
    sig = struct.unpack_from("<I", data, p)[0]
    p += 4
    if sig != PACKAGE_FILE_TAG:
        raise ValueError(f"Bad UPK magic: {sig:#x}")

    file_ver, license_ver = struct.unpack_from("<HH", data, p)
    p += 4
    total_header_size = struct.unpack_from("<I", data, p)[0]
    p += 4
    _folder, p = read_fstring(data, p)
    package_flags = struct.unpack_from("<I", data, p)[0]
    p += 4
    name_count, name_offset = struct.unpack_from("<II", data, p)
    p += 8
    export_count, export_offset = struct.unpack_from("<II", data, p)
    p += 8
    import_count, import_offset = struct.unpack_from("<II", data, p)
    p += 8
    p += 4  # depends offset
    if file_ver >= 415:
        p += 12
    if file_ver >= 584:
        p += 4
    p += 16  # guid
    gen_count = struct.unpack_from("<I", data, p)[0]
    p += 4 + gen_count * 12
    p += 8  # engine/cooker versions
    compression_flags = struct.unpack_from("<I", data, p)[0]
    p += 4
    chunk_count = struct.unpack_from("<I", data, p)[0]

    return UpkHeader(
        path=str(path),
        file_ver=file_ver,
        license_ver=license_ver,
        total_header_size=total_header_size,
        package_flags=package_flags,
        name_count=name_count,
        name_offset=name_offset,
        export_count=export_count,
        export_offset=export_offset,
        import_count=import_count,
        import_offset=import_offset,
        compression_flags=compression_flags,
        chunk_count=chunk_count,
    )


def is_compressed(header: UpkHeader) -> bool:
    return bool(header.package_flags & COMPRESSION_FLAG_MASK) or header.chunk_count > 0


def rel_for_game_path(path: Path, game_dir: Path) -> str:
    try:
        return path.resolve().relative_to(game_dir.resolve()).as_posix()
    except ValueError:
        try:
            return path.resolve().relative_to(WORK_DIR.resolve()).as_posix()
        except ValueError:
            return path.name


def ensure_uncompressed(path: Path, work_dir: Path = UPK_WORK_DIR) -> Path:
    data = path.read_bytes()
    header = parse_header(data, path)
    if not is_compressed(header):
        return path

    out_dir = work_dir / "decompressed"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / f"{path.stem}.unc.upk"
    if out_path.exists() and out_path.stat().st_mtime >= path.stat().st_mtime:
        return out_path

    font_work = WORK_DIR / "font_work"
    sys.path.insert(0, str(font_work))
    try:
        from upk_decompress import decompress_upk
    finally:
        try:
            sys.path.remove(str(font_work))
        except ValueError:
            pass
    decompress_upk(path, out_path)
    return out_path


def copy_or_decompress(path: Path, out_path: Path) -> Path:
    src = ensure_uncompressed(path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    if src.resolve() != out_path.resolve():
        shutil.copy2(src, out_path)
    return out_path


def classify_text(text: str) -> tuple[str, int, str]:
    stripped = text.strip()
    if not stripped:
        return "rejected", 0, "empty"
    if THAI_RE.search(stripped):
        return "rejected", 0, "already Thai"
    if not LETTER_RE.search(stripped):
        return "rejected", 0, "no latin letters"
    if REJECT_TEXT_RE.search(stripped):
        return "rejected", 0, "technical/localization placeholder"
    if CODELIKE_RE.fullmatch(stripped) and ("_" in stripped or "/" in stripped or "." in stripped):
        return "rejected", 0, "code-like identifier"
    if len(stripped) < 8:
        return "rejected", 1, "too short"

    score = 0
    if FOREIGN_ACCENT_RE.search(stripped) or FOREIGN_TEXT_RE.search(stripped):
        return "rejected", 1, "non-English or unsupported locale"

    word_keys = [word.lower().strip("'") for word in WORD_RE.findall(stripped)]
    english_tokens = sum(1 for word in word_keys if word in ENGLISH_TOKEN_SET or word in PROPER_TOKEN_SET)
    foreign_tokens = sum(1 for word in word_keys if word in FOREIGN_TOKEN_SET)
    if foreign_tokens and foreign_tokens >= english_tokens:
        return "rejected", 1, "non-English or unsupported locale"
    if len(word_keys) >= 5 and english_tokens < 2:
        return "rejected", 1, "non-English or unsupported locale"
    if len(word_keys) >= 8 and english_tokens / max(len(word_keys), 1) < 0.22:
        return "rejected", 1, "non-English or unsupported locale"

    english_hit = bool(I_WORD_RE.search(stripped) or DIALOG_WORD_RE.search(stripped) or ENGLISH_WORD_RE.search(stripped))
    if not english_hit:
        return "rejected", 1, "non-English or unsupported locale"

    if " " in stripped:
        score += 2
    if SENTENCE_PUNCT_RE.search(stripped):
        score += 2
    if I_WORD_RE.search(stripped) or DIALOG_WORD_RE.search(stripped):
        score += 3
    if any(ch in stripped for ch in ["'", ",", ";", ":"]):
        score += 1
    if stripped[0].isupper() and any(ch.islower() for ch in stripped):
        score += 1
    metadata_like = stripped.startswith(("NPC ", "Player ", "Designer ", "Debug ")) or bool(METADATA_TEXT_RE.search(stripped))
    if metadata_like:
        score -= 3
    if len(stripped) > 180:
        score -= 1

    if metadata_like:
        return "uncertain", score, "metadata-like English"
    if score >= 5:
        return "accepted", score, "dialog-like sentence"
    if score >= 3:
        return "uncertain", score, "sentence-like"
    return "rejected", score, "not dialogue-like"


def scan_fstrings(data: bytes, rel_path: str, source_path: str, start_offset: int) -> list[UpkString]:
    entries: list[UpkString] = []
    seen_offsets: set[int] = set()

    for match in ASCII_FSTRING_RE.finditer(data, start_offset):
        data_offset = match.start()
        length_offset = data_offset - 4
        if length_offset < start_offset:
            continue
        byte_length = len(match.group())
        try:
            stored_len = struct.unpack_from("<i", data, length_offset)[0]
        except struct.error:
            continue
        if stored_len != byte_length:
            continue
        if byte_length > 4096:
            continue
        raw = match.group()[:-1]
        try:
            text = raw.decode("latin1")
        except UnicodeDecodeError:
            continue
        if data_offset in seen_offsets:
            continue
        seen_offsets.add(data_offset)
        status, confidence, reason = classify_text(text)
        context = data[max(start_offset, data_offset - 160) : data_offset].decode("latin1", "ignore")
        if status != "rejected" and NON_ENGLISH_CONTEXT_RE.search(context):
            status = "rejected"
            confidence = min(confidence, 1)
            reason = "non-English locale slot"
        entry_id = f"{rel_path}:{length_offset:x}:ascii"
        entries.append(
            UpkString(
                id=entry_id,
                rel_path=rel_path,
                source_path=source_path,
                offset=length_offset,
                length_offset=length_offset,
                data_offset=data_offset,
                byte_length=byte_length,
                char_count=byte_length,
                encoding="ascii",
                text=text,
                status=status,
                confidence=confidence,
                reason=reason,
                context=context[-120:],
            )
        )

    return entries


def write_jsonl(path: Path, rows: Iterable[object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as f:
        for row in rows:
            if hasattr(row, "__dataclass_fields__"):
                item = asdict(row)
            else:
                item = row
            f.write(json.dumps(item, ensure_ascii=False) + "\n")


def load_json(path: Path, default):
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    return default


def save_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
