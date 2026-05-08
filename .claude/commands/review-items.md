# review-items: review_queue 항목 시각 판단

review_queue에 쌓인 항목을 하나씩 열어서 **이미지를 직접 보고** 제품/수량/이름/운송장을 판단한다.

---

## 실행 순서

```bash
ls /Users/design/OCR/runtime/review_queue/*.json | grep -v "_result.json"
```

위 목록의 각 파일에 대해 아래를 반복한다.

---

## 항목별 처리

각 `{md5}.json`을 읽고:

1. `image_path` 경로의 이미지 파일을 Read 툴로 열어 **시각적으로 확인**
2. OCR 텍스트(`ocr_text`)도 참고
3. 아래 항목을 판단:

### 판단 항목

**제품 식별 (이미지 우선)**
- 튜브 색/형태 기준:
  - 흰 원통 + 초록 뚜껑 = **실버이글** (US Mint, 20개/튜브)
  - 흰 원통 + 검정/빨강 뚜껑 = **메이플리프** (캐나다 민트, 25개/튜브)
  - 투명 원통 + 파란 뚜껑 = **쿠카부라** (퍼스민트, 20개/튜브)
  - 흰 원통 + 파란 뚜껑 = **필하모닉** (오스트리아, 25개/튜브)
  - 파란 박스 "AMERICAN EAGLE" = **아메리칸이글 금화** (PROOF)
  - 투명 캡슐 단독 = **금화/은화 BU** 낱개
  - 카드/봉투형 = **골드바 or 은바**

- 튜브 개수를 센다 (겹쳐있으면 주의)
- 튜브당 수량 × 튜브 개수 = **총 수량**
- 중량(g 또는 oz): 라벨이나 박스에서 확인

**이름** — OCR에서 못 잡은 경우 라벨에서 직접 확인
**운송장** — 바코드 아래 숫자 (60975-XXXX-XXXX 형식)

---

## 결과 저장

판단 후 `runtime/review_queue/{md5}_result.json` 생성:

```json
{
  "note": "실버이글 튜브 3개 × 20개 = 60개 - 시각 판단",
  "fields": {
    "product": "실버이글 1oz BU 999",
    "name": "이인숙",
    "tracking": "60975-2851-3671"
  },
  "quantity": 60,
  "tube_count": 3,
  "coins_per_tube": 20,
  "is_real_duplicate": null,
  "vision_applied": true
}
```

- `fields`에 이미 추출된 값은 그대로 두고, **비어있거나 틀린 것만** 수정
- 판단 불가(이미지 너무 흐림)면 `"note": "판단불가 - 이미지 불명확"` 으로 저장

---

## 완료 후

```bash
cd /Users/design/OCR && source .venv/bin/activate && python run.py apply-reviews
```

`apply-reviews`를 실행하면 `_result.json`이 있는 항목의 XLSX 행을 즉시 수정한다.
(`resume`도 동일하게 apply-reviews를 내부적으로 호출함)

처리한 항목 수와 제품 분포를 요약 보고한다.
