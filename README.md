# Dishonored Thai Localization Pipeline

ชุดนี้ทำงานกับไฟล์ localization แบบ UE3 `.int` ของ Dishonored โดยเริ่มจากการแทนภาษาอังกฤษ (`INT`) เหมือนแนวทางที่ใช้กับ Prey

## โครงสร้าง

```text
dishonored/
  extract_int.py       # copy ไฟล์ .int จากเกม และ extract string
  translate_all.py     # แปลด้วย Gemini เป็น translations.json
  translate_batch.py   # แปลชุดใหญ่ด้วย Gemini Batch API
  build_release.py     # สร้างไฟล์ UTF-16 .int สำหรับติดตั้ง
  scan_upk_text.py     # scan subtitle/dialogue candidate จาก .upk
  translate_upk_batch.py # แปลข้อความ .upk ด้วย Gemini Batch API
  build_upk_release.py # สร้าง .upk release แบบ staged patch
  install_release.ps1  # copy release ไปทับเกม พร้อม backup
  glossary.json
  style_prompt.md
```

## ใช้งาน

```powershell
cd D:\prey-thai-mod\dishonored
if (!(Test-Path .env)) { copy .env.example .env }
# แก้ .env แล้วใส่ GEMINI_API_KEY
python extract_int.py --clean
python translate_all.py --dry-run
python translate_all.py --batch-size 40 --rpm 4 --concurrency 1
python build_release.py --clean --update-toc
```

ถ้าจะส่งงานแปลชุดใหญ่แบบ Batch API ซึ่งถูกกว่า standard API 50%:

```powershell
# สร้าง batch request ในเครื่องก่อน ยังไม่เสียเงิน
python translate_batch.py prepare --batch-size 40

# ส่ง batch job จาก run ที่เตรียมไว้
python translate_batch.py submit --run batch_jobs\batch_YYYYMMDD_HHMMSS

# รอจนเสร็จ แล้ว import กลับเข้า translations.json
python translate_batch.py status --run batch_jobs\batch_YYYYMMDD_HHMMSS --wait
python translate_batch.py import --run batch_jobs\batch_YYYYMMDD_HHMMSS
```

หรือทำครบทีเดียว:

```powershell
python translate_batch.py run --batch-size 40 --poll-interval 30 --max-wait 600
```

ทดสอบเฉพาะบางส่วนได้ เช่น:

```powershell
python translate_batch.py prepare --only Subtitles --limit 80
python translate_batch.py run --only Subtitles --limit 80
```

เมื่อตรวจ `dishonored\release` แล้วค่อยติดตั้ง:

```powershell
powershell -ExecutionPolicy Bypass -File .\install_release.ps1
```

## วิธีติดตั้ง

หลัง build เสร็จ ให้ใช้ไฟล์ในโฟลเดอร์ `release/` เป็นตัวติดตั้งหลัก โฟลเดอร์นี้ควรมี path แบบเดียวกับโฟลเดอร์เกม เช่น `DishonoredGame\Localization\INT`, `DishonoredGame\CookedPCConsole`, และ `DishonoredGame\PCConsoleTOC.txt`

### แบบที่ 1: ใช้สคริปต์ติดตั้ง

วิธีนี้แนะนำที่สุด เพราะสคริปต์จะ copy ไฟล์ไปยังโฟลเดอร์เกมให้ถูกตำแหน่ง และ backup ไฟล์เดิมไว้ให้อัตโนมัติ

```powershell
cd D:\dishonored-thai-mod
powershell -ExecutionPolicy Bypass -File .\install_release.ps1
```

ค่าเริ่มต้นของสคริปต์จะติดตั้งไปที่:

```text
D:\Steam\steamapps\common\Dishonored
```

ถ้าเกมอยู่คนละที่ ให้ระบุ `GameDir` เอง:

```powershell
powershell -ExecutionPolicy Bypass -File .\install_release.ps1 -GameDir "E:\Games\Dishonored"
```

### แบบที่ 2: copy เอง

copy ของข้างในโฟลเดอร์นี้:

```text
D:\dishonored-thai-mod\release\
```

ไปทับที่โฟลเดอร์เกม:

```text
D:\Steam\steamapps\common\Dishonored\
```

ตัวอย่าง path หลังวางแล้วต้องเป็นแบบนี้:

```text
D:\Steam\steamapps\common\Dishonored\DishonoredGame\Localization\INT\...
D:\Steam\steamapps\common\Dishonored\DishonoredGame\CookedPCConsole\...
D:\Steam\steamapps\common\Dishonored\DishonoredGame\PCConsoleTOC.txt
```

อย่า copy ทั้งโฟลเดอร์ `release` ไปเป็น `D:\Steam\steamapps\common\Dishonored\release` เพราะเกมจะไม่อ่านไฟล์จาก path นั้น

## UPK subtitle/dialogue phase

ส่วนนี้สำหรับข้อความที่ไม่ได้อยู่ใน `.int` เช่น spoken subtitle, bark, และ dialogue candidate ใน `L_*_Audio.upk` / `L_*_Script*.upk`

```powershell
# ตรวจจำนวนก่อน ยังไม่เสียเงิน และยังไม่สร้าง release
python scan_upk_text.py --dry-run

# scan จริง สร้าง upk_strings.jsonl และ upk_scan_report.json
python scan_upk_text.py

# แปลด้วย Batch API
python translate_upk_batch.py prepare --batch-size 30
python translate_upk_batch.py submit --run upk_batch_jobs\upk_batch_YYYYMMDD_HHMMSS
python translate_upk_batch.py status --run upk_batch_jobs\upk_batch_YYYYMMDD_HHMMSS --wait
python translate_upk_batch.py import --run upk_batch_jobs\upk_batch_YYYYMMDD_HHMMSS

# หรือทำครบทีเดียว
python translate_upk_batch.py run --batch-size 30 --poll-interval 30 --max-wait 1800

# สร้าง staged UPK release
python build_upk_release.py --clean --update-toc
```

ผลลัพธ์หลัก:

- `upk_strings.jsonl` คือรายการข้อความ candidate ที่ควรส่งแปล
- `upk_scan_report.json` คือสรุปจำนวน accepted / uncertain / rejected แยกตามไฟล์
- `upk_translations.json` คือฐานแปลของ UPK แยกจาก `translations.json` ของ `.int`
- `upk_release` คือไฟล์ `.upk` staged สำหรับทดสอบติดตั้งเอง

`translate_upk_batch.py prepare` จะ dedupe ข้อความซ้ำก่อนส่งแปลโดยอัตโนมัติ แล้วตอน import จะกระจายคำแปลกลับให้ทุก offset ที่ใช้ข้อความเดียวกัน เพื่อลดค่าใช้จ่าย Batch API

## หมายเหตุสำคัญ

- ตอนนี้ pipeline ครอบคลุม `DishonoredGame\Localization\INT` เป็นค่าเริ่มต้น เพราะเป็นข้อความเกมที่ผู้เล่นเห็นเป็นหลัก
- ถ้าต้องการดึงข้อความระบบ/engine เพิ่ม ให้รัน `python extract_int.py --clean --include-engine`
- UPK phase แตะเฉพาะ `.upk` ใน `DishonoredGame\CookedPCConsole`; ยังไม่แตะ `.pck` และ `.bik`
- `build_upk_release.py` patch แบบ staged release เท่านั้น ไม่เขียนทับไฟล์เกมจริง โดยข้อความไทยจะถูกเขียนเป็น UTF-16 FString และอัปเดต `Export.SerialSize` / `Export.SerialOffset` ให้รองรับขนาดที่เปลี่ยน
- ถ้าต้องการโหมด conservative แบบเดิม ให้ใช้ `python build_upk_release.py --no-resize`
- `translate_batch.py prepare` ไม่เรียก API ส่วน `submit` และ `run` จะเรียก Gemini Batch API และมีค่าใช้จ่าย
- Batch API เป็น async งานอาจใช้เวลาหลายนาทีถึงหลายชั่วโมง จึงเหมาะกับ subtitle หรือไฟล์ extract ชุดใหญ่
- ฟอนต์ไทยในเกมยังเป็นความเสี่ยงหลัก ถ้าในเกมขึ้นกล่องสี่เหลี่ยมหรือวรรณยุกต์เพี้ยน จะต้องแก้ asset ฟอนต์/UI ต่อเป็นงานแยก
- `build_release.py --update-toc` จะสร้าง `DishonoredGame\PCConsoleTOC.txt` ใน release พร้อมขนาดไฟล์ใหม่ ไม่แก้ไฟล์เกมจริง
