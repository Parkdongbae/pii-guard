"""오프라인 한국어 OCR (설계 4.9)."""
from .engine import OcrLine, is_available, recognize

__all__ = ["OcrLine", "is_available", "recognize"]
