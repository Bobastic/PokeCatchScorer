"""Rank candidates for one boss or biome from scraped data (run scrape.py first).

  uv run rank.py boss mewtwo [--rarity rare] [--type Flying] [--top 15]
  uv run rank.py biome dark --rarity uncommon
  uv run rank.py tower --type Steel --sort speed
Grades are normalized against the whole roster before filtering (see notes/scoring.md).
"""

import argparse
import sys

from data_loader import load_data
from scorer import boss_scores, normalize_scores, pool_scores, tower_pool, tower_stat_mult, underground_pool


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")  # French names and ♀/♂ when piped on Windows.
    ap = argparse.ArgumentParser()
    ap.add_argument("mode", choices=("boss", "biome", "tower"))
    ap.add_argument("target", nargs="?", help="boss pokemon id (e.g. mewtwo) or biome id (e.g. dark)")
    ap.add_argument("--rarity")
    ap.add_argument("--type")
    ap.add_argument("--top", type=int, default=15)
    ap.add_argument("--sort", choices=("offense", "defense", "sum", "speed"), default="sum")
    ap.add_argument("--floor", type=int, help="tower floor, for its opponents' rank-ups")
    args = ap.parse_args()

    data = load_data()
    roster = list(data.pokemon)
    if args.mode == "boss":
        boss = next((p for p in data.bosses if p.id == args.target), None)
        if boss is None:
            raise SystemExit(f"unknown boss; choose from: {' '.join(p.id for p in data.bosses)}")
        info = data.boss_info[boss.id]
        scores = [boss_scores(c, boss, info) for c in roster]
        special = ", ".join(f"{k} {m.name}" for k, m in (("counter", info.counter), ("burst", info.burst)) if m)
        title = f"{boss.name} {'/'.join(boss.types)}, elite 5 ({special or 'default moves'})"
    elif args.mode == "tower":
        opponents, weights = tower_pool(roster, args.floor)
        scores = [pool_scores(c, opponents, weights, with_speed=True) for c in roster]
        floor = f", floor {args.floor}: stats x{tower_stat_mult(args.floor):.2f}" if args.floor else ""
        title = f"Tower ({len(opponents)} possible opponents, weighted by theme frequency{floor})"
    else:
        if args.target not in data.biomes:
            raise SystemExit(f"unknown biome; choose from: {' '.join(data.biomes)}")
        biome = data.biomes[args.target]
        guards = data.guards.get(args.target, ())
        opponents, weights = underground_pool(roster, biome, guards)
        scores = [pool_scores(c, opponents, weights) for c in roster]
        title = (f"{args.target} {'/'.join(biome)} ({len(opponents) - len(guards)} wild opponents, "
                 f"guards: {', '.join(g.name for g in guards) or 'none'})")

    grades = dict(zip((p.id for p in roster), normalize_scores(scores)))
    status = {p.id: getattr(s, "status_moves", ()) for p, s in zip(roster, scores)}
    shown = data.filter_pokemon(rarity=args.rarity, pokemon_type=args.type)
    off = 2 if args.mode == "boss" else 1  # The page's default boss balance, 2:1.
    key = {"offense": lambda g: g.offense, "defense": lambda g: g.defense,
           "sum": lambda g: off * g.offense + g.defense + (g.speed or 0), "speed": lambda g: g.speed or 0}[args.sort]
    shown = sorted(shown, key=lambda p: key(grades[p.id]), reverse=True)[:args.top]
    print(f"{title} | {args.rarity or 'any rarity'}, {args.type or 'any type'}, by {args.sort}")
    for p in shown:
        g = grades[p.id]
        speed = f" S={g.speed:5.1f}" if g.speed is not None else ""
        used = "".join(f"  +{m}" for m in status[p.id])
        print(f"  O={g.offense:5.1f} D={g.defense:5.1f}{speed}  {p.name} [{'/'.join(p.types)}, {p.rarity}]{used}")


if __name__ == "__main__":
    main()
