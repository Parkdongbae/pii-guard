# 빌드

```powershell
pwsh -File D:\개인정보보호_프로그램\build\build.ps1
```

- 결과: `dist\개인정보보호도우미.exe` (onefile, 창 모드, UPX 없음, 약 126 MB). 약 100초.
- 프로젝트의 `.venv` 를 사용한다. 작업 폴더는 `%TEMP%` 에 만들었다가 지운다(실패하면 남겨 둔다).
- 정의: `pii_guard.spec`. `src/pii_guard` 의 모든 모듈을 hidden import 로 넣으므로 모듈이 늘어도 고칠 필요 없다.
- Qt 는 Core/Gui/Widgets 만, 플러그인은 qwindows·modern style·ico·jpeg, 번역은 `qtbase_ko.qm` 만 넣는다.
  새 Qt 모듈(SVG, 네트워크 등)을 쓰게 되면 spec 의 `excludes` / `wanted()` 를 고쳐야 한다.
- `pymupdf4llm`, `pymupdf_layout`(모델 약 60 MB), `python-docx/pptx` 는 `src` 에서 쓰지 않아 뺐다.

## 확인한 것 (2026-12-28, 개발 PC)

PATH 를 Windows 폴더로 줄이고 `PYTHON*` 없이, 프록시를 막은 주소로 둔 상태에서:

- `--selftest`: `testdata` 6개 파일 오류 0 (스캔 PDF OCR, hwp 2개 저장 포함). 영문 경로와 한글·공백 경로 모두.
  `expected.json` 대조: 남은 개인정보 0, 사라진 보존 문자열 0, 파일 내부 바이트 검색에서도 0.
- 합성 docx/pptx/txt/csv 와 `example` 의 hwpx/xlsx/pdf(13쪽 스캔, 약 26초): 오류 0 (건수만 확인, 내용 대조 안 함).
- 창 뜨는 시간: 약 4초. `%TEMP%` 아래에 복사한 exe 는 매번 22~26초 걸렸다(원인 미확인, 백신 검사 추정).

## 확인하지 못한 것

- 파이썬·한글·Office·VC++ 런타임이 없는 다른 PC, Windows 10.
- exe 화면에서 단추를 눌러 하는 검사·적용(자동 시험은 `--selftest` 경로만).
