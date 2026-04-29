"""Scan every CookedPCConsole UPK for embedded GFX with DefineFont tags."""
import struct
import sys
from pathlib import Path
import upk_decompress
import lzokay

GAME_COOKED = Path(r'D:/Steam/steamapps/common/Dishonored/DishonoredGame/CookedPCConsole')


def try_decompress(data: bytes) -> bytes:
    """Decompress whole-package compressed data; return uncompressed bytes
    (or input as-is if not compressed)."""
    info = upk_decompress.parse_header(data)
    if not info['chunks']:
        return data
    cf = info['compression_flags']
    method = ('zlib' if cf & 1 else
              'lzo'  if cf & 2 else
              'lzx'  if cf & 4 else None)
    if not method:
        return data
    body_end = max(uo + us for (uo, us, _, _) in info['chunks'])
    out = bytearray(body_end)
    out[:info['total_header_size']] = data[:info['total_header_size']]
    for (uo, us, co, cs) in info['chunks']:
        chunk = upk_decompress.decompress_chunk(data, co, cs, us, method)
        out[uo:uo+us] = chunk
    return bytes(out)


def find_gfx(data: bytes):
    out = []
    idx = 0
    while True:
        pos = data.find(b'GFX', idx)
        if pos < 0: return out
        if pos + 8 < len(data):
            ver = data[pos + 3]
            ln  = struct.unpack_from('<I', data, pos + 4)[0]
            if 1 <= ver <= 50 and 100 < ln < 50_000_000 and pos + ln <= len(data):
                out.append((pos, ver, ln))
        idx = pos + 1


# Heuristic: a GFX with embedded fonts contains "DefineFont3" tag (code 75)
# Tag header in SWF: short uint16 with type<<6 | length, optionally followed by
# uint32 long length. We'll just look for font name strings as a proxy.
def looks_like_font_swf(gfx_bytes: bytes) -> tuple[bool, list[str]]:
    # Look for any tag whose code looks like a font tag.
    # Font tag codes: DefineFont=10, DefineFont2=48, DefineFont3=75, DefineFont4=91
    # SWF tag header is uint16 = (code<<6) | length, optionally followed by long length
    # We just count those tag codes and also collect any printable strings >= 6 chars
    # that contain common font-name characters
    import re
    has_font_tag = False
    # Quick check: any printable strings ending in common font suffixes
    strings = re.findall(rb'[A-Za-z][A-Za-z0-9 _\-]{4,40}', gfx_bytes)
    candidates = []
    for s in strings:
        st = s.decode('ascii', 'ignore')
        # Heuristic: looks like a font name?
        low = st.lower()
        if any(k in low for k in ('font', 'sans', 'serif', 'bold', 'italic',
                                   'regular', 'medium', 'thin', 'black',
                                   'helvet', 'arial', 'verdana', 'tahoma',
                                   'times', 'comic', 'roboto', 'courier',
                                   'chalet', 'emerge', 'gothic', 'mono',
                                   'oblique', 'narrow', 'condensed')):
            candidates.append(st)
    return (len(candidates) > 0, list(set(candidates))[:5])


def main():
    targets = sorted(GAME_COOKED.glob('*.upk'))
    print(f'Scanning {len(targets)} UPKs...\n')
    hits = []
    for path in targets:
        try:
            raw = path.read_bytes()
            unc = try_decompress(raw)
        except Exception as e:
            continue
        gfxes = find_gfx(unc)
        if not gfxes:
            continue
        font_gfxes = []
        for (pos, ver, ln) in gfxes:
            blob = unc[pos:pos+ln]
            is_font, names = looks_like_font_swf(blob)
            if is_font:
                font_gfxes.append((pos, ln, names))
        if font_gfxes:
            hits.append((path.name, font_gfxes))

    print(f'\n=== UPKs containing GFX with embedded fonts ({len(hits)}) ===')
    for name, fgs in hits:
        print(f'\n{name}:')
        for pos, ln, names in fgs:
            print(f'  GFX @ {pos:#x} size={ln:,} fonts: {names}')


if __name__ == '__main__':
    main()
