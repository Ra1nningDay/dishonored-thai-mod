"""Build Thai-glyph version of DisFonts_PC_SF.upk (DLC font UPK).

Mirrors build_thai_font_upk.py but works on the DLC05 font package.
Only the `finish` stage is needed because we already extracted via the
main script earlier (extracted_dlc/).
"""
import shutil
import subprocess
import sys
from pathlib import Path

HERE       = Path(__file__).parent.resolve()
DLC_UPK    = Path(r'D:/Steam/steamapps/common/Dishonored/DishonoredGame/DLC/PCConsole/DLC05/DisFonts_PC_SF.upk')
SRC_UPK    = HERE / 'DisFonts_PC_SF.upk'
UNC_UPK    = HERE / 'DisFonts_PC_SF.uncompressed.upk'
EDIT_DIR   = HERE / 'edited_dlc'
PATCHED    = HERE / 'DisFonts_PC_SF.patched.uncompressed.upk'
FINAL      = HERE / 'DisFonts_PC_SF.upk.thai'


def run(*args):
    print(f'\n>>> {" ".join(str(a) for a in args)}')
    res = subprocess.run([sys.executable, *args], cwd=HERE)
    if res.returncode != 0:
        sys.exit(f'subprocess failed: {args}')


def main():
    if not UNC_UPK.exists():
        sys.exit(f'Missing {UNC_UPK}; run extract step first')
    if not any(EDIT_DIR.glob('asset_*.gfx')):
        sys.exit(f'No edited files in {EDIT_DIR}')

    run('gfx_inject.py', UNC_UPK.name, EDIT_DIR.name, PATCHED.name)
    run('upk_compress.py', PATCHED.name, FINAL.name)
    print(f'\n=== DLC FONT UPK READY ===')
    print(f'{FINAL}')
    print(f'\nNow restore the disabled DLC font and replace it:')
    print(f'  Remove "{DLC_UPK}.disabled" (or any backup name)')
    print(f'  Copy "{FINAL}" -> "{DLC_UPK}"')


if __name__ == '__main__':
    main()
