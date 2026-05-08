"""
Entry point.

Commands:
  python run.py doctor          # env + deps + paths 점검
  python run.py batch           # INPUT_DIR 전체 배치 처리
  python run.py watch           # 실시간 폴더 감시
  python run.py single <path>   # 이미지 1개 처리
  python run.py stats           # DB + 캐시 통계
  python run.py resume          # 미완료 건 이어서 처리
  python run.py review          # review_queue 목록 출력
"""
import argparse
import json
import signal
import sys
import time
from pathlib import Path

from modules.logger import configure_logging, get_logger
import modules.db as db
from config import INPUT_DIR, XLSX_PATH, REVIEW_DIR, FAILED_DIR, DB_PATH

log = get_logger(__name__)


def cmd_doctor(_args):
    """Pre-flight check: deps, paths, API keys, OCR smoke test."""
    import importlib
    ok = True

    REQUIRED = [
        "paddleocr", "rapidocr_onnxruntime", "prefect", "pandera",
        "structlog", "openpyxl", "imagehash", "rapidfuzz",
        "watchdog", "tenacity",
    ]
    print("\n── 패키지 ──────────────────────────────")
    for pkg in REQUIRED:
        try:
            importlib.import_module(pkg)
            print(f"  ✅ {pkg}")
        except ImportError:
            print(f"  ❌ {pkg}  ← pip install {pkg}")
            ok = False

    from config import (INPUT_DIR, OUTPUT_DIR, SUSPICIOUS_DIR,
                        RUNTIME_DIR, DB_PATH)
    print("\n── 경로 ────────────────────────────────")
    paths = {
        "INPUT_DIR":      INPUT_DIR,
        "OUTPUT_DIR":     OUTPUT_DIR,
        "SUSPICIOUS_DIR": SUSPICIOUS_DIR,
        "RUNTIME_DIR":    RUNTIME_DIR,
        "DB_PATH.parent": DB_PATH.parent,
    }
    for name, p in paths.items():
        exists = p.exists()
        print(f"  {'✅' if exists else '❌'} {name}: {p}")
        if not exists:
            ok = False

    print("\n── OCR 스모크 테스트 ───────────────────")
    import os
    test_images = list(Path(".").rglob("*.jpg"))[:1] + list(INPUT_DIR.rglob("*.jpg"))[:1]
    if test_images:
        img = test_images[0]
        try:
            from modules.thumbnail import make_thumbnail
            from modules.ocr_engine import run_ocr
            thumb, md5 = make_thumbnail(img)
            result = run_ocr(thumb, md5)
            print(f"  ✅ OCR OK ({result.engine}) — {len(result.lines)} lines, conf={result.avg_confidence:.2f}")
            print(f"     이미지: {img.name}")
        except Exception as e:
            print(f"  ❌ OCR 실패: {e}")
            ok = False
    else:
        print("  ⚠️  테스트 이미지 없음 (INPUT_DIR 비어있음)")

    print(f"\n{'✅ 준비 완료 — batch 실행 가능' if ok else '❌ 위 항목 해결 후 재실행'}\n")


def cmd_batch(args):
    db.init_db()
    from pipeline import batch_flow
    target = Path(args.dir) if args.dir else INPUT_DIR
    stats = batch_flow(target, limit=args.limit)
    print(f"\n처리 완료: {stats}")
    print(f"결과 파일: {XLSX_PATH}")


def cmd_watch(args):
    db.init_db()
    from watcher import start_watcher
    target = Path(args.dir) if args.dir else INPUT_DIR

    observer = start_watcher(target)

    def _shutdown(sig, frame):
        print("\n감시 종료 중...")
        observer.stop()
        observer.join()
        sys.exit(0)

    signal.signal(signal.SIGINT, _shutdown)
    signal.signal(signal.SIGTERM, _shutdown)
    print(f"폴더 감시 중: {target}  (Ctrl+C 로 종료)")
    while observer.is_alive():
        time.sleep(1)


def cmd_single(args):
    db.init_db()
    from pipeline import process_image_flow
    p = Path(args.path)
    if not p.exists():
        print(f"파일 없음: {p}", file=sys.stderr)
        sys.exit(1)
    result = process_image_flow(p)
    print(json.dumps(result, ensure_ascii=False, indent=2))


def cmd_resume(args):
    """Re-run only jobs that have not reached 'done'."""
    db.init_db()
    from pipeline import process_image_flow
    pending = db.get_pending()
    print(f"미완료 건: {len(pending)}개")
    for row in pending:
        p = Path(row["image_path"])
        if p.exists():
            try:
                result = process_image_flow(p)
                print(f"  {p.name}: {result.get('status')}")
            except Exception as e:
                print(f"  {p.name}: 실패 — {e}")
        else:
            print(f"  {p.name}: 파일 없음 — 건너뜀")
    # Also apply any pending review results
    cmd_apply_reviews(args)


def cmd_apply_reviews(_args):
    """Apply _result.json files to already-written XLSX rows (in-place update)."""
    import sqlite3
    import openpyxl as xl
    from config import RUNTIME_DIR, XLSX_PATH, DB_PATH

    REVIEW_DIR = RUNTIME_DIR / "review_queue"
    HEADERS = [
        "처리일시", "파일명", "폴더",
        "이름", "운송장번호", "주문번호", "상품명", "수량", "주소", "우편번호",
        "OCR신뢰도", "OCR엔진",
        "검증상태", "검증이유",
        "중복여부", "중복등급", "중복설명",
        "Claude판단", "Claude노트",
        "MD5",
    ]
    COL = {h: i + 1 for i, h in enumerate(HEADERS)}

    # Find result.json files
    result_files = {
        f.stem.replace("_result", ""): f
        for f in REVIEW_DIR.glob("*_result.json")
    }
    if not result_files:
        print("  적용할 review 결과 없음")
        return

    if not XLSX_PATH.exists():
        print("  XLSX 파일 없음 — batch 먼저 실행")
        return

    wb = xl.load_workbook(XLSX_PATH)
    ws = wb["배송현황"]

    updated = 0
    for row in ws.iter_rows(min_row=2):
        md5 = str(row[COL["MD5"] - 1].value or "").strip()
        if md5 not in result_files:
            continue
        res = __import__("json").loads(result_files[md5].read_text("utf-8"))
        fields = res.get("fields", {})
        qty = res.get("quantity", "")
        note = res.get("note", "")
        if res.get("tube_count"):
            note += f" | 튜브{res['tube_count']}개×{res.get('coins_per_tube','')}={qty}개"

        if fields.get("name"):
            row[COL["이름"] - 1].value = fields["name"]
        if fields.get("tracking"):
            row[COL["운송장번호"] - 1].value = fields["tracking"]
        if fields.get("product"):
            row[COL["상품명"] - 1].value = fields["product"]
        if qty != "":
            row[COL["수량"] - 1].value = qty
        if fields.get("address"):
            row[COL["주소"] - 1].value = fields["address"]
        row[COL["Claude판단"] - 1].value = "Y"
        row[COL["Claude노트"] - 1].value = note
        updated += 1

    wb.save(XLSX_PATH)

    # Update DB validation_status for applied items
    with sqlite3.connect(DB_PATH) as con:
        for md5 in result_files:
            con.execute(
                "UPDATE jobs SET validation_status='review_applied' WHERE md5=?", (md5,)
            )
    print(f"  review 결과 적용: {updated}개 행 수정됨")


def cmd_stats(_args):
    db.init_db()
    from config import CACHE_OCR_DIR, CACHE_PARSED_DIR

    db_stats = db.stats()
    ocr_count    = len(list(CACHE_OCR_DIR.glob("*.json")))
    parsed_count = len(list(CACHE_PARSED_DIR.glob("*.json")))
    review_count = len(list(REVIEW_DIR.glob("*.json"))) if REVIEW_DIR.exists() else 0
    failed_count = len(list(FAILED_DIR.iterdir())) if FAILED_DIR.exists() else 0

    # Count total images in INPUT_DIR for progress display
    _IMG_EXT = {".jpg", ".jpeg", ".png", ".bmp", ".tiff", ".tif", ".webp"}
    total_images = sum(
        1 for p in INPUT_DIR.rglob("*")
        if p.is_file() and p.suffix.lower() in _IMG_EXT
    ) if INPUT_DIR.exists() else 0
    done_count = db_stats.get("done", 0)
    pct = f"{done_count/total_images*100:.1f}%" if total_images else "—"

    print("\n── 진행률 ─────────────────────────────")
    print(f"  완료: {done_count} / {total_images}개  ({pct})")
    remaining = total_images - done_count
    chunks = (remaining + 499) // 500 if remaining > 0 else 0
    print(f"  남은 이미지: {remaining}개  (500개씩 {chunks}회 남음)")

    print("\n── DB 상태 ─────────────────────────────")
    for status, count in sorted(db_stats.items()):
        bar = "█" * min(count, 40)
        print(f"  {status:<20} {count:>5}  {bar}")

    print(f"\n── 캐시 ────────────────────────────────")
    print(f"  OCR 캐시:     {ocr_count}개")
    print(f"  파싱 캐시:    {parsed_count}개")
    print(f"  review_queue: {review_count}건")
    print(f"  failed:       {failed_count}개")
    print(f"\n── 출력 ────────────────────────────────")
    print(f"  XLSX: {'있음' if XLSX_PATH.exists() else '없음'} — {XLSX_PATH}")
    print(f"  DB:   {DB_PATH}")
    if remaining > 0:
        print(f"\n── 다음 명령어 ─────────────────────────")
        print(f"  python run.py batch --dir <이미지폴더> --limit 500\n")
    else:
        print(f"\n  ✅ 모든 이미지 처리 완료\n")


def cmd_review(_args):
    db.init_db()
    import sqlite3
    with sqlite3.connect(DB_PATH) as con:
        con.row_factory = sqlite3.Row
        rows = con.execute(
            "SELECT md5, image_path, validation_reasons, ocr_confidence, ocr_engine"
            " FROM jobs WHERE validation_status='review_queue' ORDER BY id"
        ).fetchall()

    print(f"\nreview_queue: {len(rows)}건\n")
    for r in rows:
        reasons = r["validation_reasons"] or "[]"
        print(f"  {Path(r['image_path']).name}")
        print(f"    엔진: {r['ocr_engine']}  신뢰도: {r['ocr_confidence']:.2f}")
        print(f"    이유: {reasons}\n")


def main():
    parser = argparse.ArgumentParser(description="배송 라벨 OCR 파이프라인 v2")
    parser.add_argument("-v", "--verbose", action="store_true")
    sub = parser.add_subparsers(dest="command")

    sub.add_parser("doctor", help="env + deps + paths + OCR 점검")
    p_batch = sub.add_parser("batch", help="디렉토리 전체 배치 처리")
    p_batch.add_argument("--dir", help="대상 폴더 (기본: INPUT_DIR)")
    p_batch.add_argument("--limit", type=int, default=0, help="처리할 최대 이미지 수 (0=전체)")

    p_watch = sub.add_parser("watch", help="폴더 실시간 감시")
    p_watch.add_argument("--dir", help="감시 폴더 (기본: INPUT_DIR)")

    p_single = sub.add_parser("single", help="이미지 1개 처리")
    p_single.add_argument("path", help="이미지 파일 경로")

    sub.add_parser("resume",        help="미완료 건 이어서 처리 + review 결과 XLSX 반영")
    sub.add_parser("apply-reviews", help="_result.json → XLSX 반영 (이미 done인 건)")
    sub.add_parser("stats",         help="DB + 캐시 통계")
    sub.add_parser("review",        help="review_queue 목록")

    args = parser.parse_args()
    configure_logging(args.verbose)

    dispatch = {
        "doctor":        cmd_doctor,
        "batch":         cmd_batch,
        "watch":         cmd_watch,
        "single":        cmd_single,
        "resume":        cmd_resume,
        "apply-reviews": cmd_apply_reviews,
        "stats":         cmd_stats,
        "review":        cmd_review,
    }

    if args.command not in dispatch:
        parser.print_help()
        sys.exit(1)

    dispatch[args.command](args)


if __name__ == "__main__":
    main()
