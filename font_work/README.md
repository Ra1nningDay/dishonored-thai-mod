# Dishonored Thai Font Pipeline

แก้ปัญหา **ตัวอักษรไทยขึ้นเป็นกล่องสี่เหลี่ยม** เพราะฟอนต์ที่เกมใช้ไม่มี glyph ไทย
ฟอนต์เกม Dishonored เก็บใน `DishonoredGame/CookedPCConsole/DisFonts_SF.upk`
ภายในเป็น **Scaleform GFX (.swf รุ่นแก้ของ Adobe)** 2 อัน:

| asset | ชื่อใน UPK | ฟอนต์ปัจจุบัน | ใช้กับ |
|---|---|---|---|
| `asset_00` | `fonts_efigs` | **Emerge BF** | `$TitleFont` (หัวข้อ, menu, HUD ใหญ่) |
| `asset_01` | `gfxfontlib` | **ChaletComprime-CologneEighty** | `$NormalFont` (เนื้อความ, subtitle, ป้าย) |

## เครื่องมือที่ต้องลง

1. **Python 3** (มีอยู่แล้ว) + `lzokay`
   ```powershell
   pip install lzokay
   ```
2. **JPEXS Free Flash Decompiler (FFDec)** — แก้ฟอนต์ใน `.gfx`
   - ดาวน์โหลด: <https://github.com/jindrapetrik/jpexs-decompiler/releases>
   - เลือกตัวที่เป็น `ffdec_*_setup.exe` หรือ `ffdec_*.zip` (portable)

## ขั้นตอน

### 1) เตรียมไฟล์ (decompress + extract)

```powershell
cd D:\prey-thai-mod\dishonored\font_work
python build_thai_font_upk.py prepare
```

จะได้:
- `extracted/asset_00_off0x000004ea_v8.gfx`
- `extracted/asset_01_off0x00019fb6_v8.gfx`

### 2) แก้ฟอนต์ใน FFDec

ทำ 2 ครั้ง (ครั้งละไฟล์):

1. เปิด FFDec → **File → Open** เลือก `extracted/asset_00_*.gfx`
   - ใน FFDec FFDec จะถาม "Open as GFX?" — กด **Yes**
2. ใน tree ด้านซ้ายขยาย **fonts** จะเห็นรายการ Font tag
3. คลิกขวาที่ Font แต่ละตัว → **Replace with TTF**
   - เลือก `D:\Steam\steamapps\common\Prey\Noto_Sans_Thai\static\NotoSansThai_Condensed-Regular.ttf` (หรือน้ำหนักที่เหมาะ)
   - ในหน้าต่าง "Embedded Characters" ใส่ช่วง:
     ```
     U+0020-U+007E   (ASCII)
     U+00A0-U+00FF   (Latin-1 ขยาย — เผื่อชื่อต้นฉบับมีเครื่องหมาย)
     U+0E00-U+0E7F   (Thai)
     ```
   - ติ๊ก "Embed all glyphs in TTF" ก็ได้ ถ้าไม่อยากกรอง range เอง (ขนาดไฟล์จะใหญ่ขึ้น)
4. **File → Save As...** → save ทับเป็นไฟล์เดิม **ใน `edited/` (ไม่ใช่ `extracted/`)**
   - ตั้งชื่อให้ขึ้นต้นว่า `asset_00_*.gfx` เหมือนเดิม
5. ทำซ้ำกับ `asset_01_*.gfx`

หมายเหตุ:
- ถ้า FFDec มีหลายแท็บ "Save All" รวมกันได้ครั้งเดียว
- เลือก **NotoSansThai_Condensed-*** ดีกว่ารุ่นปกติ เพราะตัวอักษร Latin ของ Noto Sans Thai กว้างเกินไปสำหรับ UI ที่ออกแบบมาสำหรับ Emerge BF / Chalet
- ถ้าเกมขึ้นว่ายังเหลี่ยมแม้ใช้ Noto: เปิด `asset_NN_*.gfx` แล้วเช็คว่า Font tag นั้นๆ มี glyph ไทยจริงไหม (ดู Glyph Table ใน FFDec)

### 3) สร้าง UPK ใหม่

```powershell
python build_thai_font_upk.py finish
```

จะได้: `DisFonts_SF.upk.thai` (ขนาดประมาณ 130–200 KB)

### 4) ติดตั้งไปเกม

```powershell
# Backup ของเดิม
copy "D:\Steam\steamapps\common\Dishonored\DishonoredGame\CookedPCConsole\DisFonts_SF.upk" `
     "D:\Steam\steamapps\common\Dishonored\DishonoredGame\CookedPCConsole\DisFonts_SF.upk.bak"

# Copy ของใหม่
copy "DisFonts_SF.upk.thai" `
     "D:\Steam\steamapps\common\Dishonored\DishonoredGame\CookedPCConsole\DisFonts_SF.upk"
```

ถ้าขนาดไฟล์เปลี่ยนจากเดิมมาก อาจต้องอัปเดต `PCConsoleTOC.txt` ด้วย:

```powershell
# ค่า size แทนที่ด้วยขนาดจริงของไฟล์ใหม่
notepad "D:\Steam\steamapps\common\Dishonored\DishonoredGame\PCConsoleTOC.txt"
# แก้บรรทัด: 128889 0 0 ..\DishonoredGame\CookedPCConsole\DisFonts_SF.upk 0
# ให้ตรงกับขนาดไฟล์ใหม่
```

## ไฟล์ในโฟลเดอร์นี้

| ไฟล์ | หน้าที่ |
|---|---|
| `upk_decompress.py` | คลาย LZO chunks ใน UPK ออกมาเป็นไฟล์อ่านง่าย |
| `gfx_extract.py` | สแกนหา GFX magic แล้วแยกออกเป็นไฟล์ `.gfx` ใส่ใน `extracted/` |
| `gfx_inject.py` | สลับ `.gfx` ที่แก้แล้วกลับเข้า UPK พร้อมอัปเดต `RawData` size + export table |
| `upk_compress.py` | บีบ LZO chunks กลับให้เกม load ได้เหมือนต้นฉบับ |
| `build_thai_font_upk.py` | wrapper รวมขั้นตอน |

## ถ้าเกมยังขึ้นกล่อง

อาจมี SWF ฟอนต์อื่นใน `.upk` อื่นๆ ที่ต้องแก้ด้วย เช่น:
- `UI_HUD_SF.upk`
- `UI_PauseMenu_SF.upk`
- `GFxUI.upk`
- `DisFonts_LCZEHUNPOL_SF.upk` / `DisFonts_LRUS_SF.upk` (ถ้าเลือกภาษานั้นๆ)

ขั้นตอนเหมือนกัน — แก้ `extract` script ให้รับชื่อไฟล์อื่น แล้ว run pipeline เดิม
