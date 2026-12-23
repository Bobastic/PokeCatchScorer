"""Precompute every ranking into docs/scores.js for docs/index.html (run scrape.py first).

  uv run export.py
"""

import json
import math
import random
import re
import subprocess
import time
import tomllib
from base64 import b64encode
from collections import Counter
from dataclasses import replace
from datetime import date
from pathlib import Path
from statistics import median

import scorer as sc
import teams as tm
from cache import each
from data_loader import GameData, level_100_stats, load_data, read

ROOT = Path(__file__).parent
CHAPTER_RUNS = 200  # Giant Chasm tab: random runs for the carry's deaths.
# Team builders: costs fit a byte on a log scale between these two (0: below the first), 3% a step.
COST_LOW, COST_HIGH = 0.005, 20
BUILD_FLOORS = 130  # Factory floors simulated: no team gets that far.
SCALE_SAMPLE = 45  # Pokémon measured to scale costs by floor.


def version() -> str:
    """pyproject.toml's version, then one minor per feat: commit and one patch per fix:/style:/perf:/refactor: since it was set."""
    base = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
    git = lambda *args: subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, encoding="utf-8", check=True).stdout
    since = git("log", "-1", "--format=%H", "-G^version = ", "--", "pyproject.toml").strip()
    return bump(base, git("log", "--reverse", "--format=%s", f"{since}..HEAD").splitlines())


def bump(base: str, subjects: list[str]) -> str:
    major, minor, patch = map(int, base.split("."))
    for subject in subjects:
        if re.match(r"feat\b", subject):
            minor, patch = minor + 1, 0
        elif re.match(r"(fix|style|perf|refactor)\b", subject):
            patch += 1
    return f"{major}.{minor}.{patch}"


def sig(x: float) -> float:
    return float(f"{x:.4g}")  # Infinity stays Infinity: valid in a .js file.


def grades(**columns: list[float]) -> dict:
    """Raw scores per grade (o, d, s) to the page's grades, with the medians they compare to."""
    return {k: [round(g, 1) for g in sc.normalize(values)] for k, values in columns.items()} | {
        "med": [sig(sc.roster_median(values)) for values in columns.values()]}


class Exporter:
    """One method per section of the page's data. The formats are read by docs/index.html."""

    def __init__(self, data: GameData):
        self.data, self.roster = data, list(data.pokemon)
        self.index = {p.id: i for i, p in enumerate(self.roster)}
        self.raw = {r["id"]: r for r in read("pokemon")}  # Display-only fields the scorer doesn't need.
        self.rules = read("rules")
        self.moves: dict[str, int] = {}  # Move name -> index, to keep the file small.
        self.teams, self.candy_teams, _ = tm.best_teams(data, self.rules)

    def mv(self, name: str | None) -> int:
        return self.moves.setdefault(name, len(self.moves)) if name else -1

    def fights(self) -> tuple[list[dict], list[dict]]:
        """(bosses, mega raids)."""
        bosses, raids = [], []
        mv = self.mv
        for boss in sorted(self.data.bosses, key=lambda p: self.raw[p.id]["dex"]):
            info, species = self.data.boss_info[boss.id], self.raw[boss.id]["species"]
            scores = each(sc.boss_scores, self.roster, boss=boss, info=info)
            (raids if info.raid else bosses).append({
                "id": boss.id, "region": next(name for name, hi in self.rules["regions"] if species <= hi),
                "hp": info.hp, "bhp": round(sc.boss_hp(boss, info)),
                "counter": mv(info.counter and info.counter.name), "burst": mv(info.burst and info.burst.name),
                **grades(o=[s.offense for s in scores], d=[s.defense for s in scores]),
                "x": [[mv(s.best_move), sig(s.hit), [mv(n) for n in s.status_moves], sig(s.status_share), sig(s.offense),
                       mv(s.targeted_move), round(s.targeted_damage), mv(s.counter_move), round(s.counter_damage),
                       mv(s.burst_move), round(s.burst_damage), sig(s.defense),
                       sig(s.dot), sig(s.para), sig(s.lock), sig(s.confused)] for s in scores]})
        return bosses, raids

    def pool(self, opponents: list, weights: list | None, with_speed: bool = False) -> dict:
        shared = {"with_speed": True} if with_speed else {}
        scores = each(sc.pool_scores, self.roster, opponents=opponents, weights=weights, **shared)
        at = [self.index[o.id] for o in opponents]
        guard = [int(o.stats != self.roster[i].stats) for o, i in zip(opponents, at)]
        top = lambda pairs: [[at[j], sig(v), guard[j]] for j, v in pairs]
        speed = {"s": [s.speed for s in scores]} if with_speed else {}
        return {**grades(o=[s.offense for s in scores], d=[s.defense for s in scores], **speed),
                "x": [[sig(s.rounds), round(s.incoming), top(s.slowest), top(s.hardest), sig(s.speed or 0)] for s in scores]}

    def biomes(self) -> list[dict]:
        names, n = {r["id"]: r["name"] for r in read("biomes")}, len(self.roster)
        member = lambda i: i if i < n else ~(i - n)  # A non-shiny twin: ~index (negative).
        out = []
        for biome_id, types in self.data.biomes.items():
            guards = self.data.guards[biome_id]
            opponents, weights = sc.underground_pool(self.roster, types, guards)
            best, *teams = ([member(i) for i in team] for team in self.teams[biome_id])
            out.append({"id": biome_id, "name": names[biome_id], "types": types, "guards": [g.id for g in guards],
                        "opponents": len(opponents) - len(guards), "best": best, "teams": teams, **self.pool(opponents, weights)})
        return out

    def candy(self) -> list[dict]:
        out = []
        for kind in sc.TYPE_CHART:
            opponents, weights = sc.underground_pool(self.roster, (kind,))
            out.append({"types": [kind], "opponents": len(opponents), "best": self.candy_teams[kind], **self.pool(opponents, weights)})
        return out

    def tower(self) -> dict:
        opponents, weights = sc.tower_pool(self.roster)
        return {"opponents": len(opponents), **self.pool(opponents, weights, with_speed=True)}

    def builder(self, candy: list[dict]) -> dict:
        """What the page's team builders simulate with (notes/scoring.md): one table of costs, for a rank-5 member against
        every wild opponent at Factory floor CANDY_MID, then every guard in the underground band of floor MID; and the
        factors that take them to each Factory type's blocks of floors, each biome's bands, and non-shiny twins."""
        members, wild = [sc.ranked(p) for p in self.roster], tm.candy_wild(self.roster)
        guard_ids = {g.id for guards in self.data.guards.values() for g in guards}
        guards = [p for p in self.roster if p.id in guard_ids]
        n, width = len(wild), len(wild) + len(guards)
        strong = [g.scaled(sc.GUARD_STAT_MULT) for g in guards]
        bands, mid = (tm.FLOORS + 1 - tm.START) // tm.BAND, (tm.MID - tm.START) // tm.BAND
        band = [[o.scaled(tm.stat_mult(tm.START + b * tm.BAND + tm.BAND // 2)) for o in wild + strong] for b in range(bands)]
        costs = [w + g for w, g in zip(tm.candy_costs(members, wild), each(tm.cost_row, members, foes=band[mid][n:]))]

        total = [sum(c["o"][i] + c["d"][i] for c in candy) for i in range(len(self.roster))]
        sample = sorted(range(len(self.roster)), key=total.__getitem__)[-SCALE_SAMPLE:]
        base = [costs[i] for i in sample]
        # ponytail: one median factor per pool and stretch of floors, not a table each (0.4 MB). It ranks a second
        # member onwards like the full tables, but a lone Pokémon's Factory floor can be far off (scoring.md).
        factor = lambda rows, cols, at=0, ref=base: sig(median(
            row[at + k] / r[k] for row, r in zip(rows, ref) for k in cols if 0.02 < r[k] < 3))
        floors = range(1, BUILD_FLOORS, tm.CANDY_STEP)
        high = each(tm.cost_row, [members[i] for i in sample], foes=[tm.candy_foe(o, f + 2) for f in floors for o in wild])
        scale = {kind: [factor(high, [k for k, o in enumerate(wild) if kind in o.types], b * n) for b in range(len(floors))]
                 for kind in sc.TYPE_CHART}
        deep = each(tm.cost_row, [members[i] for i in sample], foes=[o for foes in band for o in foes])
        shiny = [(i, row[mid * width:(mid + 1) * width]) for i, row in zip(sample, deep) if members[i].shiny_eligible]
        plain = each(tm.cost_row, [replace(members[i], shiny_eligible=False) for i, _ in shiny], foes=band[mid])
        biomes = {}
        for biome_id, types in self.data.biomes.items():
            mine = {g.id for g in self.data.guards[biome_id]}
            w = [k for k, o in enumerate(wild) if set(o.types) & set(types)]
            g = [n + k for k, o in enumerate(guards) if o.id in mine]
            biomes[biome_id] = {"wild": [factor(deep, w, b * width) for b in range(bands)],
                                "guard": [factor(deep, g, b * width) for b in range(bands)],
                                "plain": factor(plain, w + g, ref=[row for _, row in shiny])}
        return {"foes": [self.index[o.id] for o in wild], "guards": [self.index[o.id] for o in guards],
                "low": COST_LOW, "high": COST_HIGH, "scale": scale, "biomes": biomes,
                "size": tm.CANDY_TEAM, "block": tm.CANDY_BLOCK, "step": tm.CANDY_STEP,
                "start": tm.START, "band": tm.BAND, "camp": tm.CAMP, "extra": [tm.EXTRA_FROM, tm.EXTRA_TO, tm.EXTRA_MAX],
                "rules": {k: self.rules[k] for k in ("mega", "single", "apart")},
                "cost": b64encode(bytes(cost_byte(c) for row in costs for c in row)).decode()}

    def chasm(self) -> dict:
        ch = read("chasm")
        extra = {e["id"]: sc.Pokemon(e["id"], e["name"], tuple(e["types"]), level_100_stats(e["base_stats"]), (), "common", False)
                 for e in ch["extra"]}
        foe = lambda pid: self.roster[self.index[pid]] if pid in self.index else extra[pid]
        counts = Counter()
        for stretch in ch["fights"]:
            for pid, n in stretch:
                counts[pid] += n
        fights = [(foe(pid), n) for pid, n in counts.most_common()]
        at = {o.id: k for k, (o, _) in enumerate(fights)}
        rng = random.Random(0)  # The same runs for everyone, so they compare fairly.
        draw = lambda st: rng.choices([at[pid] for pid, _ in st], [n for _, n in st],
                                      k=int(t := sum(n for _, n in st)) + (rng.random() < t % 1)) if st else []
        plan = [[draw(st) for st in ch["fights"]] for _ in range(CHAPTER_RUNS)]
        team = [foe(pid).scaled(lv / 100, hp=sc.GYM_HP_MULT * ch.get("power", 1)) for pid, lv in ch["team"]]
        gym = list(range(len(fights), len(fights) + len(team)))  # After the last heal's opponents.
        rows = []
        for times in each(sc.chapter_time, self.roster, opponents=[o for o, _ in fights] + team):
            t, cost, _ = zip(*times)
            wild, boss = t[:len(fights)], t[len(fights):]
            deaths = sc.chapter_deaths(cost, [run[:-1] + [run[-1] + gym] for run in plan])
            # Where it loses the most time: count x actions beyond the 1-action best case.
            slow = sorted((k for k, (o, _) in enumerate(fights) if o.id in self.index), key=lambda k: -fights[k][1] * (wild[k] - 1))[:3]
            rows.append([sig(sum(n * x for (_, n), x in zip(fights, wild)) + sum(boss) + sc.WIPE_ACTIONS * deaths), sig(sum(boss)),
                         [[self.index[fights[k][0].id], sig(wild[k]), sig(fights[k][1])] for k in slow], sig(deaths)])
        return {"name": ch["name"], "leader": ch["leader"], "first": ch["first"], "rank": sc.RANK_MAX, "wipe": sc.WIPE_ACTIONS,
                "opponents": round(sum(n for _, n in fights), 1), "team": [self.index[pid] for pid, _ in ch["team"]],
                **grades(o=[1 / r[0] for r in rows]), "x": rows}

    def league(self) -> list[dict]:
        out = []
        for g in read("league"):
            hp = sc.GYM_HP_MULT * g["power"] * max(1, sc.BOSS_TEAM / len(g["team"])) ** sc.GYM_TEAM_EXP
            at = [self.index[pid] for pid in g["team"]]
            team = [self.roster[i].scaled(sc.RANK_STAT ** sc.RANK_MAX, hp=hp) for i in at]
            rows = each(sc.chapter_time, self.roster, opponents=team, foe_damage=sc.GYM_DAMAGE * g["power"], resist=sc.ELITE_RESIST)
            actions = [sum(a for a, _, _ in t) for t in rows]
            defense = [len(t) / sum(harm for _, _, harm in t) for t in rows]
            out.append({"region": g["region"], "name": g["leader"], "types": [g["type"]], "champion": g["champion"], "team": at,
                        **grades(o=[1 / a for a in actions], d=defense),
                        "x": [[round(a, 1), [float(f"{cost:.3g}") for _, cost, _ in t], sig(1 / d)]
                              for t, a, d in zip(rows, actions, defense)]})
        return out

    def payload(self) -> dict:
        bosses, raids = self.fights()
        candy, league = self.candy(), self.league()
        zone = [m for info in self.data.boss_info.values() for m in (info.counter, info.burst) if m]
        known = {m.name: m for m in [*zone, *(m for p in self.roster for m in p.moves)]}  # Every move a name can refer to.
        pokemon = [{"id": p.id, "name": p.name, "dex": self.raw[p.id]["dex"], "box": self.raw[p.id]["sprite_bounds"],
                    "types": p.types, "rarity": p.rarity, "hp": round(p.combat_stats().hp), "shiny": p.shiny_eligible,
                    "stats": [round(v) for v in vars(p.stats).values()],
                    "mv": [self.mv(m.name) for m in p.moves]} for p in self.roster]
        return {
            "built": date.today().isoformat(), "version": version(),
            "k": {"use": sc.STATUS_MOVE_CHANCE, "tick": sc.BOSS_STATUS_TICK, "team": sc.BOSS_TEAM,
                  "counter": sc.COUNTER_MULT, "rage": sc.RAGE_HITS, "burst": sc.BOSS_TEAM / sc.RAGE_HITS * sc.BURST_MULT,
                  "guard": sc.GUARD_STAT_MULT, "fights": sc.FIGHTS_PER_GUARD, "block": sc.PARA_BLOCK,
                  "self": sc.CONFUSION_SELF_HIT},
            "pokemon": pokemon, "moves": list(self.moves),
            "mdata": [[m.type, round(m.power), m.category, m.status, sig(m.status_chance), sig(m.accuracy)]
                      for m in map(known.get, self.moves)],
            "chart": {a: [sorted(g) for g in groups] for a, groups in sc.TYPE_CHART.items()},
            "en": read("names-en"),
            "bosses": bosses, "raids": raids, "biomes": self.biomes(), "candy": candy, "build": self.builder(candy),
            "tower": self.tower(), "chasm": self.chasm(), "league": league,
            "regions": [[name, hi] for name, hi in self.rules["regions"] if any(g["region"] == name for g in league + bosses)],
        }


def cost_byte(c: float) -> int:
    return 0 if c < COST_LOW else 1 + round(254 * math.log(min(c, COST_HIGH) / COST_LOW) / math.log(COST_HIGH / COST_LOW))


def main() -> None:
    start, out = time.time(), ROOT / "docs" / "scores.js"
    # A script, not a JSON file: the page also opens from disk (file://), where it can't fetch.
    out.write_text("window.SCORES = " + json.dumps(Exporter(load_data()).payload(), ensure_ascii=False, separators=(",", ":")) + ";\n",
                   encoding="utf-8")
    print(f"{out} ({out.stat().st_size // 1024} KB, {time.time() - start:.0f}s)")


if __name__ == "__main__":
    main()
