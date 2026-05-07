# 설치 가이드

우체국 택배 라벨 OCR 파이프라인 설치 방법입니다.
**Claude Code가 이 파일을 읽고 설치를 진행합니다.** 직접 명령어를 입력하지 않아도 됩니다.

---

## 준비물

- macOS 또는 Linux
- Python 3.13 (아래에서 설치 방법 안내)
- Claude Code CLI (이미 실행 중이라면 완료)
- 처리할 이미지 파일들 (jpg/png)

---

## Step 1. Python 3.13 설치 확인

```bash
python3.13 --version
```

없으면 Homebrew로 설치:
```bash
brew install python@3.13
```

---

## Step 2. 가상환경 생성 및 패키지 설치

```bash
cd /Users/design/OCR
python3.13 -m venv .venv
source .venv/bin/activate
pip install --upgrade pip
pip install -r requirements.txt
```

⚠️ PaddleOCR 설치는 약 5~10분 걸립니다. 기다려 주세요.

---

## Step 3. 이미지 폴더 준비

처리할 이미지를 아래 폴더에 넣어 주세요:

```
OCR/
└── images/
    └── 우체국/        ← 여기에 jpg/png 파일 복사
```

```bash
mkdir -p images/우체국
# 이미지 파일을 images/우체국/ 폴더에 복사하세요
```

---

## Step 4. 환경 점검

```bash
source .venv/bin/activate
python run.py doctor
```

모든 항목에 ✅ 가 표시되면 준비 완료입니다.

---

## Step 5. 테스트 실행 (이미지 1개)

```bash
source .venv/bin/activate
python run.py single "images/우체국/파일명.jpg"
```

---

## Step 6. 배치 처리 시작

500장씩 나눠서 처리합니다. Claude Code가 자동으로 진행합니다.

```bash
source .venv/bin/activate
python run.py batch --dir images/우체국 --limit 500
```

완료 후 결과 파일 확인:
```
output/우체국_정확추출.xlsx
```

---

## 진행 상황 확인

```bash
source .venv/bin/activate
python run.py stats
```

---

## 문제 해결

| 증상 | 해결 방법 |
|------|-----------|
| `ModuleNotFoundError` | `pip install -r requirements.txt` 재실행 |
| OCR 결과가 비어있음 | `python run.py doctor` 로 OCR 점검 |
| 중간에 멈춤 | `python run.py resume` 으로 이어서 실행 |
| 결과 XLSX 없음 | `python run.py stats` 로 상태 확인 |

---

## 폴더 구조

```
OCR/
├── images/
│   ├── 우체국/          ← 입력 이미지
│   └── 중복의심/        ← 중복 의심 이미지 자동 복사
├── output/
│   └── 우체국_정확추출.xlsx   ← 최종 결과
├── runtime/
│   ├── review_queue/    ← Claude 판단 필요 항목
│   ├── ocr_cache/       ← OCR 캐시 (재처리 방지)
│   └── thumbs/          ← 썸네일
├── database/
│   └── ocr_jobs.sqlite  ← 처리 상태 DB
├── run.py               ← 메인 실행 파일
└── CLAUDE.md            ← Claude Code 작업 지침
```
