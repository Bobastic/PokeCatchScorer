"""Precompute every ranking into docs/scores.js for docs/index.html (run scrape.py first).

  uv run export.py
Skipped when nothing it reads changed (the key in scores.js).
Opens with file://, no server: the data is a script, not a fetched JSON.
Besides grades, it exports each score's formula parts for the page's breakdown popup.
"""

import json
import math
import random
import time
import tomllib
from base64 import b64encode
from concurrent.futures import ProcessPoolExecutor
from datetime import date
from dataclasses import replace
from functools import partial
from pathlib import Path
from statistics import median

import scorer as sc
import teams as tm
from data_loader import fingerprint, level_100_stats, load_data

ROOT = Path(__file__).parent
CHAPTER_RUNS = 200  # Giant Chasm tab: random runs for the carry's deaths.
# Team builders: costs fit a byte on a log scale between these two (0: below the first), 3% a step.
COST_LOW, COST_HIGH = 0.005, 20
BUILD_FLOORS = 130  # Factory floors simulated: no team gets that far.
SCALE_SAMPLE = 45  # Pokémon measured to scale costs by floor.


def sig(x: float) -> float:
    return float(f"{x:.4g}")  # Infinity stays Infinity: valid in a .js file.


def grades(scores):
    out = {"o": [], "d": [], "med": [sig(sc.roster_median([getattr(s, k) for s in scores]))
                                     for k in ("offense", "defense", "speed") if getattr(scores[0], k, None) is not None]}
    for g in sc.normalize_scores(scores):
        out["o"].append(round(g.offense, 1))
        out["d"].append(round(g.defense, 1))
        if g.speed is not None:
            out.setdefault("s", []).append(round(g.speed, 1))
    return out


def cost_byte(c: float) -> int:
    return 0 if c < COST_LOW else 1 + round(254 * math.log(min(c, COST_HIGH) / COST_LOW) / math.log(COST_HIGH / COST_LOW))


def builder_costs(candidate: sc.Pokemon, foes: list[sc.Pokemon], rank: int, plain: bool = False) -> list[float]:
    """teams.cost of a candidate at this rank against each foe. plain: its non-shiny twin."""
    member = replace(candidate, stats=candidate.stats.scaled(sc.RANK_STAT ** rank), shiny_eligible=candidate.shiny_eligible and not plain)
    return [tm.cost(member, o) for o in foes]


def team_builder(roster: list, data, candy: list, score) -> dict:
    """What the page's team builders simulate with: one table of costs, against every wild opponent at Factory floor
    CANDY_MID, then every guard in the underground band of floor MID, all for a rank-5 member; and the factors that take them to each type of the
    day's blocks of floors, each biome's bands, and non-shiny twins."""
    wild = [p for p in roster if any(sc.eligible_underground(p, (kind,)) for kind in sc.TYPE_CHART)]
    guard_ids = {g.id for guards in data.guards.values() for g in guards}
    guards = [p for p in roster if p.id in guard_ids]
    bands, mid = (tm.FLOORS + 1 - tm.START) // tm.BAND, (tm.MID - tm.START) // tm.BAND
    mults = [tm.stat_mult(tm.START + b * tm.BAND + tm.BAND // 2) for b in range(bands)]
    scaled = lambda foes, k: [replace(o, stats=o.stats.scaled(k)) for o in foes]
    band = [scaled(wild, k) + scaled(guards, k * sc.GUARD_STAT_MULT) for k in mults]
    n, width = len(wild), len(wild) + len(guards)
    costs = [w + g for w, g in zip(score(builder_costs, foes=[tm.candy_foe(o, tm.CANDY_MID + 2) for o in wild], rank=sc.RANK_MAX),
                                   score(builder_costs, foes=band[mid][n:], rank=sc.RANK_MAX))]

    total = [sum(c["o"][i] + c["d"][i] for c in candy) for i in range(len(roster))]
    sample = sorted(range(len(roster)), key=total.__getitem__)[-SCALE_SAMPLE:]
    base = [costs[i] for i in sample]
    # ponytail: one median factor per pool and stretch of floors, not a table each (0.4 MB). It ranks a second
    # member onwards like the full tables, but a lone Pokémon's Factory floor can be far off (scoring.md).
    factor = lambda rows, cols, at=0, ref=base: sig(median(
        row[at + k] / r[k] for row, r in zip(rows, ref) for k in cols if 0.02 < r[k] < 3))
    floors = range(1, BUILD_FLOORS, tm.CANDY_STEP)
    high = score(builder_costs, foes=[tm.candy_foe(o, f + 2) for f in floors for o in wild], rank=sc.RANK_MAX, only=sample)
    scale = {kind: [factor(high, [k for k, o in enumerate(wild) if kind in o.types], b * n) for b in range(len(floors))]
             for kind in sc.TYPE_CHART}
    deep = score(builder_costs, foes=[o for foes in band for o in foes], rank=sc.RANK_MAX, only=sample)
    twins = [i for i in sample if roster[i].shiny_eligible]
    plain = score(builder_costs, foes=band[mid], rank=sc.RANK_MAX, plain=True, only=twins)
    shiny = [row[mid * width:(mid + 1) * width] for row, i in zip(deep, sample) if roster[i].shiny_eligible]
    biomes = {}
    for biome_id, types in data.biomes.items():
        mine = {g.id for g in data.guards[biome_id]}
        w = [k for k, o in enumerate(wild) if set(o.types) & set(types)]
        g = [n + k for k, o in enumerate(guards) if o.id in mine]
        biomes[biome_id] = {"wild": [factor(deep, w, b * width) for b in range(bands)],
                            "guard": [factor(deep, g, b * width) for b in range(bands)],
                            "plain": factor(plain, w + g, ref=shiny)}
    rules = tm.load_rules()
    return {"foes": [roster.index(o) for o in wild], "guards": [roster.index(o) for o in guards], "low": COST_LOW, "high": COST_HIGH,
            "scale": scale, "size": tm.CANDY_TEAM, "block": tm.CANDY_BLOCK, "step": tm.CANDY_STEP,
            "biomes": biomes, "start": tm.START, "band": tm.BAND, "camp": tm.CAMP,
            "extra": [tm.EXTRA_FROM, tm.EXTRA_TO, tm.EXTRA_MAX],
            "rules": {k: rules[k] for k in ("mega", "single", "apart")},
            "cost": b64encode(bytes(cost_byte(c) for row in costs for c in row)).decode()}


def main() -> None:
    start = time.time()
    out = ROOT / "docs" / "scores.js"
    key = fingerprint(*(ROOT / f for f in ("export.py", "teams.py", "scorer.py", "data_loader.py", "pyproject.toml")),
                      *sorted((ROOT / "data").glob("*.json")))
    if out.exists() and f'"key":"{key}"' in out.read_text(encoding="utf-8"):
        return print("scores.js is up to date")
    data = load_data(ROOT / "data")
    roster = list(data.pokemon)
    pool_of_workers = ProcessPoolExecutor()
    # score(f, **args): f(candidate, **args) for the whole roster (or the indexes in only), over every core.
    score = lambda f, only=None, **args: list(pool_of_workers.map(
        partial(f, **args), roster if only is None else [roster[i] for i in only], chunksize=32 if only is None else 1))
    index = {p.id: i for i, p in enumerate(roster)}
    moves = {}  # Move name -> index, to keep the file small.
    zone = [m for info in data.boss_info.values() for m in (info.counter, info.burst) if m]
    known = {m.name: m for m in [*zone, *(m for p in roster for m in p.moves)]}  # Every move a name can refer to.
    mv = lambda name: moves.setdefault(name, len(moves)) if name else -1
    # Display-only fields the scorer doesn't need.
    raw = {r["id"]: r for r in json.loads((ROOT / "data" / "pokemon.json").read_text(encoding="utf-8"))}
    biome_names = {r["id"]: r["name"] for r in json.loads((ROOT / "data" / "biomes.json").read_text(encoding="utf-8"))}
    regions = json.loads((ROOT / "data" / "rules.json").read_text(encoding="utf-8"))["regions"]
    region_of = lambda species: next(name for name, hi in regions if species <= hi)

    bosses, raids = [], []
    for boss in sorted(data.bosses, key=lambda p: raw[p.id]["dex"]):
        info = data.boss_info[boss.id]
        scores = score(sc.boss_scores, boss=boss, info=info)
        (raids if info.raid else bosses).append({"id": boss.id, "region": region_of(raw[boss.id]["species"]), "hp": info.hp, "bhp": round(sc.boss_hp(boss, info)),
                       "counter": mv(info.counter and info.counter.name), "burst": mv(info.burst and info.burst.name),
                       **grades(scores),
                       # [best move, hit share, [status moves], share of turns on them, offense,
                       #  targeted move, damage, counter move, damage, burst move, damage, defense,
                       #  share of rounds the boss is burned/poisoned, paralysed, asleep/frozen, confused]
                       "x": [[mv(s.best_move), sig(s.hit), [mv(n) for n in s.status_moves], sig(s.status_share), sig(s.offense),
                              mv(s.targeted_move), round(s.targeted_damage), mv(s.counter_move),
                              round(s.counter_damage), mv(s.burst_move), round(s.burst_damage), sig(s.defense), sig(s.dot), sig(s.para), sig(s.lock), sig(s.confused)]
                             for s in scores]})

    # Pools: [geometric mean rounds to KO, geometric mean damage taken, slowest KOs, hardest hitters, share outsped (tower)];
    # each top 3 is [[opponent index, value, guard?], ...].
    def pool(s):
        top = lambda pairs: [[index[o.id], sig(v), int(o.stats != roster[index[o.id]].stats)] for o, v in pairs]
        return [sig(s.rounds), round(s.incoming), top(s.slowest), top(s.hardest), sig(s.speed or 0)]

    teams_file = ROOT / "data" / "teams.json"  # From teams.py: {best, teams: [A, B]} per biome; candy: {type: best}.
    teams = json.loads(teams_file.read_text(encoding="utf-8")) if teams_file.exists() else {}
    member = lambda t: ~index[t[1:]] if t.startswith("~") else index[t]  # Non-shiny twin: ~index (negative).
    biomes = []
    for biome_id, types in data.biomes.items():
        guards = data.guards.get(biome_id, ())
        scores = score(sc.underground_scores, biome_types=types, roster=roster, guards=guards)
        biomes.append({"id": biome_id, "name": biome_names[biome_id], "types": types,
                       "guards": [g.id for g in guards], "opponents": scores[0].opponents, **grades(scores),
                       "best": [member(t) for t in teams.get(biome_id, {}).get("best", [])],
                       "teams": [[member(t) for t in team] for team in teams.get(biome_id, {}).get("teams", [])],
                       "x": [pool(s) for s in scores]})

    candy = []  # Candy Factory: the underground's species rule on one type, no guards. Same grades at any equal rank.
    for kind in sc.TYPE_CHART:
        scores = score(sc.underground_scores, biome_types=(kind,), roster=roster)
        candy.append({"types": [kind], "opponents": scores[0].opponents, **grades(scores),
                      "best": [index[t] for t in teams.get("candy", {}).get(kind, [])], "x": [pool(s) for s in scores]})

    build = team_builder(roster, data, candy, score)

    opponents, weights = sc.tower_pool(roster)
    scores = score(sc.tower_scores, opponents=opponents, weights=weights)
    tower = {"opponents": len(opponents), **grades(scores), "x": [pool(s) for s in scores]}

    # Chapter tab (scrape.py: data/chasm.json): actions to clear one run, rank-5 solo carry.
    ch = json.loads((ROOT / "data" / "chasm.json").read_text(encoding="utf-8"))
    extra = {e["id"]: sc.Pokemon(e["id"], e["name"], tuple(e["types"]), level_100_stats(e["base_stats"]), (), "common", False)
             for e in ch["extra"]}
    foe = lambda pid: roster[index[pid]] if pid in index else extra[pid]
    flat: dict[str, float] = {}
    for stretch in ch["fights"]:
        for pid, n in stretch:
            flat[pid] = flat.get(pid, 0) + n
    fights = [(foe(pid), n) for pid, n in sorted(flat.items(), key=lambda kv: -kv[1])]
    at = {o.id: k for k, (o, _) in enumerate(fights)}
    rng = random.Random(0)  # Fixed runs (opponent indexes per stretch between heals), shared by everyone.
    draw = lambda st: rng.choices([at[pid] for pid, _ in st], [n for _, n in st],
                                  k=int(t := sum(n for _, n in st)) + (rng.random() < t % 1)) if st else []
    plan = [[draw(st) for st in ch["fights"]] for _ in range(CHAPTER_RUNS)]
    gym_hp = sc.GYM_HP_MULT * ch.get("power", 1)
    team = [replace(o, stats=replace(s := o.stats.scaled(lv / 100), hp=s.hp * gym_hp))
            for o, lv in ((foe(pid), lv) for pid, lv in ch["team"])]
    gym = list(range(len(fights), len(fights) + len(team)))  # After the last heal's opponents.
    rows = []
    for times in score(sc.chapter_time, opponents=[o for o, _ in fights] + team):
        t, cost, _ = zip(*times)
        wild, boss = t[:len(fights)], t[len(fights):]
        deaths = sc.chapter_deaths(cost, [run[:-1] + [run[-1] + gym] for run in plan])
        # Where it loses the most time: count x actions beyond the 1-action best case.
        slow = sorted((k for k, (o, _) in enumerate(fights) if o.id in index), key=lambda k: -fights[k][1] * (wild[k] - 1))[:3]
        rows.append([sig(sum(n * x for (_, n), x in zip(fights, wild)) + sum(boss) + sc.WIPE_ACTIONS * deaths), sig(sum(boss)),
                     [[index[fights[k][0].id], sig(wild[k]), sig(fights[k][1])] for k in slow], sig(deaths)])
    speeds = [1 / r[0] for r in rows]
    chasm = {"name": ch["name"], "leader": ch["leader"], "first": ch["first"], "rank": sc.CARRY_RANK, "wipe": sc.WIPE_ACTIONS,
             "opponents": round(sum(n for _, n in fights), 1), "team": [index[pid] for pid, _ in ch["team"]],
             "o": [round(g, 1) for g in sc._normalize(speeds)], "med": [sig(sc.roster_median(speeds))], "x": rows}

    # League tab (scrape.py: data/league.json): each elite-league fight (tier 5: foes at rank 5)
    # soloed by a rank-5 Pokémon, healed before each. Offense: 1 / actions to beat the whole team;
    # defense: 1 / share of its HP an opponent takes per turn, averaged over the team.
    league = []
    for g in json.loads((ROOT / "data" / "league.json").read_text(encoding="utf-8")):
        hp = sc.GYM_HP_MULT * g["power"] * max(1, sc.BOSS_TEAM / len(g["team"])) ** sc.GYM_TEAM_EXP
        team = [replace(o, stats=replace(s := o.stats.scaled(sc.RANK_STAT ** sc.RANK_MAX), hp=s.hp * hp))
                for o in (roster[index[pid]] for pid in g["team"])]
        rows = score(sc.chapter_time, opponents=team, foe_damage=sc.GYM_DAMAGE * g["power"], resist=sc.ELITE_RESIST)
        offense = [1 / sum(a for a, _, _ in t) for t in rows]
        defense = [len(t) / sum(harm for _, _, harm in t) for t in rows]
        league.append({"region": g["region"], "name": g["leader"], "types": [g["type"]], "champion": g["champion"],
                       "team": [index[pid] for pid in g["team"]], "o": [round(x, 1) for x in sc._normalize(offense)],
                       "d": [round(x, 1) for x in sc._normalize(defense)],
                       "med": [sig(sc.roster_median(offense)), sig(sc.roster_median(defense))],
                       # [actions, [share of its HP each foe takes], mean share per turn]
                       "x": [[round(sum(a for a, _, _ in t), 1), [float(f"{cost:.3g}") for _, cost, _ in t], sig(1 / d)]
                             for t, d in zip(rows, defense)]})

    pool_of_workers.shutdown()
    payload = {
        "key": key,
        "built": date.today().isoformat(),
        "version": tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["version"],
        # Game constants shown in the formulas.
        "k": {"use": sc.STATUS_MOVE_CHANCE, "tick": sc.BOSS_STATUS_TICK, "team": sc.BOSS_TEAM,
              "counter": sc.COUNTER_MULT, "rage": sc.RAGE_HITS, "burst": sc.BOSS_TEAM / sc.RAGE_HITS * sc.BURST_MULT,
              "guard": sc.GUARD_STAT_MULT, "fights": sc.FIGHTS_PER_GUARD, "block": sc.PARA_BLOCK,
              "self": sc.CONFUSION_SELF_HIT},
        "pokemon": [{"id": p.id, "name": p.name, "dex": raw[p.id]["dex"], "box": raw[p.id]["sprite_bounds"],
                     "types": p.types, "rarity": p.rarity, "hp": round(p.combat_stats().hp), "shiny": p.shiny_eligible,
                     "stats": [round(v) for v in vars(p.stats).values()],  # Level 100, before the shiny bonus.
                     "mv": [mv(m.name) for m in p.moves]}  # Learn order.
                    for p in roster],
        "moves": list(moves),
        # Per move: [type, power, category, status, status chance, accuracy], for the popup and row tags.
        "mdata": [[m.type, round(m.power), m.category, m.status, sig(m.status_chance), sig(m.accuracy)]
                  for m in map(known.get, moves)],
        # Attacking type: [super-effective targets, resisted targets, immune targets], for the type chip popup.
        "chart": {a: [sorted(g) for g in groups] for a, groups in sc.TYPE_CHART.items()},
        "en": json.loads((ROOT / "data" / "names-en.json").read_text(encoding="utf-8")),  # French -> English names.
        "bosses": bosses, "raids": raids, "biomes": biomes, "candy": candy, "build": build, "tower": tower, "chasm": chasm, "league": league,
        # Boss region tags: [name, last dex], the game's regions that have bosses or league fights.
        "regions": [[name, hi] for name, hi in regions if any(g["region"] == name for g in league + bosses)],
    }
    out.write_text("window.SCORES = " + json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + ";\n",
                   encoding="utf-8")
    print(f"{out} ({out.stat().st_size // 1024} KB, {time.time() - start:.0f}s)")


if __name__ == "__main__":
    main()
