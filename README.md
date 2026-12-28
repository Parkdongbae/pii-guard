# 개인정보보호도우미

문서 파일에 들어 있는 개인정보를 찾아, 설정한 방식대로 가린 **사본**을 만들어 주는 Windows 프로그램입니다. 설치가 필요 없는 exe 하나로 실행되며 인터넷에 연결하지 않습니다. 원본 파일은 바뀌지 않습니다.

## 내려받기

**[개인정보보호도우미 exe 내려받기](https://github.com/Parkdongbae/pii-guard/releases/latest/download/PrivacyMaskHelper.exe)** (약 126MB, Windows 10/11 64비트)

내려받은 `PrivacyMaskHelper.exe`를 실행하면 됩니다. 처음 실행할 때 Windows가 "PC 보호" 창을 띄우면 `추가 정보` → `실행`을 누릅니다(서명되지 않은 프로그램이라 나오는 안내입니다).

자세한 사용법은 **[사용 설명서](docs/사용설명서.md)**를 보세요.

## 가리는 항목

| 항목 | 예 |
|---|---|
| 이름 | 홍길동 → 홍OO 또는 홍O동 |
| 전화번호 | 010-1234-5678 → 010-0000-0000 |
| 학번 | 30101 → 01, 3101 → 01 (번호만 남김) |
| 주민등록번호 | 뒷자리 가림 |
| 이메일 | 아이디 가림 |

가리는 방식은 설정에서 바꿀 수 있습니다.

## 지원 파일

hwp, hwpx, xlsx, xls, docx, pptx, pdf(스캔본은 글자 인식), txt, csv

## 사용 방법

1. 파일을 추가합니다.
2. **검사**를 누르면 찾은 개인정보 목록이 나옵니다.
3. 목록에서 가릴 항목의 체크를 확인합니다. 빠진 이름은 "이름 직접 추가"로 넣습니다.
4. **치환 실행**을 누르면 원본 옆에 `파일명_비식별` 파일이 생깁니다.

## 꼭 알아 두세요

- **결과 파일은 반드시 눈으로 확인하세요.** 자동 탐지는 빠뜨리거나 잘못 짚을 수 있습니다.
- 손글씨, 서명, 도장, 사진(얼굴), 그림 속 글자는 가리지 않습니다.
- 스캔한 PDF는 글자 인식 결과에 의존합니다. 읽지 못한 글자는 그대로 남습니다.
- 영어·한자 이름, 5글자 이상 이름은 자동으로 찾지 못합니다.
- 파일 이름은 바꾸지 않습니다.
- xls 파일은 xlsx로 저장되며 서식이 단순해집니다.

## 소스에서 실행·빌드

```powershell
py -3.13 -m venv .venv
.venv\Scripts\pip install -r requirements.txt
.venv\Scripts\python run.py
```

```powershell
pwsh -NoProfile -File build/build.ps1
```

테스트는 `.venv\Scripts\python -m pytest tests`로 실행합니다. `testdata/`의 문서는 모두 가짜 값으로 만든 검증용 파일입니다. 설계는 [docs/설계.md](docs/설계.md)에 있습니다.

## 포함된 외부 구성요소

글자 인식에 [RapidOCR](https://github.com/RapidAI/RapidOCR)과 PaddleOCR 모델(Apache-2.0)을 사용하며, PDF 처리에 PyMuPDF(AGPL-3.0), 화면에 PySide6(LGPL-3.0)를 사용합니다.

## 라이선스

이 프로그램은 [GNU Affero General Public License v3.0](LICENSE)으로 배포합니다. 누구나 무료로 쓰고, 고치고, 다시 배포할 수 있으며, 고쳐서 배포할 때는 같은 라이선스로 소스를 함께 공개해야 합니다. 포함된 PyMuPDF가 AGPL-3.0이어서 같은 라이선스를 따릅니다. 프로그램은 보증 없이 제공됩니다.
