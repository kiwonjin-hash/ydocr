Generate a handover report for this OCR pipeline session.

First, run these commands and read the output carefully:

```bash
cd /Users/design/OCR && source .venv/bin/activate && python run.py stats
```

```bash
cd /Users/design/OCR && source .venv/bin/activate && python run.py review
```

Then write a concise handover report covering ALL of these points:

1. **이번 세션에서 한 일** — what was processed or changed this session
2. **현재 진행률** — done / total images, percentage, how many 500-image chunks remain
3. **다음 실행 명령어** — exact command to run next chunk (copy-paste ready):
   ```
   python run.py batch --dir images/우체국 --limit 500
   ```
4. **review_queue 상태** — how many items are waiting for Claude Code judgment
5. **blockers / warnings** — any errors, failures, or things to watch out for

Finally, append the report to CLAUDE_PROGRESS.txt:

```bash
cd /Users/design/OCR && source .venv/bin/activate
FILE=CLAUDE_PROGRESS.txt
DATE=$(date '+%Y-%m-%d %H:%M:%S')
DONE=$(python -c "import modules.db as db; db.init_db(); print(db.count_done())" 2>/dev/null || echo "?")
TOTAL=$(find images/우체국 -type f \( -name "*.jpg" -o -name "*.jpeg" -o -name "*.png" \) 2>/dev/null | wc -l | tr -d ' ')
printf '\n## 인수인계: %s | 완료 %s/%s장\n' "$DATE" "$DONE" "$TOTAL" >> "$FILE"
```

**Important for next Claude Code session:**
- Read CLAUDE_PROGRESS.txt first to see where we left off
- Run `python run.py stats` to confirm current state
- Then run the next chunk: `python run.py batch --dir images/우체국 --limit 500`
- When that finishes, run `/handover` again to hand off
