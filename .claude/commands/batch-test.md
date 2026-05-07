Run the CLAUDE.md Required Checks protocol in order:

Step 1 — doctor
```bash
cd /Users/design/OCR && source .venv/bin/activate && python run.py doctor
```

Step 2 — single image test
```bash
cd /Users/design/OCR && source .venv/bin/activate && python run.py single "OCR test image/테스트 이미지/rec10hL23S9MU7sez_1_20260212_132456.jpg"
```

Step 3 — 10 images
```bash
cd /Users/design/OCR && source .venv/bin/activate && python run.py batch --dir "OCR test image/테스트 이미지" --limit 10
```

Step 4 — verify XLSX was written
```bash
ls -lh /Users/design/OCR/output/우체국_정확추출.xlsx
```

Step 5 — test resume (interrupt and re-run)
```bash
cd /Users/design/OCR && source .venv/bin/activate && python run.py resume
```

After each step, report: ✅ passed or ❌ failed with reason. Do not proceed to the next step if the current one fails.
