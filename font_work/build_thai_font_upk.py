"""
End-to-end pipeline: build a Thai-glyph version of DisFonts_SF.upk.

Stages:
  1. decompress  game-shipped DisFonts_SF.upk
  2. extract     the two GFX assets so the user can edit them in JPEXS FFDec
  3. (manual)    user replaces fonts in each .gfx with Noto Sans Thai
                 and saves them as asset_00_*.gfx / asset_01_*.gfx in edited/
  4. inject      patched .gfx blobs back into the uncompressed UPK
  5. compress    re-LZO the package
  6. (optional)  copy it into the game folder via install_release.ps1

Usage examples:
    python build_thai_font_upk.py prepare
        --> stages 1+2 (so you can start editing in FFDec)

    python build_thai_font_upk.py finish
        --> stages 4+5 (after you've placed edited .gfx files in edited/)

    python build_thai_font_upk.py all
        --> 1+2+4+5 (only useful for round-trip testing)
"""
import shutil
import subprocess
import sys
from pathlib import Path

HERE         = Path(__file__).parent.resolve()
GAME_UPK     = Path(r'D:/Steam/steamapps/common/Dishonored/DishonoredGame/CookedPCConsole/DisFonts_SF.upk')
WORK         = HERE
SRC_UPK      = WORK / 'DisFonts_SF.upk'
UNC_UPK      = WORK / 'DisFonts_SF.uncompressed.upk'
EXTRACT_DIR  = WORK / 'extracted'
EDIT_DIR     = WORK / 'edited'
PATCHED_UPK  = WORK / 'DisFonts_SF.patched.uncompressed.upk'
FINAL_UPK    = WORK / 'DisFonts_SF.upk.thai'


def run(*args):
    print(f'\n>>> {" ".join(str(a) for a in args)}')
    res = subprocess.run([sys.executable, *args], cwd=HERE)
    if res.returncode != 0:
        sys.exit(f'subprocess failed: {args}')


def stage_prepare():
    if not SRC_UPK.exists():
        if not GAME_UPK.exists():
            sys.exit(f'Game UPK not found: {GAME_UPK}')
        print(f'Copying {GAME_UPK} -> {SRC_UPK}')
        shutil.copy(GAME_UPK, SRC_UPK)
    run('upk_decompress.py', SRC_UPK.name, UNC_UPK.name)
    run('gfx_extract.py', UNC_UPK.name, EXTRACT_DIR.name)
    EDIT_DIR.mkdir(exist_ok=True)
    print(f'\n=== PREPARE COMPLETE ===')
    print(f'Edit these files in JPEXS FFDec, then save them into:')
    print(f'  {EDIT_DIR}')
    print(f'Files to edit:')
    for p in sorted(EXTRACT_DIR.glob('asset_*.gfx')):
        print(f'  {p}')
    print(f'\nThen run:')
    print(f'  python build_thai_font_upk.py finish')


def stage_finish():
    if not UNC_UPK.exists():
        sys.exit(f'Missing {UNC_UPK}. Run "prepare" first.')
    if not any(EDIT_DIR.glob('asset_*.gfx')):
        # If no edits, fall back to a straight round-trip using extracted files
        print('No files in edited/, using extracted/ for round-trip test.')
        repl = EXTRACT_DIR
    else:
        repl = EDIT_DIR
    run('gfx_inject.py', UNC_UPK.name, repl.name, PATCHED_UPK.name)
    run('upk_compress.py', PATCHED_UPK.name, FINAL_UPK.name)
    print(f'\n=== FINISH COMPLETE ===')
    print(f'Compressed Thai-font UPK: {FINAL_UPK}')
    print(f'Now copy it into the game (script will back up the original):')
    print(f'  copy "{FINAL_UPK}" "{GAME_UPK}"')


def stage_all():
    stage_prepare()
    stage_finish()


if __name__ == '__main__':
    if len(sys.argv) != 2 or sys.argv[1] not in ('prepare', 'finish', 'all'):
        print(__doc__)
        sys.exit(2)
    {'prepare': stage_prepare, 'finish': stage_finish, 'all': stage_all}[sys.argv[1]]()
