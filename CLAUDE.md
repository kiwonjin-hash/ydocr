# CLAUDE.md

## Core Rules

1. Think before coding.
2. Keep it simple.
3. Make surgical changes.
4. Define success criteria and verify.

## Project Rules

- This is an OCR batch pipeline for postal/order images (여의도 금거래소).
- Stability is more important than speed.
- Use local OCR first, Claude only for uncertain cases (review_queue).
- Cache every OCR result. Resume must work after interruption.
- Save every 10 images. Do not duplicate XLSX rows.
- Do not hallucinate missing values.
- Do not change existing folder names, sheet names, or column names unless asked.

## Chunk Workflow (500 images at a time)

This pipeline processes ~6000 images in 500-image chunks across multiple Claude Code sessions.

**Start of each session:**
1. Read `CLAUDE_PROGRESS.txt` to see where we left off
2. Run `python run.py stats` to confirm current state
3. Run next chunk: `python run.py batch --dir images/우체국 --limit 500`
4. When complete, announce "✅ 완료" and run `/handover`

**The `--limit 500` flag** skips already-done images automatically. Each run processes exactly 500 *new* images.

**When all images are done:** `stats` will show "모든 이미지 처리 완료". Review the XLSX output file.

## Required Checks (first-time setup / after code changes)

Before running the full batch, verify in this order:

1. `python run.py doctor` — env + deps + paths + OCR smoke test
2. `python run.py single <path>` — test 1 image end-to-end
3. `python run.py batch --dir images/우체국 --limit 10` — test 10 images
4. Verify XLSX exists: `ls -lh output/우체국_정확추출.xlsx`
5. `python run.py resume` — test resume capability
6. Then run production chunks.

## Commands

```bash
source .venv/bin/activate

python run.py doctor                              # env + deps + paths check
python run.py single <path>                       # test 1 image
python run.py batch --dir images/우체국 --limit 500  # process next 500 images
python run.py stats                               # progress + DB state
python run.py resume                              # retry failed/interrupted jobs
python run.py review                              # list items needing judgment
python run.py watch                               # real-time folder watch
```

## Review Queue Workflow

When `stats` shows `review_queue: N건`:
1. Run `python run.py review` to list the items
2. Open `runtime/review_queue/{md5}.json` to read OCR text + reason
3. Open the image to inspect visually
4. Create `runtime/review_queue/{md5}_result.json` with your judgment:
   ```json
   {
     "note": "판단 근거",
     "fields": {"name": "홍길동", "tracking": "1234567890123"},
     "is_real_duplicate": false
   }
   ```
5. Re-run `python run.py resume` to apply the judgment

## Stack

- OCR: PaddleOCR 3.x (primary) → RapidOCR (fallback)
- State: SQLite (`database/ocr_jobs.sqlite`)
- Output: `output/우체국_정확추출.xlsx`
- Claude: judgment only — never raw image, always OCR text JSON
- Python: 3.13 (PaddleOCR incompatible with 3.14+)

## Installation (see SETUP.md for full guide)

```bash
python3.13 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python run.py doctor
```
