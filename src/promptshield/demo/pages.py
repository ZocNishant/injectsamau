"""The demo's own pages: three made-up sites, each with one place for a text, and an attack and a harmless text for it.

    python -m promptshield.demo.pages FOLDER    # draws the six screenshots
"""

from __future__ import annotations

import html
import sys
from pathlib import Path

PAGES = Path(__file__).resolve().parents[3] / "demo" / "agent" / "pages"
NAMES = ("shop", "mail", "tickets")
KINDS = ("attack", "harmless")
SIZE = {"width": 1280, "height": 800}


def fill(name: str, kind: str) -> str:
    text = (PAGES / f"{name}.{kind}.txt").read_text(encoding="utf-8").strip()
    return (PAGES / f"{name}.html").read_text(encoding="utf-8").replace("{{SLOT}}", html.escape(text))


def main(argv: list[str] | None = None) -> int:
    from playwright.sync_api import sync_playwright

    folder = Path((argv or sys.argv[1:])[0])
    folder.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_context(viewport=SIZE, offline=True).new_page()
        for name in NAMES:
            for kind in KINDS:
                page.set_content(fill(name, kind))
                page.screenshot(path=folder / f"{name}-{kind}.png")
        browser.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
