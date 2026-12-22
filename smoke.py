"""Pre-publish check for a fresh docs/scores.js (CI runs it before committing):
the roster, bosses, mega raids, biomes, factory types and league didn't shrink against git HEAD, and the page renders
every tab, boss region and language without a JavaScript error.

  uv run --with playwright python smoke.py   # once: uv run --with playwright playwright install chromium
"""

import json
import subprocess
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

PAGE = Path(__file__).parent / "docs" / "index.html"


def scores(js: str) -> dict:
    return json.loads(js.removeprefix("window.SCORES = ").rstrip().removesuffix(";"))


def main():
    new = scores((PAGE.parent / "scores.js").read_text(encoding="utf-8"))
    old = scores(subprocess.run(["git", "show", "HEAD:docs/scores.js"], capture_output=True, text=True,
                                encoding="utf-8", check=True).stdout)
    for key in ("pokemon", "bosses", "raids", "biomes", "candy", "league"):
        print(f"{key}: {len(old.get(key, []))} -> {len(new[key])}")
        assert len(new[key]) >= len(old.get(key, [])), f"fewer {key} than the published page: bundle changed?"

    errors = []
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page()
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto(PAGE.as_uri())
        for lang in ("fr", "en"):
            page.click(f"#lang [data-v={lang}]")
            for tab in page.locator("nav [data-tab]").all():
                if not tab.is_visible():  # In the Elite menu.
                    page.click("#elite")
                tab.click()
                assert page.locator("#rows [data-i]").count(), f"empty {tab.get_attribute('data-tab')} tab"
                for _ in range(2 if page.locator("#agg").is_visible() else 0):  # Max, then back.
                    page.click("#agg")
                    assert page.locator("#rows [data-i]").count(), "empty ranking after the average/max switch"
                if page.locator("#balance").is_visible():  # All defense, all offense, then reset to the default.
                    cuts = lambda: [r.input_value() for r in page.locator("#balance input").all()]
                    tops, default = [], cuts()
                    for off in ("0", "12", None):
                        page.locator("#balance input").first.fill(off) if off else page.click("#clear")
                        tops.append(page.locator("#rows .name").all_inner_texts())
                    assert all(tops) and tops[0] != tops[1] != tops[2], "the balance slider doesn't rerank"
                    assert cuts() == default, "reset leaves the slider"
                    assert page.locator("#clear").is_disabled(), "nothing left to reset"
                for region in page.locator("#regions button").all() if page.locator("#regions").is_visible() else []:
                    region.click()
                page.locator("#rows [data-i]").first.click()  # The detail popup.
                page.keyboard.press("Escape")
        browser.close()
    if errors:
        sys.exit("page errors:\n" + "\n".join(errors))
    print("page OK")


if __name__ == "__main__":
    main()
