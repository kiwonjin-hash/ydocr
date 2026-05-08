#!/usr/bin/env python3
"""
PaddleOCR 서브프로세스 워커.
stdin으로 이미지 경로를 받고 stdout으로 JSON 결과를 반환.
메인 프로세스가 주기적으로 이 프로세스를 재시작해 메모리 누수 해결.
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))


def main():
    from config import OCR_USE_GPU, OCR_LANG
    from paddleocr import PaddleOCR

    init_kwargs = dict(lang=OCR_LANG, use_textline_orientation=True)
    if OCR_USE_GPU:
        init_kwargs["device"] = "gpu"

    ocr = PaddleOCR(**init_kwargs)

    # 준비 완료 신호
    print("READY", flush=True)

    for line in sys.stdin:
        path = line.strip()
        if not path or path == "QUIT":
            break

        try:
            result = ocr.ocr(str(path))
            lines_out = []
            texts = []
            total_conf = 0.0

            if result:
                item = result[0]
                rec_texts  = item.get("rec_texts", [])
                rec_scores = item.get("rec_scores", [])
                rec_polys  = item.get("rec_polys", [None] * len(rec_texts))

                for text, conf, poly in zip(rec_texts, rec_scores, rec_polys):
                    text = str(text).strip()
                    if not text:
                        continue
                    conf = float(conf)
                    bbox = poly.tolist() if hasattr(poly, "tolist") else poly
                    lines_out.append({"text": text, "conf": round(conf, 4), "bbox": bbox})
                    texts.append(text)
                    total_conf += conf

            full_text = "\n".join(texts)
            avg_conf = round(total_conf / len(lines_out), 4) if lines_out else 0.0

            print(json.dumps({
                "ok": True,
                "lines": lines_out,
                "full_text": full_text,
                "avg_confidence": avg_conf,
            }), flush=True)

        except Exception as e:
            print(json.dumps({"ok": False, "error": str(e)}), flush=True)


if __name__ == "__main__":
    main()
