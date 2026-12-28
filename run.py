"""실행 파일 진입점 (PyInstaller 도 이 파일을 쓴다)."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "src"))

from pii_guard.app import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
