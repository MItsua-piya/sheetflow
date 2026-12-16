"""Grade one sheet with Gemini from your laptop. Run this before you deploy with Gemini.

Set GEMINI_API_KEY first, then:
python scripts/try_gemini.py sample-sheets/roll-001.jpg
"""

import json
import mimetypes
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))

from load_test import QUESTIONS  # noqa: E402


def main():
    if len(sys.argv) != 2:
        raise SystemExit(__doc__)
    if not os.environ.get("GEMINI_API_KEY"):
        raise SystemExit("Set the GEMINI_API_KEY environment variable first.")
    os.environ.setdefault("GEMINI_MODEL", "gemini-3.8-flash")

    from graders import grade_with_gemini

    sheet = Path(sys.argv[1])
    questions = [{"id": str(n), **question} for n, question in enumerate(QUESTIONS, 1)]
    started = time.monotonic()
    result = grade_with_gemini(sheet.read_bytes(), mimetypes.guess_type(sheet)[0], questions)
    print(json.dumps(result, indent=2, ensure_ascii=False))
    print(f"\n{time.monotonic() - started:.1f} seconds")


if __name__ == "__main__":
    main()
