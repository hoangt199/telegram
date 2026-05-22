from __future__ import annotations

from core_extractor import ZaloExtractor


if __name__ == "__main__":
    extractor = ZaloExtractor()
    # Quick local check for timestamp conversion behavior.
    print(extractor._to_iso8601(1714812345678))

