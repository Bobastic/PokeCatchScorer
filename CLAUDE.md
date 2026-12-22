# PokeCatch Scorer

Ranks PokeCatch Pokémon (a French browser game, Gen 1–6) for each fight mode, from the game's own data, and publishes the rankings as a static page: GitHub Pages serves `docs/` as is.

## Pipeline

`scrape.py` → `data/*.json` (gitignored) → `teams.py` → `data/teams.json` (committed) → `export.py` → `docs/scores.js` (committed) → `docs/index.html`

- **scrape.py** downloads the game's public bundle and *parses* its data literals; game code is never executed. Two kinds of check, keep the split when you extend it: game *rules* the scorer depends on are asserted, so a game change fails loudly; game *content* a new region adds (forms, boss zones, league chapters) is skipped with a warning, so the update still ships. Work against a saved bundle with `--bundle path/to/app.js`.
- **scorer.py** holds every formula: expected values, not a battle simulator. Each ported constant carries a `# Game: NAME` comment naming its bundle constant.
- **data_loader.py** validates the data. Rarity and type filters apply after grading, so grades never depend on filters.
- **teams.py** (~5 min) searches the best underground and Candy Factory teams. It and `export.py` store a fingerprint of their inputs (data and code) in their output and skip when it still matches; delete the output to force a run.
- **export.py** (~3 min) precomputes every ranking into `docs/scores.js`, plus the formula parts the page's breakdown popup shows.
- **docs/index.html** is one file with no build step. UI strings live in its `I18N` table, in `fr` and `en` (add both); CSS uses only the tokens declared on `:root`; the view lives in the URL hash. Data names are the game's French ones, and `D.en` maps them to English.

## Commands

```
uv run scrape.py [--bundle app.js]
uv run teams.py                                 # before export.py
uv run export.py
uv run python -m unittest -v test_scorer
uv run --with playwright python smoke.py        # diff against HEAD's scores.js, render every tab
uv run rank.py --help                           # terminal rankings
```

## Publishing

`master` is production: GitHub Pages serves it, so a push to `master` goes live at once. Never commit or push unless asked.

The *Update data* workflow (`.github/workflows/update.yml`, run from the GitHub mobile app) does scrape, tests, teams, export and `smoke.py`, then commits `docs/scores.js` and `data/teams.json`; a failed step publishes nothing. *Undo last data update* reverts the last data commit. So the whole pipeline must run unattended on a fresh bundle, and a page change ships together with a `docs/scores.js` regenerated for it.

## Reference

- `notes/game-rules.md`: the data files and the game mechanics, verified in the bundle (build hash noted) or by players (*(player)*). Read it before changing `scrape.py` or a formula; when you verify a rule in the bundle, record it there.
- `notes/scoring.md`: how each tab is scored, what is deliberately not modeled, open questions. Read it before changing `scorer.py`, `teams.py`, `export.py` or a tab's explanation on the page, and update it with the change.

## Conventions

- Comments should only be used to tell "why" for specific obscure lines, not "what" for every line
- Commit subjects use `feat:`, `fix:`, `style:`, `chore:`; `data:` is the workflow's.
