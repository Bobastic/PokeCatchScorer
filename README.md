# PokeCatch Scorer

Which Pokémon to use where in PokeCatch: rankings for legendary boss fights, the underground, the Candy Factory, the Battle Tower, the League and the Giant Chasm carry, computed from the game's real data.

**Live page**: https://bobastic.github.io/PokeCatchScorer/

## Reading the page

- Every grade is 0–200 against every Pokémon in the same fight: 100 is the median, 150 twice as good, 50 half as good. Filters (rarity, type, search) never change grades.
- **Bosses**, **Underground** and **League** show a top 20 (the mean over every boss, biome or trainer), then a full ranking per boss, biome or trainer. **Tower** and **Overall** (the mean of the modes you tick, Bosses, Underground and Tower by default) are single rankings.
- **Candy Factory**: like the underground, with one column per type of the day, topped by the best team of six (one Mega, any number of legendaries).
- **League**: one column per Elite Four member and champion, ranking who beats that trainer's whole team alone at rank 5. Take the best of each column you own; only one legendary per elite team.
- Click a Pokémon for its stats, moves and the formula behind each grade. The view is kept in the URL, so it can be bookmarked.

## Running it locally

Needs [uv](https://docs.astral.sh/uv/).

```
uv run scrape.py                                   # build data/ from the game's public bundle
uv run export.py                                   # docs/scores.js, then open docs/index.html in a browser
uv run teams.py                                    # print the best underground and Candy Factory teams
uv run rank.py boss mewtwo --rarity legendary      # best legendary against Mewtwo (ids: English slugs like rotom-heat)
uv run rank.py biome dark --rarity uncommon        # best uncommon for the Obscurs biome
uv run rank.py tower --floor 140 --rarity common   # tower floor 140 (opponents ranked up)
uv run python -m unittest -v test_scorer
```

The first `export.py` takes a few minutes; later ones only recompute what changed.

How it works: [game rules](notes/game-rules.md) and [scoring models](notes/scoring.md).
