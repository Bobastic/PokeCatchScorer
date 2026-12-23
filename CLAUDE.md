# PokeCatch Scorer

Ranks PokeCatch Pokémon (a French browser game, Gen 1–6) for each fight mode, from the game's own data, and publishes the rankings as a static page: CI builds `docs/` and deploys it to GitHub Pages.

## Pipeline

`scrape.py` → `data/*.json` → `export.py` (with `teams.py`, `scorer.py`) → `docs/scores.js` → `docs/index.html`

Everything generated is gitignored (`data/`, `docs/scores.js`, `.cache/`).

- **scrape.py** downloads the game's public bundle and *parses* its data literals; game code is never executed. Two kinds of check, keep the split when you extend it: game *rules* the scorer depends on are asserted, so a game change fails loudly; game *content* a new region adds (forms, boss zones, league chapters) is skipped with a warning, so the update still ships. Work against a saved bundle with `--bundle path/to/app.js`.
- **scorer.py** holds every formula: expected values, not a battle simulator. Each ported constant carries a `# Game: NAME` comment naming its bundle constant.
- **data_loader.py** validates the data. Rarity and type filters apply after grading, so grades never depend on filters.
- **cache.py** keeps every result in `.cache/`, keyed by its arguments and the code its function reaches, comments and docstrings excluded. Go through it for anything slow: `each(f, items, **shared)` runs `f(item, **shared)` on every core and only for the missing items; `once(f, *args)` is for a function that itself calls `each`. A cached function reads no file, clock or setting: pass everything as arguments. So a run recomputes only what a change touches: about 3 min from nothing, seconds when nothing changed.
- **teams.py** searches the best underground and Candy Factory teams.
- **export.py** writes `docs/scores.js`: one `Exporter` method per section, with the formula parts the page's breakdown popup shows.
- **docs/index.html** is one file with no build step. UI strings live in its `I18N` table, in `fr` and `en` (add both); colors, font sizes, radii and shadows come only from the tokens declared on `:root`, in the script too; the view lives in the URL hash. Data names are the game's French ones, and `D.en` maps them to English.

## Commands

```
uv run scrape.py [--bundle app.js]
uv run export.py                                # then open docs/index.html from disk
uv run teams.py                                 # print the best teams and the floors they reach
uv run python -m unittest -v test_scorer
uv run --with playwright python smoke.py        # compare with the live page, render every tab
uv run rank.py --help                           # terminal rankings
```

## Publishing

A push to `master` goes live: the *Update data* workflow (`.github/workflows/update.yml`, also run by hand from the GitHub mobile app) does scrape, tests, export and `smoke.py`, then deploys page and data together. A failed step deploys nothing, so the whole pipeline must run unattended on a fresh bundle. *Undo last update* redeploys the build before the last one. Never commit or push unless asked.

The version on the page counts itself from the commits since `version` was last set in `pyproject.toml` (`export.py: version`): a minor per `feat:`, a patch per `fix:`, `style:`, `perf:` or `refactor:`. Edit `pyproject.toml` only for a new major.

## Reference

- `notes/game-rules.md`: the data files and the game mechanics, verified in the bundle (build hash noted) or by players (*(player)*). Read it before changing `scrape.py` or a formula; when you verify a rule in the bundle, record it there.
- `notes/scoring.md`: how each tab is scored, what is deliberately not modeled, open questions. Read it before changing `scorer.py`, `teams.py`, `export.py` or a tab's explanation on the page, and update it with the change.

## Conventions

- Comments should only be used to tell "why" for specific obscure lines, not "what" for every line: the "what" goes in `notes/`. Docstrings say what a signature can't (units, tuple contents).
- Commit subjects use `feat:`, `fix:`, `style:`, `perf:`, `refactor:`, `chore:`; the version depends on them.
