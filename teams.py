"""Best underground teams per biome and best Candy Factory team per type of the day (notes/scoring.md).

  uv run teams.py  # Prints them with the floors they reach. export.py puts them on the page.
"""

import random
import sys
from dataclasses import replace
from math import inf

import scorer as sc
from cache import each, once
from data_loader import GameData, load_data, read

START, CAMP = 150, 0.17  # Game: UNDERGROUND START_FLOORS (its deepest), CAMP. Asserted in scrape.py, like the next two.
FOE_RANKS_FROM, FOE_RANKS_EVERY, FOE_RANKS_AFTER = 100, 50, 0.01  # Game: FOE_RANKS.
EXTRA_FROM, EXTRA_TO, EXTRA_MAX = 250, 400, 2  # Game: EXTRA_FIGHTS.
FIRST, FLOORS = 275, 449  # Simulated floors: good teams always clear the ones before (the best fall from 320 on), and never reach the last.
BAND = 25  # Floors sharing one cost table.
MID = 325  # Around where good teams fall: the pool and the greedy start are judged there.
POOL_TOP, POOL_SPECIALISTS = 40, 2  # Candidates: best on average, plus best per opponent, megas apart.
SEEDS = 12  # Best by the page's score: in the pool whatever their costs, and the searches start from them.
SEARCH_RUNS, FINAL_RUNS = 150, 1000
FINALISTS = 20  # The search's best teams, compared again over the final runs.

# Candy Factory. Game: CANDY_RUN, asserted in scrape.py.
CANDY_TEAM, CANDY_SIZE, CANDY_STEP = 6, 6, 5  # TEAM, SIZE (foes per floor), STEP (a heal instead of a fight).
CANDY_BLOCK = CANDY_SIZE * (CANDY_STEP - 1)  # Fights between two heals.
CANDY_LEVELS = (80, 56)  # CURVE: foes' level on floor 1, then the floor where they reach 100.
CANDY_RANK_FROM, CANDY_RANK_EVERY, CANDY_OVER = 60, 5, 0.04  # RANK_FROM, RANK_EVERY, OVER_AFTER.
CANDY_START, CANDY_FLOORS = 71, 160  # Simulated floors: the best teams always clear the first 70, and never reach the last.
CANDY_MID = 81  # Block for the pool and the greedy start: foes at rank 5, like your team.
CANDY_SEARCH_RUNS = 60
CANDY_GAP = 1.06  # Game: LEVEL_GAP.


def clash(a: str, b: str, rules: dict) -> bool:
    """Whether two Pokémon (ids) can't be in the same team. rules: data/rules.json."""
    if a in rules["mega"] or b in rules["mega"]:
        return a in rules["mega"] and b in rules["mega"]
    group = a.split("-")[0]
    return (group in rules["single"] and group == b.split("-")[0]) or any(
        x == r and y in apart for r, apart in rules["apart"] for x, y in ((a, b), (b, a)))


def stat_mult(floor: int) -> float:
    # ponytail: between two ranks the game draws one at random (guards take the higher); this is the smooth mean.
    return (sc.RANK_STAT ** min(sc.RANK_MAX, max(0, floor - FOE_RANKS_FROM) / FOE_RANKS_EVERY)
            * (1 + max(0, floor - FOE_RANKS_FROM - FOE_RANKS_EVERY * sc.RANK_MAX) * FOE_RANKS_AFTER))


def cost(m: sc.Pokemon, o: sc.Pokemon) -> float:
    """Share of m's HP spent beating o."""
    best, dealt = sc.best_attack(m, o, defender_candidate=False)
    _, rates = sc.status_rates(m, o, best)
    rounds = min(sc.rounds_to_ko(sc.MEAN_ROLL * dealt / sc.battle_hp(o), rates), sc.MAX_ROUNDS)
    return sc.duel(m, o, max(1, rounds), sc.TRAINER_DAMAGE)[1]


def cost_row(m: sc.Pokemon, foes: list[sc.Pokemon]) -> list[float]:
    return [cost(m, o) for o in foes]


def extra_fights(floor: int) -> float:
    """Mean wild fights on this floor beyond the first."""
    return EXTRA_MAX * min(1, max(0, floor - EXTRA_FROM) / (EXTRA_TO - EXTRA_FROM))


def runs(n: int, wild: int, guards: int, seed: int) -> list[list[tuple[tuple[int, ...], bool, int]]]:
    """Per run, per floor: (wild opponents, camp after them, guard opponent or -1)."""
    rng = random.Random(seed)
    count = lambda f: 1 + int(x := extra_fights(f)) + (rng.random() < x % 1)
    return [[(tuple(rng.randrange(wild) for _ in range(count(f))), rng.random() < CAMP, rng.randrange(guards) if f % 10 == 0 else -1)
             for f in range(FIRST, FLOORS + 1)] for _ in range(n)]


def depth(team: tuple[int, ...], costs: list, plan: list, n_wild: int, band: int = BAND) -> float:
    """Mean floors cleared (Candy Factory: fights). costs[band][member][opponent]; guards follow the wild ones."""
    total, size = 0, len(team)
    bands = [[table[m] for m in team] for table in costs]
    for run in plan:
        hp = [1.0] * size
        cleared = 0
        for i, (w, camp, g) in enumerate(run):
            rows = bands[i // band]
            for o in (w if g < 0 else (*w, n_wild + g)):
                if o >= n_wild:  # Guard floor: a camp heals before the guard.
                    hp = [1.0] * size
                left = 1.0  # Share of the opponent's HP still to take.
                while left:
                    # ponytail: the game's pick ignores status, and has a +0.1 stickiness.
                    k, c = -1, inf
                    for j in range(size):  # Not min(key=...): this loop is most of the search's time.
                        if hp[j] > 0 and rows[j][o] < c:
                            k, c = j, rows[j][o]
                    if k < 0:
                        break
                    if hp[k] > c * left:
                        hp[k] -= c * left
                        left = 0
                    else:
                        left -= hp[k] / c
                        hp[k] = 0
                if left:
                    break
            else:
                cleared += 1
                if camp:
                    hp = [1.0] * size
                continue
            break
        total += cleared
    return total / len(plan)


def search(job) -> dict[tuple[int, ...], float]:
    """Single swaps until none helps, from a greedy team (lowest mean min cost in the "mid" table) and
    from each start, never using `banned`. Returns every team tried with its depth."""
    prep, starts, banned = job
    costs, plan, n_wild, clashes = prep["costs"], prep["plan"], prep["wild"], prep["clashes"]
    pool = [p for p in prep["pool"] if p not in banned]
    mid, size, shiny = prep["mid"], prep["size"], prep.get("shiny", {})
    # A twin is its shiny, weaker: only worth trying when the shiny is taken.
    useful = lambda p, team: p not in shiny or shiny[p] in team or shiny[p] in banned
    n = len(mid[pool[0]])
    tried: dict[tuple[int, ...], float] = {}
    legal = lambda team: not any((a, b) in clashes for a in team for b in team)

    def score(team: list[int]) -> float:
        key = tuple(sorted(team))
        if key not in tried:
            tried[key] = depth(key, costs, plan, n_wild, prep["band"])
        return tried[key]

    def fill(team: list[int]) -> list[int]:  # Greedy completion to a full team.
        kept: list[int] = []
        for m in team:
            if m in pool and len(kept) < size and legal(kept + [m]):
                kept.append(m)
        while len(kept) < size:
            kept.append(min((p for p in pool if p not in kept and legal(kept + [p])),
                            key=lambda p: sum(min(mid[m][o] for m in kept + [p]) for o in range(n))))
        return kept

    for team in [fill([]), *(fill(list(t)) for t in starts)]:
        best = score(team)
        improved = True
        while improved:
            improved = False
            for slot in range(size):
                for p in pool:
                    trial = team[:slot] + [p] + team[slot + 1:]
                    if p not in team and useful(p, team) and legal(trial) and score(trial) > best:
                        team, best, improved = trial, tried[tuple(sorted(trial))], True
    return tried


def final_depths(teams: list[tuple[int, ...]], prep: dict) -> list[float]:
    """Over the final runs, drawn here: too big to send to a worker with each job."""
    plan = (runs(FINAL_RUNS, prep["wild"], prep["guards"], seed=2) if prep["guards"]
            else candy_plan(FINAL_RUNS, prep["wild"], len(prep["costs"]), seed=2))
    return [depth(t, prep["costs"], plan, prep["wild"], prep["band"]) for t in teams]


def search_best(job) -> tuple[int, ...]:
    """The search's best team, its top ones compared again over the final runs."""
    prep, tried = job[0], search(job)
    finalists = sorted(tried, key=lambda t: -tried[t])[:FINALISTS]
    return max(zip(final_depths(finalists, prep), finalists), key=lambda pair: pair[0])[1]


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


def assign(preps: list[dict], banned: set[int], starts: list[list]) -> list[tuple[int, ...]]:
    """Alternate: each biome searches with the others' members banned; then the best disjoint
    combination of every team tried so far is picked; until the picks stop changing."""
    tried: list[dict] = [{} for _ in preps]
    picks: list | None = None
    while True:
        jobs = [(prep, starts[b] + ([picks[b]] if picks else []),
                 banned | ({m for j, t in enumerate(picks) if j != b for m in t} if picks else set()))
                for b, prep in enumerate(preps)]
        for b, found in enumerate(each(search, jobs)):
            tried[b].update(found)
        new = pick(tried)
        if new == picks:
            return picks
        picks = new


def candidates(roster: list, base: list, weight: list[float], megas: list[str]) -> set[int]:
    """The search's pool: best mean cost, plus each opponent's cheapest answers."""
    mean = [sum(w * c for w, c in zip(weight, row)) for row in base]
    pool: set[int] = set()
    for mega in (False, True):  # One mega per team: megas must not crowd the others out of the pool.
        group = [i for i, p in enumerate(roster) if (p.id in megas) == mega]
        pool |= set(sorted(group, key=mean.__getitem__)[:POOL_TOP // (2 if mega else 1)])
        for o in range(len(weight)):
            pool |= set(sorted(group, key=lambda m: base[m][o])[:POOL_SPECIALISTS // (2 if mega else 1)])
    return pool


def clashing(roster: list, pool: list[int], rules: dict) -> set[tuple[int, int]]:
    return {(a, b) for a in pool for b in pool if a != b and clash(roster[a].id, roster[b].id, rules)}


def candy_foe(o: sc.Pokemon, floor: int) -> sc.Pokemon:
    """A factory opponent on this floor, as the level-100 Pokémon it is worth."""
    first, full = CANDY_LEVELS
    level = min(100, int(first + (100 - first) * (floor - 1) / (full - 1)))
    rank = min(sc.RANK_MAX, 1 + (floor - CANDY_RANK_FROM) // CANDY_RANK_EVERY) if floor >= CANDY_RANK_FROM else 0
    top = CANDY_RANK_FROM + (sc.RANK_MAX - 1) * CANDY_RANK_EVERY
    mult = sc.RANK_STAT ** rank * (1 + CANDY_OVER * max(0, floor - top))
    gap = CANDY_GAP ** (100 - level)
    hits = (2 * level / 5 + 2) / 42 / gap
    stat = lambda v: ((v - 5) * level / 100 + 5) * mult
    s = o.stats
    return replace(o, stats=sc.Stats(
        ((s.hp - 110) * level / 100 + level + 10) * mult * (1 + 1.5 * level / 100) / sc.HP_LEVEL_MULT,
        stat(s.attack) * hits, stat(s.defense) / gap, stat(s.special_attack) * hits, stat(s.special_defense) / gap,
        stat(s.speed)))


def candy_wild(roster: list) -> list:
    return [p for p in roster if sc.eligible_underground(p, tuple(sc.TYPE_CHART))]


def candy_costs(members: list, wild: list) -> list[list[float]]:
    """Costs in the CANDY_MID block, shared with the page's team builders."""
    return each(cost_row, members, foes=[candy_foe(o, CANDY_MID + 2) for o in wild])


def candy_plan(n: int, wild: int, blocks: int, seed: int) -> list:
    rng = random.Random(seed)
    return [[((rng.randrange(wild),), i % CANDY_BLOCK == CANDY_BLOCK - 1, -1)
             for i in range(CANDY_BLOCK * blocks)] for _ in range(n)]


def prepare_candy(roster: list, rules: dict, kind: str) -> dict:
    """What the search needs to know about a type of the day."""
    everyone = candy_wild(roster)
    cols = [k for k, p in enumerate(everyone) if kind in p.types]
    wild, members = [everyone[k] for k in cols], [sc.ranked(p) for p in roster]
    base = [[row[k] for k in cols] for row in candy_costs(members, everyone)]
    pool = sorted(candidates(roster, base, [1 / len(wild)] * len(wild), rules["mega"]))
    # One cost table per block of floors between heals, at its middle floor.
    # ponytail: 30% of the floors are double battles (DOUBLE_CHANCE); all are fought 1v1 here.
    costs = tables(members, pool, [[candy_foe(o, floor + 2) for o in wild] for floor in range(CANDY_START, CANDY_FLOORS, CANDY_STEP)])
    return {"wild": len(wild), "pool": pool, "costs": costs, "clashes": clashing(roster, pool, rules), "size": CANDY_TEAM,
            "band": CANDY_BLOCK, "mid": costs[(CANDY_MID - CANDY_START) // CANDY_STEP],
            "guards": 0, "plan": candy_plan(CANDY_SEARCH_RUNS, len(wild), len(costs), seed=1)}


def tables(members: list, pool: list[int], bands: list[list]) -> list[dict[int, list[float]]]:
    """Per band of floors, each pool member's costs against its opponents."""
    rows = each(cost_row, [members[m] for m in pool], foes=[o for foes in bands for o in foes])
    n = len(bands[0])
    return [{m: row[b * n:(b + 1) * n] for m, row in zip(pool, rows)} for b in range(len(bands))]


def with_twins(roster: list) -> list:
    """The roster, then everyone's non-shiny twin: i's is i + len(roster)."""
    return roster + [replace(p, shiny_eligible=False) for p in roster]


def prepare(data: GameData, rules: dict, biome_id: str) -> dict:
    """What the search needs to know about a biome."""
    roster, guards = list(data.pokemon), data.guards[biome_id]
    foes, weights = sc.underground_pool(roster, data.biomes[biome_id], guards)
    wild = len(foes) - len(guards)
    at = lambda floor: [o.scaled(stat_mult(floor)) for o in foes]
    grades = sc.normalize_scores(each(sc.pool_scores, roster, opponents=foes, weights=weights))
    seeds = sorted(range(len(roster)), key=lambda i: -(grades[i].offense + grades[i].defense))[:SEEDS]

    members = with_twins([sc.ranked(p) for p in roster])
    base = each(cost_row, members[:len(roster)], foes=at(MID))
    pool = sorted(set(seeds) | candidates(roster, base, weights, rules["mega"]))
    shiny = {m + len(roster): m for m in pool if roster[m].shiny_eligible}  # Twin -> its shiny.
    pool += shiny
    costs = tables(members, pool, [at(lo + BAND // 2) for lo in range(FIRST, FLOORS + 1, BAND)])
    return {"wild": wild, "pool": pool, "costs": costs, "clashes": clashing(members, pool, rules), "shiny": shiny, "size": 3,
            "band": BAND, "mid": costs[(MID - FIRST) // BAND], "seeds": seeds,
            "guards": len(guards), "plan": runs(SEARCH_RUNS, wild, len(guards), seed=1)}


def underground_teams(preps: list[dict], n: int) -> list[tuple]:
    """Per biome: (best, A, B), as indexes in the roster of n, then in its twins."""
    starts = lambda prep, skip: (lambda left: [left[:3], left[3:6]])([m for m in prep["seeds"] if m not in skip])
    a = assign(preps, set(), [starts(p, set()) for p in preps])
    used = {m for t in a for m in t}
    # Also from A's non-shiny twins.
    b = assign(preps, used, [starts(p, used) + [[m + n for m in t]] for p, t in zip(preps, a)])
    # Searched from the A team too, so it's never worse than A.
    best = each(search_best, [(p, starts(p, set()) + [list(t)], set()) for p, t in zip(preps, a)])
    return list(zip(best, a, b))


def best_teams(data: GameData, rules: dict) -> tuple[dict[str, tuple], dict[str, tuple[int, ...]], dict[str, dict]]:
    """((best, A, B) per biome, best per Factory type, what each search knew)."""
    preps = {b: prepare(data, rules, b) for b in data.biomes} | {k: prepare_candy(list(data.pokemon), rules, k) for k in sc.TYPE_CHART}
    biomes = once(underground_teams, [preps[b] for b in data.biomes], len(data.pokemon))
    candy = each(search_best, [(preps[k], [], set()) for k in sc.TYPE_CHART])
    return dict(zip(data.biomes, biomes)), dict(zip(sc.TYPE_CHART, candy)), preps


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    data = load_data()
    names = [p.name for p in data.pokemon] + [f"{p.name} (non-shiny)" for p in data.pokemon]
    biomes, candy, preps = best_teams(data, read("rules"))
    show = lambda label, floor, team: print(f"  {label:>8} {floor:5.1f}  {', '.join(names[m] for m in team)}")
    for biome, teams in biomes.items():
        print(f"{biome} {'/'.join(data.biomes[biome])}: floor reached")
        for label, team, depth in zip(("best", "A", "B"), teams, final_depths(teams, preps[biome])):
            show(label, FIRST + depth, team)
    print("Candy Factory: floor reached per type of the day")
    for kind, team in candy.items():
        show(kind, CANDY_START - 1 + final_depths([team], preps[kind])[0] * CANDY_STEP / CANDY_BLOCK, team)


if __name__ == "__main__":
    main()
