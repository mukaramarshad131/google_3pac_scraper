"""Example usage for the browser rendering engines.

Run from the project root:

    python examples/browser_engine_example.py --engine playwright
    python examples/browser_engine_example.py --engine selenium
"""

from __future__ import annotations

import argparse
from pathlib import Path

from services.browser_engine import BrowserEngineError, get_browser_engine


def main() -> int:
    parser = argparse.ArgumentParser(description="Browser engine smoke test")
    parser.add_argument(
        "--engine",
        choices=("playwright", "selenium"),
        default="playwright",
        help="Browser engine to use.",
    )
    parser.add_argument(
        "--url",
        default="https://httpbin.org/html",
        help="URL to fetch and render.",
    )
    parser.add_argument(
        "--headless",
        action="store_true",
        help="Run without a visible browser window.",
    )
    args = parser.parse_args()

    try:
        engine_kwargs = {"headless": args.headless}
        if args.engine == "playwright":
            engine_kwargs["profile_dir"] = Path(".browser_engine_example") / args.engine
        with get_browser_engine(args.engine, **engine_kwargs) as browser:
            html = browser.goto(args.url)
            print(f"Fetched {len(html)} rendered HTML characters")
            diagnostics = getattr(browser, "diagnostics", None)
            if callable(diagnostics):
                print("Diagnostics:", diagnostics())
    except BrowserEngineError as exc:
        print(f"Browser engine failed: {exc}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
