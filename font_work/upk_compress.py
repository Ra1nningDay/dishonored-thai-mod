"""
LZO-recompress an uncompressed Dishonored UPK back into the chunked
PKG_StoreCompressed format that the original game ships.

Usage:
    python upk_compress.py uncompressed.upk compressed.upk
"""
import struct
import sys
from pathlib import Path

import lzokay

PACKAGE_FILE_TAG       = 0x9E2A83C1
COMPRESSION_FLAG_MASK  = 0x02000000
COMPRESS_LZO           = 0x02
BLOCK_SIZE             = 0x20000  # 128 KiB; UE3 default


def find_header_offsets(data):
    """Walk just enough header to find the offsets of fields we patch."""
    p = 0
    p += 4                                          # sig
    file_ver, lic_ver = struct.unpack_from('<HH', data, p); p += 4
    p += 4                                          # total_header_size
    n = struct.unpack_from('<i', data, p)[0]; p += 4
    if n > 0:   p += n
    elif n < 0: p += -n*2
    pkg_flags_off   = p; p += 4
    name_count_off  = p
    p += 8 + 8 + 8 + 4                              # name/exp/imp/depends
    if file_ver >= 415:
        p += 12
    if file_ver >= 584:
        p += 4
    p += 16
    gen_count = struct.unpack_from('<I', data, p)[0]; p += 4
    p += gen_count * 12
    p += 8
    comp_flags_off  = p; p += 4
    chunk_count_off = p; p += 4
    return {
        'file_ver': file_ver,
        'pkg_flags_off': pkg_flags_off,
        'name_count_off': name_count_off,           # name_count then name_off
        'comp_flags_off': comp_flags_off,
        'chunk_count_off': chunk_count_off,
        'chunks_array_start': chunk_count_off + 4,
    }


def compress_body_lzo(body):
    out = bytearray()
    sub_blocks = []
    for off in range(0, len(body), BLOCK_SIZE):
        raw  = body[off:off + BLOCK_SIZE]
        comp = lzokay.compress(raw)
        sub_blocks.append((comp, len(raw)))
    return sub_blocks


def main(in_path, out_path):
    src = Path(in_path).read_bytes()
    info = find_header_offsets(src)

    pkg_flags = struct.unpack_from('<I', src, info['pkg_flags_off'])[0]
    if pkg_flags & COMPRESSION_FLAG_MASK:
        sys.exit('Input UPK already has the COMPRESSED flag set.')

    name_off = struct.unpack_from('<I', src, info['name_count_off'] + 4)[0]

    chunks_array_start = info['chunks_array_start']
    if name_off < chunks_array_start:
        sys.exit(f'name_off {name_off:#x} < chunks_array_start {chunks_array_start:#x}')

    # Layout of the uncompressed file we operate on:
    #   [0 .. chunks_array_start)         early header (no chunks array)
    #   [chunks_array_start .. name_off)  post-header tail
    #   [name_off .. end)                 actual tables + export data (the body)
    body  = src[name_off:]
    tail  = src[chunks_array_start:name_off]
    body_uncomp_size = len(body)

    # Compress body
    sub_blocks     = compress_body_lzo(body)
    sum_compressed = sum(len(c) for c, _ in sub_blocks)

    # Build chunk: header + sub-block table + sub-block data
    chunk = bytearray()
    chunk += struct.pack('<IIII',
                         PACKAGE_FILE_TAG, BLOCK_SIZE,
                         sum_compressed, body_uncomp_size)
    for comp, raw_size in sub_blocks:
        chunk += struct.pack('<II', len(comp), raw_size)
    for comp, _ in sub_blocks:
        chunk += comp

    # Build new file:
    new = bytearray(src[:chunks_array_start])
    struct.pack_into('<I', new, info['pkg_flags_off'], pkg_flags | COMPRESSION_FLAG_MASK)
    struct.pack_into('<I', new, info['comp_flags_off'], COMPRESS_LZO)
    struct.pack_into('<I', new, info['chunk_count_off'], 1)

    chunk_desc_off = len(new)
    new += b'\x00' * 16          # placeholder chunk descriptor

    new += tail                  # post-header tail bytes

    chunk_compressed_offset = len(new)
    new += chunk

    # Fill chunk descriptor
    struct.pack_into('<IIII', new, chunk_desc_off,
                     name_off,                    # UncompressedOffset
                     body_uncomp_size,             # UncompressedSize
                     chunk_compressed_offset,      # CompressedOffset
                     len(chunk))                   # CompressedSize

    Path(out_path).write_bytes(bytes(new))
    print(f'  body uncompressed size : {body_uncomp_size:,}')
    print(f'  chunk total bytes      : {len(chunk):,}')
    print(f'  output file size       : {len(new):,}')


if __name__ == '__main__':
    if len(sys.argv) != 3:
        print(__doc__)
        sys.exit(2)
    main(sys.argv[1], sys.argv[2])
