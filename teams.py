"""Best underground teams per biome: the best alone, then A and B with no Pokémon in two teams (once a day).

  uv run teams.py  # Then uv run export.py: the page shows them atop each biome.

A fight is 1v1: the game sends the living member with the best matchup (auto-switch), HP
carries over, a member fainting mid-fight hands over to the next best, camps heal and revive
everyone, and the run ends when all three have fainted. A member's cost against an opponent
is the share of its HP that the fight takes; a team is scored by how deep it gets from floor
100 (every opponent level 100, stats +0.7%/floor, +0.2% from 200), over fixed random runs.
The best team is each biome's own, repeats allowed. The six A teams maximize their total floors
together; the six B teams then do the same with the Pokémon left.
"""

import json
import random
import sys
from concurrent.futures import ProcessPoolExecutor
from dataclasses import replace
from pathlib import Path

import scorer as sc
from data_loader import load_data

START, FLOORS, CAMP = 100, 500, 0.17  # Game: UNDERGROUND START_FLOORS, FLOORS, CAMP.
FOE_DAMAGE = 0.9  # Game: ENEMY_DAMAGE.trainer (underground fights are trainer nodes).
BAND = 50  # Floors sharing one cost table.
POOL_TOP, POOL_SPECIALISTS = 40, 2  # Candidates: best on average, plus best per opponent, megas apart.
SEARCH_RUNS, FINAL_RUNS = 300, 2000


def clash(a: str, b: str, rules: dict) -> bool:
    """Whether two Pokémon (ids) can't be in the same team. rules (data/rules.json, from the game's
    team editor): one mega per team (its base species is another Pokémon), one form per `single`
    group, base form included, and the `apart` pairs."""
    if a in rules["mega"] or b in rules["mega"]:
        return a in rules["mega"] and b in rules["mega"]
    group = a.split("-")[0]
    return (group in rules["single"] and group == b.split("-")[0]) or any(
        x == r and y in apart for r, apart in rules["apart"] for x, y in ((a, b), (b, a)))


def stat_mult(floor: int) -> float:
    """Game: UNDERGROUND.FOE_RANKS, one rank (x1.15) every 50 floors from 100, up to 5, then +1% a floor."""
    # ponytail: between two ranks the game draws one at random (guards take the higher); this is the
    # smooth mean. The extra fights past floor 250 aren't counted: runs from 100 at rank 0 end before.
    return sc.RANK_STAT ** min(sc.RANK_MAX, max(0, floor - 100) / 50) * (1 + max(0, floor - 100 - 50 * sc.RANK_MAX) * 0.01)


def cost(m: sc.Pokemon, o: sc.Pokemon) -> float:
    """Share of m's HP spent beating o: hits taken (one fewer when m moves first) plus status
    damage (scorer.taken), over HP. m's lost turns (sleep, paralysis, freeze, confusion)
    stretch the fight."""
    best, dealt = sc.best_attack(m, o, defender_candidate=False)
    _, rates = sc.status_rates(m, o, best)
    rounds = min(sc.rounds_to_ko(sc.MEAN_ROLL * dealt / sc.battle_hp(o), rates), sc.MAX_ROUNDS)
    hit, status, lost = sc.taken(o, m)
    turns = max(1, rounds) / (1 - lost)
    mine, theirs = m.combat_stats().speed, o.combat_stats(candidate=False).speed
    first = 1 if mine > theirs else 0.5 if mine == theirs else 0
    # ponytail: status stat drops (burn Atk, sleep Def... -25%) aren't counted.
    return ((turns - first) * FOE_DAMAGE * hit + turns * status) / sc.battle_hp(m, candidate=True)


def runs(n: int, wild: int, guards: int, seed: int) -> list[list[tuple[int, bool, int]]]:
    """Per run, per floor: (wild opponent, camp after it, guard opponent or -1)."""
    rng = random.Random(seed)
    return [[(rng.randrange(wild), rng.random() < CAMP, rng.randrange(guards) if f % 10 == 0 else -1)
             for f in range(START, FLOORS + 1)] for _ in range(n)]


def depth(team: tuple[int, ...], costs: list, plan: list, n_wild: int) -> float:
    """Mean floors cleared. costs[band][member][opponent]; guards follow the wild ones."""
    total = 0
    for run in plan:
        hp = [1.0] * len(team)
        cleared = 0
        for i, (w, camp, g) in enumerate(run):
            table = costs[i // BAND]
            for o in ((w,) if g < 0 else (w, n_wild + g)):
                if o != w:  # Guard floor: a camp heals before the guard.
                    hp = [1.0] * len(team)
                c = [table[m][o] for m in team]
                left = 1.0  # Share of the opponent's HP still to take.
                while True:
                    alive = [k for k in range(len(team)) if hp[k] > 0]
                    if not alive:
                        break
                    k = min(alive, key=c.__getitem__)  # ponytail: game's pick ignores status; its +0.1 stickiness too.
                    need = c[k] * left
                    if hp[k] > need:
                        hp[k] -= need
                        left = 0
                        break
                    left -= hp[k] / c[k]
                    hp[k] = 0
                if left:
                    break
            else:
                cleared += 1
                if camp:
                    hp = [1.0] * len(team)
                continue
            break
        total += cleared
    return total / len(plan)


def search(job) -> dict[tuple[int, ...], float]:
    """Single swaps until none helps, from a greedy team (floor-200 band's mean min cost) and
    from each start, never using `banned`. Returns every team tried with its depth."""
    prep, starts, banned = job
    costs, plan, n_wild, clashes = prep["costs"], prep["plan"], prep["wild"], prep["clashes"]
    pool = [p for p in prep["pool"] if p not in banned]
    mid = costs[min(len(costs) - 1, (200 - START) // BAND)]
    n = len(mid[pool[0]])
    tried: dict[tuple[int, ...], float] = {}
    legal = lambda team: not any((a, b) in clashes for a in team for b in team)

    def score(team: list[int]) -> float:
        key = tuple(sorted(team))
        if key not in tried:
            tried[key] = depth(key, costs, plan, n_wild)
        return tried[key]

    def fill(team: list[int]) -> list[int]:  # Greedy completion to 3 members.
        kept: list[int] = []
        for m in team:
            if m in pool and len(kept) < 3 and legal(kept + [m]):
                kept.append(m)
        while len(kept) < 3:
            kept.append(min((p for p in pool if p not in kept and legal(kept + [p])),
                            key=lambda p: sum(min(mid[m][o] for m in kept + [p]) for o in range(n))))
        return kept

    for team in [fill([]), *(fill(list(t)) for t in starts)]:
        best = score(team)
        improved = True
        while improved:
            improved = False
            for slot in range(3):
                for p in pool:
                    trial = team[:slot] + [p] + team[slot + 1:]
                    if p not in team and legal(trial) and score(trial) > best:
                        team, best, improved = trial, tried[tuple(sorted(trial))], True
    return tried


def pick(tried: list[dict], top: int = 150) -> list[tuple[int, ...]]:
    """One team per biome, no shared member, highest total depth (branch and bound)."""
    lists = [sorted(t.items(), key=lambda kv: -kv[1])[:top] for t in tried]
    rest = [sum(l[0][1] for l in lists[i + 1:]) for i in range(len(lists))]
    best: list = [-1.0, None]

    def dfs(i: int, used: frozenset, total: float, chosen: list) -> None:
        if i == len(lists):
            if total > best[0]:
                best[:] = [total, list(chosen)]
            return
        for team, d in lists[i]:
            if total + d + rest[i] <= best[0]:
                break  # Sorted: no later team can do better.
            if used.isdisjoint(team):
                dfs(i + 1, used | set(team), total + d, chosen + [team])

    dfs(0, frozenset(), 0.0, [])
    if best[1] is None:
        raise ValueError("no disjoint teams among the candidates")
    return best[1]


def assign(ex, preps: list[dict], banned: set[int], starts: list[list]) -> list[tuple[int, ...]]:
    """Alternate: each biome searches with the others' members banned; then the best disjoint
    combination of every team tried so far is picked; until the picks stop changing."""
    tried: list[dict] = [{} for _ in preps]
    picks: list | None = None
    while True:
        jobs = [(prep, starts[b] + ([picks[b]] if picks else []),
                 banned | ({m for j, t in enumerate(picks) if j != b for m in t} if picks else set()))
                for b, prep in enumerate(preps)]
        for b, found in enumerate(ex.map(search, jobs)):
            tried[b].update(found)
        new = pick(tried)
        if new == picks:
            return picks
        picks = new


def prepare(biome_id: str) -> dict:
    data = load_data(Path(__file__).parent / "data")
    roster = list(data.pokemon)
    types, guards = data.biomes[biome_id], data.guards[biome_id]
    wild = [p for p in roster if sc.eligible_underground(p, types)]
    foes = lambda k: ([replace(o, stats=o.stats.scaled(k)) for o in wild]
                      + [replace(g, stats=g.stats.scaled(k * sc.GUARD_STAT_MULT)) for g in guards])
    weight = [(1 - 1 / 11) / len(wild)] * len(wild) + [1 / 11 / len(guards)] * len(guards)

    # Baseline: the page's 1-by-1 score, (offense + defense) / 2.
    grades = sc.normalize_scores([sc.underground_scores(c, types, roster, guards) for c in roster])
    by_score = sorted(range(len(roster)), key=lambda i: -(grades[i].offense + grades[i].defense))

    # Pool, pruned at floor 100: best mean cost, each opponent's cheapest answers, best scores.
    base = [[cost(m, o) for o in foes(1)] for m in roster]
    mean = [sum(w * c for w, c in zip(weight, row)) for row in base]
    rules = json.loads((Path(__file__).parent / "data" / "rules.json").read_text(encoding="utf-8"))
    pool = set(by_score[:12])
    for mega in (False, True):  # One mega per team: megas must not crowd the others out of the pool.
        group = [i for i, p in enumerate(roster) if (p.id in rules["mega"]) == mega]
        pool |= set(sorted(group, key=mean.__getitem__)[:POOL_TOP // (2 if mega else 1)])
        for o in range(len(weight)):
            pool |= set(sorted(group, key=lambda m: base[m][o])[:POOL_SPECIALISTS // (2 if mega else 1)])
    pool = sorted(pool)

    costs = []  # Per 50-floor band, costs at its middle floor (pool members only).
    for lo in range(START, FLOORS + 1, BAND):
        opp = foes(stat_mult(lo + BAND // 2))
        costs.append({m: [cost(roster[m], o) for o in opp] for m in pool})
    clashes = {(a, b) for a in pool for b in pool if a != b and clash(roster[a].id, roster[b].id, rules)}
    return {"id": biome_id, "types": types, "wild": len(wild), "pool": pool, "costs": costs, "clashes": clashes,
            "plan": runs(SEARCH_RUNS, len(wild), len(guards), seed=1),
            "final": runs(FINAL_RUNS, len(wild), len(guards), seed=2),
            "by_score": by_score[:12]}


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    data = load_data(Path(__file__).parent / "data")
    names = [p.name for p in data.pokemon]
    with ProcessPoolExecutor() as ex:
        preps = list(ex.map(prepare, data.biomes))
        seeds = lambda prep, skip: (lambda r: [r[:3], r[3:6]])([m for m in prep["by_score"] if m not in skip])
        a = assign(ex, preps, set(), [seeds(p, set()) for p in preps])
        used = {m for t in a for m in t}
        b = assign(ex, preps, used, [seeds(p, used) for p in preps])
        # Repeats allowed: searched from the A team too, so it's never worse than A.
        best = [max(found, key=found.get) for found in
                ex.map(search, [(p, seeds(p, set()) + [list(t)], set()) for p, t in zip(preps, a)])]
    total = {"best": 0.0, "A": 0.0, "B": 0.0}
    for prep, tbest, ta, tb in zip(preps, best, a, b):
        print(f"{prep['id']} {'/'.join(prep['types'])}: floors cleared from {START}")
        for label, t in (("best", tbest), ("A", ta), ("B", tb)):
            d = depth(t, prep["costs"], prep["final"], prep["wild"])
            total[label] += d
            print(f"  {label:>4} {d:5.1f}  {', '.join(names[m] for m in t)}")
    print(f"total: best {total['best']:.1f}, A {total['A']:.1f}, B {total['B']:.1f} floors")
    ids = lambda t: [data.pokemon[m].id for m in t]
    out = {prep["id"]: {"best": ids(tbest), "teams": [ids(ta), ids(tb)]} for prep, tbest, ta, tb in zip(preps, best, a, b)}
    (Path(__file__).parent / "data" / "teams.json").write_text(json.dumps(out, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
