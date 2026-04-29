"""
Extract Scaleform GFX (modified SWF) blobs from an uncompressed Dishonored
font UPK. The GFX header is exactly 8 bytes:
    'G''F''X' <ver:u8> <total_length:u32 little-endian>
We scan the file for that signature and dump every plausible occurrence.

Usage:
    python gfx_extract.py input.uncompressed.upk out_dir/
"""
import struct
import sys
from pathlib import Path


def find_gfx_blobs(data):
    """Yield (offset, version, declared_length) tuples for each GFX header."""
    idx = 0
    while True:
        pos = data.find(b'GFX', idx)
        if pos < 0:
            return
        if pos + 8 < len(data):
            ver = data[pos + 3]
            ln  = struct.unpack_from('<I', data, pos + 4)[0]
            if 1 <= ver <= 50 and 100 < ln < 50_000_000 and pos + ln <= len(data):
                yield pos, ver, ln
        idx = pos + 1


def main(upk_path, out_dir):
    data = Path(upk_path).read_bytes()
    out  = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)

    blobs = list(find_gfx_blobs(data))
    if not blobs:
        sys.exit('No GFX blobs found. Is the UPK uncompressed?')

    for i, (pos, ver, ln) in enumerate(blobs):
        blob = data[pos:pos + ln]
        path = out / f'asset_{i:02d}_off{pos:#010x}_v{ver}.gfx'
        path.write_bytes(blob)
        print(f'[{i}] off={pos:#x} ver={ver} len={ln:,} -> {path.name}')

    # Persist a manifest for the re-injector
    manifest = out / 'manifest.txt'
    manifest.write_text(
        '\n'.join(
            f'{i}\t{pos}\t{ln}\tasset_{i:02d}_off{pos:#010x}_v{ver}.gfx'
            for i, (pos, ver, ln) in enumerate(blobs)
        ),
        encoding='utf-8',
    )
    print(f'Manifest -> {manifest}')


if __name__ == '__main__':
    if len(sys.argv) != 3:
        print(__doc__)
        sys.exit(2)
    main(sys.argv[1], sys.argv[2])
