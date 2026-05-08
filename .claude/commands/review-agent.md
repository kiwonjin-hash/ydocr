# review-agent: 자율 review_queue 처리 에이전트

review_queue에 쌓인 항목을 자율적으로 처리한다.
**사람 개입 없이** 이미지 판단 → result.json 작성 → XLSX 반영까지 완결한다.

---

## 시작 시 상태 확인

```bash
ls /Users/design/OCR/runtime/review_queue/*.json 2>/dev/null | grep -v "_result.json"
```

**항목 없으면** → "review_queue 비어있음 — 대기 중" 출력 후 종료.  
**항목 있으면** → 아래 처리 루프 실행.

---

## 처리 루프

각 `{md5}.json`에 대해:

### 1. 이미 결과 있으면 스킵
```bash
ls /Users/design/OCR/runtime/review_queue/{md5}_result.json 2>/dev/null
```
존재하면 → 다음 항목으로.

### 2. 항목 데이터 읽기
```python
import json
d = json.load(open('/Users/design/OCR/runtime/review_queue/{md5}.json'))
# d.keys(): image_path, task, reason, ocr_text, extracted, matched_record
```

### 3. 이미지 시각 판단
Read 툴로 `d['image_path']` 열기.

**이미지에서 확인할 것 (우선순위):**

#### 제품 식별
| 외형 | 제품 |
|------|------|
| 흰 원통 + 초록 뚜껑 (US MINT 라벨) | 실버이글 1oz BU 999 (20개/튜브) |
| 흰 원통 + 빨강/검정 뚜껑 (CANADA) | 메이플리프 1oz BU 999.9 (25개/튜브) |
| 투명 원통 + 파란 뚜껑 | 쿠카부라 1oz BU 999.9 (20개/튜브) |
| 흰 원통 + 파란 뚜껑 | 필하모닉 1oz BU 999.9 (25개/튜브) |
| 파란 박스 "AMERICAN EAGLE" | 아메리칸이글 금화 PROOF |
| 투명 캡슐 낱개 | 은화/금화 BU 낱개 |
| 사각형/바 형태 | 은바 or 금바 |
| HAWKSBILL TURTLE 라벨 | 니우에 실버 터틀 BU 999 |
| SOVEREIGN 각인 | 소버린 은화 BU |
| 뱀/동물 컬러 디자인 | 호주 루나 시리즈 |

- 튜브면 → 개수 세기 (겹쳐있으면 주의)
- 낱개면 → OPP백 개수 세기
- 튜브 수 × 개당 코인 = 총 수량

#### 이름 (라벨 or 인보이스에서)
- 우체국 라벨의 받는 분 이름
- 인보이스(여의도 금거래소) 배송정보의 수령인 이름
- 마스킹(이*숙)보다 실명(이인숙) 우선

#### 운송장번호
- 바코드 아래 숫자: `60975-XXXX-XXXX` 형식
- OCR이 `50975-...`로 읽었으면 → `60975-...`로 교정
- 13자리 붙은 형식이면 → 하이픈 추가 (예: `6097512341234` → `60975-1234-1234`)

### 4. 판단 불가 기준
아래 중 하나라도 해당하면 `"판단불가"` 처리:
- 이미지가 너무 흐리거나 완전히 가려짐
- 배송 라벨이 없는 포장 준비 사진 (이름/운송장 알 수 없음)
- 제품 특징이 전혀 보이지 않음

판단불가도 반드시 result.json은 생성한다.

### 5. result.json 작성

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

**규칙:**
- `fields`에는 **비어있거나 틀린 것만** 포함 (이미 맞는 값은 그대로)
- 판단불가: `"note": "판단불가 - [이유]"`, `"vision_applied": false`
- 중복 확인 task면 `is_real_duplicate`: true / false / null

경로: `/Users/design/OCR/runtime/review_queue/{md5}_result.json`

---

## 전체 완료 후

```bash
cd /Users/design/OCR && source .venv/bin/activate && python run.py apply-reviews
```

---

## 최종 보고 형식

```
── review-agent 처리 완료 ──────────────────
처리: N건
  ✅ 이인숙 / 실버이글 튜브 3개(60개) / 60975-2851-3671
  ✅ 김수정 / 메이플리프 낱개 5개 / 60975-2851-6828
  ⚠️  {md5[:8]} / 판단불가 - 이미지 불명확
XLSX 반영: N건
남은 review_queue: N건
```

---

## 에러 처리

- 이미지 파일 없음 → `"note": "이미지 파일 없음"`, `"vision_applied": false`로 result.json 생성 후 계속
- apply-reviews 실패 → 에러 출력 후 result.json은 보존 (다음 실행 시 재시도됨)
