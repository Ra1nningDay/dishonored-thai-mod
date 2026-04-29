"""
Inject modified .gfx blobs back into a Dishonored uncompressed font UPK.

For each SwfMovie export in the package we:
  - locate the RawData ArrayProperty (FName index of "RawData")
  - swap the GFX bytes in its body
  - patch the GFX header's length field
  - patch the ArrayProperty Size and inner Count
  - update the export's SerialSize and shift subsequent SerialOffsets

Usage:
    python gfx_inject.py base.uncompressed.upk replacements_dir/ output.upk

`replacements_dir` should contain files like asset_00_off0x000004ea_v8.gfx;
the leading "asset_NN" picks which SwfMovie export to overwrite (0 = first,
1 = second, ...) — order matches the manifest from gfx_extract.py.
"""
import re
import struct
import sys
from pathlib import Path


PACKAGE_FILE_TAG = 0x9E2A83C1


def read_fstring(buf, p):
    n = struct.unpack_from('<i', buf, p)[0]; p += 4
    if n == 0: return '', p
    if n > 0:
        s = buf[p:p+n].rstrip(b'\x00').decode('latin1', 'ignore'); p += n
    else:
        s = buf[p:p+(-n)*2].decode('utf-16-le', 'ignore').rstrip('\x00'); p += -n*2
    return s, p


def parse_upk(data):
    p = 0
    sig = struct.unpack_from('<I', data, p)[0]; p += 4
    if sig != PACKAGE_FILE_TAG:
        raise ValueError(f'bad UPK magic {sig:#x}')

    file_ver, lic_ver = struct.unpack_from('<HH', data, p); p += 4
    total_header_size_off = p
    total_header_size      = struct.unpack_from('<I', data, p)[0]; p += 4
    folder, p = read_fstring(data, p)
    pkg_flags_off = p
    pkg_flags = struct.unpack_from('<I', data, p)[0]; p += 4
    name_count, name_off = struct.unpack_from('<II', data, p); p += 8
    exp_count,  exp_off  = struct.unpack_from('<II', data, p); p += 8
    imp_count,  imp_off  = struct.unpack_from('<II', data, p); p += 8

    names = []
    q = name_off
    for _ in range(name_count):
        s, q = read_fstring(data, q)
        q += 8
        names.append(s)

    exports = []
    q = exp_off
    for i in range(exp_count):
        export_record_offset = q
        e_class, e_super, e_pkg = struct.unpack_from('<iii', data, q); q += 12
        name_idx, name_num = struct.unpack_from('<ii', data, q); q += 8
        arch = struct.unpack_from('<i', data, q)[0]; q += 4
        flags_lo, flags_hi = struct.unpack_from('<II', data, q); q += 8
        ser_size_off = q
        ser_size, ser_off2 = struct.unpack_from('<ii', data, q); q += 8
        exp_flags = struct.unpack_from('<I', data, q)[0]; q += 4
        arr_cnt = struct.unpack_from('<i', data, q)[0]; q += 4
        q += arr_cnt * 4
        q += 16
        pkg_flags2 = struct.unpack_from('<I', data, q)[0]; q += 4

        exports.append({
            'index': i,
            'name': names[name_idx] if 0 <= name_idx < len(names) else f'?{name_idx}',
            'class_idx': e_class,
            'serial_size': ser_size,
            'serial_offset': ser_off2,
            'ser_size_off': ser_size_off,   # where SerialSize/SerialOffset live in header
            'record_offset': export_record_offset,
        })

    # Find the SwfMovie name index so we can identify which exports are SwfMovie.
    try:
        swf_name_idx = names.index('SwfMovie')
    except ValueError:
        swf_name_idx = None

    return {
        'data': data,
        'file_ver': file_ver,
        'pkg_flags': pkg_flags,
        'pkg_flags_off': pkg_flags_off,
        'total_header_size': total_header_size,
        'total_header_size_off': total_header_size_off,
        'name_count': name_count,
        'name_off': name_off,
        'exp_count': exp_count,
        'exp_off': exp_off,
        'imp_count': imp_count,
        'imp_off': imp_off,
        'names': names,
        'exports': exports,
        'swf_name_idx': swf_name_idx,
    }


def find_rawdata_in_export(data, names, ser_off, ser_size):
    """Locate the RawData ArrayProperty inside a SwfMovie export.

    Returns a dict with positions of:
        prop_start       — offset of the FName(RawData)
        prop_size_off    — offset of the uint32 Size of the property
        body_start       — offset where the property body begins
        count_off        — offset of the inner uint32 Count (start of body)
        gfx_off          — offset where the GFX bytes begin (= count_off + 4)
        gfx_size         — current GFX byte length (== Count value)
    """
    raw_idx = names.index('RawData')
    arr_idx = names.index('ArrayProperty')
    pattern = struct.pack('<IIII',
                           raw_idx, 0,    # FName(RawData, 0)
                           arr_idx, 0)    # FName(ArrayProperty, 0)
    haystack = data[ser_off:ser_off + ser_size]
    pos = haystack.find(pattern)
    if pos < 0:
        raise RuntimeError('RawData ArrayProperty not found in export')

    prop_start    = ser_off + pos
    prop_size_off = prop_start + 16
    body_start    = prop_size_off + 8
    prop_size     = struct.unpack_from('<I', data, prop_size_off)[0]
    count_off     = body_start
    gfx_off       = count_off + 4
    gfx_size      = struct.unpack_from('<I', data, count_off)[0]

    if data[gfx_off:gfx_off+3] != b'GFX':
        raise RuntimeError(
            f'expected GFX magic at {gfx_off:#x}, got {data[gfx_off:gfx_off+4]!r}')

    return {
        'prop_start': prop_start,
        'prop_size_off': prop_size_off,
        'body_start': body_start,
        'count_off': count_off,
        'gfx_off': gfx_off,
        'gfx_size': gfx_size,
        'prop_size': prop_size,
    }


def inject(base_path, repl_dir, out_path):
    data = bytearray(Path(base_path).read_bytes())
    info = parse_upk(bytes(data))

    # Discover replacement files: asset_NN_*.gfx
    repl_paths = sorted(Path(repl_dir).glob('asset_*_*.gfx'))
    repls = {}
    for p in repl_paths:
        m = re.match(r'asset_(\d+)_', p.name)
        if not m:
            continue
        repls[int(m.group(1))] = p
    if not repls:
        sys.exit(f'No asset_NN_*.gfx in {repl_dir}')

    # Identify SwfMovie exports (in order)
    swf_exports = [e for e in info['exports'] if e['class_idx'] != 0]
    # In this UPK, SwfMovie exports are class_idx for SwfMovie import; the
    # non-zero class_idx of the SwfMovies match. As a heuristic, also filter
    # by exports whose serial body is large enough to hold a GFX.
    swf_exports = [e for e in swf_exports if e['serial_size'] > 100]

    # Order by serial_offset so we can process in-place
    swf_exports.sort(key=lambda e: e['serial_offset'])
    print('SwfMovie exports detected (in serial order):')
    for i, e in enumerate(swf_exports):
        print(f'  asset_{i:02d}: name={e["name"]} ser={e["serial_offset"]:#x} '
              f'size={e["serial_size"]}')

    # Process replacements in REVERSE order so earlier offsets remain valid
    # while we patch later ones.
    deltas = {}
    for i in sorted(repls.keys(), reverse=True):
        if i >= len(swf_exports):
            sys.exit(f'asset_{i} requested but only {len(swf_exports)} '
                     f'SwfMovie exports exist')
        exp = swf_exports[i]
        new_gfx = Path(repls[i]).read_bytes()
        if new_gfx[:3] != b'GFX':
            sys.exit(f'{repls[i]} is not a GFX file (magic mismatch)')

        # Patch the new GFX header's length field
        new_gfx_arr = bytearray(new_gfx)
        struct.pack_into('<I', new_gfx_arr, 4, len(new_gfx_arr))
        new_gfx = bytes(new_gfx_arr)

        old = find_rawdata_in_export(bytes(data), info['names'],
                                     exp['serial_offset'], exp['serial_size'])
        old_size = old['gfx_size']
        new_size = len(new_gfx)
        delta    = new_size - old_size

        # Replace bytes: [old.gfx_off .. old.gfx_off + old_size) -> new_gfx
        data[old['gfx_off']:old['gfx_off'] + old_size] = new_gfx

        # Patch inner Count (= GFX size)
        struct.pack_into('<I', data, old['count_off'], new_size)
        # Patch ArrayProperty Size (= Count + GFX bytes = 4 + new_size)
        struct.pack_into('<I', data, old['prop_size_off'], 4 + new_size)
        # Patch this export's SerialSize
        new_ser_size = exp['serial_size'] + delta
        struct.pack_into('<i', data, exp['ser_size_off'], new_ser_size)

        deltas[i] = delta
        print(f'  asset_{i:02d}: {old_size:,} -> {new_size:,} (delta {delta:+,})')

    # Now shift SerialOffset of every export whose serial_offset is greater
    # than any modified export's start. We compute a cumulative shift.
    # Build a list of (modified_export_serial_offset_before_change, delta)
    pivots = sorted(
        ((swf_exports[i]['serial_offset'], delta) for i, delta in deltas.items()),
        key=lambda t: t[0]
    )
    for e in info['exports']:
        shift = sum(d for piv, d in pivots if e['serial_offset'] > piv)
        if shift:
            new_off = e['serial_offset'] + shift
            struct.pack_into('<i', data, e['ser_size_off'] + 4, new_off)

    Path(out_path).write_bytes(bytes(data))
    print(f'Wrote {out_path}: {len(data):,} bytes')


if __name__ == '__main__':
    if len(sys.argv) != 4:
        print(__doc__)
        sys.exit(2)
    inject(sys.argv[1], sys.argv[2], sys.argv[3])
