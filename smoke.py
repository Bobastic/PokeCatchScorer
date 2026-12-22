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
        members = page.locator("#slots [data-drop]")
        floor = lambda: float(page.locator("#build-floor").inner_text().split("≈")[1].replace(",", "."))
        for tab, size, low, high in (("biomes", 3, 250, 440), ("candy", new["build"]["size"], 80, 115)):  # The team builders.
            page.click(f"nav [data-tab={tab}]")
            page.locator("[data-build]").first.click()
            page.click("[data-start='0']")
            best = floor()
            assert members.count() == size and low < best < high, f"{tab}: best team at floor {best}"
            members.last.click()
            assert floor() < best, f"{tab}: one member fewer goes further"
            page.click("[data-empty]")
            for n in range(size):  # Top pick each time: legal, and close to the searched team.
                assert members.count() == n
                page.locator("#picks [data-add]").first.click()
            swaps = page.locator("#picks [data-out]")  # Underground: then the top swap until none helps.
            for _ in range(10):
                if not swaps.count():
                    break
                before = floor()
                swaps.first.click()
                assert members.count() == size and floor() > before, "a swap doesn't go further"
            megas = [i for i in members.evaluate_all("l => l.map(b => +b.dataset.drop)")
                     if new["pokemon"][i if i >= 0 else ~i]["id"] in new["build"]["rules"]["mega"]]
            assert len(megas) <= 1 and floor() > best - 10, f"{tab}: picks reach floor {floor()}, the best team {best}"
            shared, reached = page.url, floor()
            page.goto("about:blank")
            page.goto(shared)
            assert members.count() == size and floor() == reached, f"{tab}: a shared team doesn't reopen"
            page.keyboard.press("Escape")
        page.click("nav [data-tab=biomes]")  # Once a day: the first biome's members are only offered non-shiny in the second.
        page.locator("[data-build]").first.click()
        used = members.evaluate_all("l => l.map(b => +b.dataset.drop)")
        page.keyboard.press("Escape")
        page.locator("[data-build]").nth(1).click()
        page.click("[data-empty]")
        offered = page.evaluate("picks.map(p => p[0])")
        assert not set(used) & set(offered) and any(~i in offered for i in used), "a Pokémon is offered in two biomes"
        browser.close()
    if errors:
        sys.exit("page errors:\n" + "\n".join(errors))
    print("page OK")


if __name__ == "__main__":
    main()
