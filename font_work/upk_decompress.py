"""
UE3 whole-package decompressor.

Reads a compressed .upk (PackageFlags & 0x02000000) and writes an
uncompressed equivalent. Handles zlib-compressed chunks (UE3's standard
ChunkedCompression format used by Dishonored cooked PC packages).

Usage:
    python upk_decompress.py input.upk output.upk
"""
import struct
import sys
import zlib
from pathlib import Path

try:
    import lzokay
    HAVE_LZO = True
except ImportError:
    HAVE_LZO = False

PACKAGE_FILE_TAG       = 0x9E2A83C1
COMPRESSION_FLAG_MASK  = 0x02000000  # PKG_StoreCompressed
COMPRESS_ZLIB          = 0x01
COMPRESS_LZO           = 0x02
COMPRESS_LZX           = 0x04


def read_fstring(buf, p):
    n = struct.unpack_from('<i', buf, p)[0]; p += 4
    if n == 0:
        return '', p
    if n > 0:
        s = buf[p:p+n].rstrip(b'\x00').decode('latin1', 'ignore')
        p += n
    else:
        s = buf[p:p+(-n)*2].decode('utf-16-le', 'ignore').rstrip('\x00')
        p += -n * 2
    return s, p


def parse_header(data):
    """Parse just enough header to find the compressed-chunks table."""
    p = 0
    sig = struct.unpack_from('<I', data, p)[0]; p += 4
    if sig != PACKAGE_FILE_TAG:
        raise ValueError(f'Bad UPK magic: {sig:#x}')

    file_ver, license_ver = struct.unpack_from('<HH', data, p); p += 4
    total_header_size      = struct.unpack_from('<I', data, p)[0]; p += 4

    folder, p = read_fstring(data, p)

    package_flags = struct.unpack_from('<I', data, p)[0]; p += 4

    name_count,  name_offset  = struct.unpack_from('<II', data, p); p += 8
    export_count, export_offset = struct.unpack_from('<II', data, p); p += 8
    import_count, import_offset = struct.unpack_from('<II', data, p); p += 8
    depends_offset = struct.unpack_from('<I', data, p)[0]; p += 4

    # v801 (Dishonored) extras
    if file_ver >= 415:
        # ImportExportGuidsOffset, ImportGuidsCount, ExportGuidsCount
        p += 12
    if file_ver >= 584:
        thumbnail_table_offset = struct.unpack_from('<I', data, p)[0]; p += 4

    # GUID (16 bytes)
    p += 16

    # Generations array
    gen_count = struct.unpack_from('<I', data, p)[0]; p += 4
    # Each gen: ExportCount, NameCount, NetObjectCount (3 * uint32)
    p += gen_count * 12

    # EngineVersion + CookerVersion
    p += 8

    # CompressionFlags
    compression_flags = struct.unpack_from('<I', data, p)[0]; p += 4

    # CompressedChunks: array of FCompressedChunk
    chunk_count = struct.unpack_from('<I', data, p)[0]; p += 4
    chunks = []
    for _ in range(chunk_count):
        u_off, u_size, c_off, c_size = struct.unpack_from('<IIII', data, p); p += 16
        chunks.append((u_off, u_size, c_off, c_size))

    return {
        'file_ver': file_ver,
        'license_ver': license_ver,
        'package_flags': package_flags,
        'compression_flags': compression_flags,
        'total_header_size': total_header_size,
        'chunks': chunks,
        'header_table_end': p,  # where chunks table ended
    }


def _decompress_block(comp, us, method):
    if method == 'zlib':
        return zlib.decompress(comp)
    if method == 'lzo':
        if not HAVE_LZO:
            raise RuntimeError('LZO compression detected but lzokay not installed.\n'
                               '  pip install lzokay')
        return lzokay.decompress(comp, us)
    raise ValueError(f'Unsupported method: {method}')


def decompress_chunk(data, c_off, c_size, expected_uncompressed, method):
    """Decompress one FCompressedChunk."""
    p = c_off
    magic, block_size, sum_c, sum_u = struct.unpack_from('<IIII', data, p); p += 16
    if magic != PACKAGE_FILE_TAG:
        raise ValueError(f'Bad chunk magic at {c_off:#x}: {magic:#x}')

    num_blocks = (sum_u + block_size - 1) // block_size

    blocks = []
    for _ in range(num_blocks):
        cs, us = struct.unpack_from('<II', data, p); p += 8
        blocks.append((cs, us))

    out = bytearray()
    for cs, us in blocks:
        comp = data[p:p+cs]
        p += cs
        try:
            dec = _decompress_block(comp, us, method)
        except Exception as e:
            raise ValueError(f'{method} decompress failed: {e}')
        if len(dec) != us:
            raise ValueError(f'sub-block size mismatch: got {len(dec)}, expected {us}')
        out.extend(dec)

    if len(out) != expected_uncompressed:
        raise ValueError(f'chunk uncompressed size mismatch: got {len(out)} '
                         f'expected {expected_uncompressed}')
    return bytes(out)


def decompress_upk(in_path, out_path):
    data = Path(in_path).read_bytes()
    info = parse_header(data)

    print(f'File version : {info["file_ver"]} / lic {info["license_ver"]}')
    print(f'PackageFlags : {info["package_flags"]:#010x}')
    print(f'  compressed : {bool(info["package_flags"] & COMPRESSION_FLAG_MASK)}')
    cf = info['compression_flags']
    if cf & COMPRESS_ZLIB:    method = 'zlib'
    elif cf & COMPRESS_LZO:   method = 'lzo'
    elif cf & COMPRESS_LZX:   method = 'lzx'
    else:                      method = 'unknown'
    print(f'CompressionFlags : {cf:#010x} ({method})')
    print(f'Compressed chunks: {len(info["chunks"])}')
    for i, (uo, us, co, cs) in enumerate(info['chunks']):
        print(f'  [{i}] u_off={uo:#x} u_size={us} c_off={co:#x} c_size={cs}')

    if not info['chunks']:
        print('Package has no compressed chunks; copying as-is.')
        Path(out_path).write_bytes(data)
        return

    # Re-walk the header to find the offsets of fields we need to patch
    # and the absolute end of the chunks table.
    p = 0
    p += 4  # sig
    p += 4  # file/lic ver
    p += 4  # total_header_size
    n = struct.unpack_from('<i', data, p)[0]; p += 4
    if n > 0:   p += n
    elif n < 0: p += -n*2
    pkg_flags_off = p; p += 4
    p += 8 + 8 + 8 + 4  # name/exp/imp/depends
    if info['file_ver'] >= 415:
        p += 12
    if info['file_ver'] >= 584:
        p += 4
    p += 16  # guid
    gen_count = struct.unpack_from('<I', data, p)[0]; p += 4
    p += gen_count * 12
    p += 8                           # engine ver, cooker ver
    comp_flags_off = p; p += 4
    chunk_count_off = p; p += 4
    chunks_table_end = chunk_count_off + 4  # we'll truncate the chunks array

    # The chunks array in the compressed file occupies
    # [chunks_table_end .. chunks_table_end + chunk_count*16). After it comes
    # the rest of the header (PackageSource, AdditionalPackagesToCook, etc.).
    # We need to drop the chunks array but preserve the trailing header bytes.
    compressed_chunks_end = chunks_table_end + len(info['chunks']) * 16
    # Rest-of-header lives between compressed_chunks_end and the first chunk's
    # uncompressed offset (since the original uncompressed file had nothing
    # between header-tail and the body).
    first_uoff = min(uo for (uo, _, _, _) in info['chunks'])
    header_tail = data[compressed_chunks_end:compressed_chunks_end + (first_uoff - chunks_table_end)]

    new_header = bytearray(data[:chunks_table_end]) + bytearray(header_tail)
    struct.pack_into('<I', new_header, pkg_flags_off,
                     info['package_flags'] & ~COMPRESSION_FLAG_MASK)
    struct.pack_into('<I', new_header, comp_flags_off, 0)
    struct.pack_into('<I', new_header, chunk_count_off, 0)

    # The uncompressed-file layout has the new header sitting at offset 0,
    # then chunk data placed at each chunk's UncompressedOffset.
    # The first chunk's u_off should equal the new header length (or it's
    # adjusted by the difference; we verify below).
    body_end = max(uo + us for (uo, us, _, _) in info['chunks'])
    out = bytearray(body_end)
    out[:len(new_header)] = new_header

    # Sanity: the first chunk should start exactly at new_header end, otherwise
    # the engine's stored offsets reference a different layout.
    first_uoff = min(uo for (uo, _, _, _) in info['chunks'])
    if first_uoff != len(new_header):
        # Pad with zeros if there's a small gap, otherwise fail loudly
        if first_uoff > len(new_header):
            print(f'Note: first chunk u_off={first_uoff:#x} > new header end '
                  f'{len(new_header):#x} — padding {first_uoff - len(new_header)} bytes')
        else:
            raise RuntimeError(f'first chunk u_off={first_uoff:#x} < new header '
                               f'end {len(new_header):#x} — header overlaps body')

    for (uo, us, co, cs) in info['chunks']:
        chunk_bytes = decompress_chunk(data, co, cs, us, method)
        out[uo:uo+us] = chunk_bytes

    Path(out_path).write_bytes(bytes(out))
    print(f'Wrote {out_path}: {len(out):,} bytes')


if __name__ == '__main__':
    if len(sys.argv) != 3:
        print(__doc__)
        sys.exit(2)
    decompress_upk(sys.argv[1], sys.argv[2])
