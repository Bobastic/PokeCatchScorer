"""Best underground teams per biome: the best alone, then A and B with no Pokémon in two teams (once a day).
Also the best Candy Factory team of six per type of the day (candy_team).

  uv run teams.py  # Then uv run export.py: the page shows them atop each biome. Skipped when nothing it reads changed.

A fight is 1v1: the game sends the living member with the best matchup (auto-switch), HP
carries over, a member fainting mid-fight hands over to the next best, camps heal and revive
everyone, and the run ends when all three have fainted. A member's cost against an opponent
is the share of its HP that the fight takes; a team, at rank 5, is scored by how deep it gets
from floor 150 (every opponent level 100, gaining ranks: stat_mult), over fixed random runs.
The best team is each biome's own, repeats allowed. The six A teams maximize their total floors
together; the six B teams then do the same with the Pokémon left. A shiny and its non-shiny twin
(no shiny bonus) are two Pokémon: they go once a day each.
"""

import json
import random
import sys
from concurrent.futures import ProcessPoolExecutor
from dataclasses import replace
from pathlib import Path

import scorer as sc
from data_loader import fingerprint, load_data

START, CAMP = 150, 0.17  # Game: UNDERGROUND START_FLOORS (its deepest), CAMP. Asserted in scrape.py, like the next two.
FOE_RANKS_FROM, FOE_RANKS_EVERY, FOE_RANKS_AFTER = 100, 50, 0.01  # Game: FOE_RANKS.
EXTRA_FROM, EXTRA_TO, EXTRA_MAX = 250, 400, 2  # Game: EXTRA_FIGHTS: more wild fights a floor, up to 2 at floor 400.
FIRST, FLOORS = 275, 449  # Simulated floors: good teams always clear the ones before (the best fall from 320 on), and never reach the last.
FOE_DAMAGE = 0.9  # Game: ENEMY_DAMAGE.trainer (underground fights are trainer nodes).
BAND = 25  # Floors sharing one cost table.
MID = 325  # Around where good teams fall: the pool and the greedy start are judged there.
POOL_TOP, POOL_SPECIALISTS = 40, 2  # Candidates: best on average, plus best per opponent, megas apart.
SEARCH_RUNS, FINAL_RUNS = 150, 1000
FINALISTS = 20  # The search's best teams, compared again over the final runs.

# Candy Factory. Game: CANDY_RUN, asserted in scrape.py.
CANDY_TEAM, CANDY_SIZE, CANDY_STEP = 6, 6, 5  # Your team; foes per floor; every 5th floor is a heal without a fight.
CANDY_BLOCK = CANDY_SIZE * (CANDY_STEP - 1)  # Fights between two heals.
CANDY_LEVELS = (80, 56)  # CURVE: foes' level on floor 1, then the floor where they reach 100.
CANDY_RANK_FROM, CANDY_RANK_EVERY, CANDY_OVER = 60, 5, 0.04  # RANK_FROM, RANK_EVERY, OVER_AFTER.
CANDY_START, CANDY_FLOORS = 71, 160  # Simulated floors: the best teams always clear the first 70, and never reach the last.
CANDY_MID = 81  # Block for the pool and the greedy start: foes at rank 5, like your team.
CANDY_SEARCH_RUNS, CANDY_FINAL_RUNS = 60, 1000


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
    # ponytail: between two ranks the game draws one at random (guards take the higher); this is the smooth mean.
    return (sc.RANK_STAT ** min(sc.RANK_MAX, max(0, floor - FOE_RANKS_FROM) / FOE_RANKS_EVERY)
            * (1 + max(0, floor - FOE_RANKS_FROM - FOE_RANKS_EVERY * sc.RANK_MAX) * FOE_RANKS_AFTER))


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
    total = 0
    for run in plan:
        hp = [1.0] * len(team)
        cleared = 0
        for i, (w, camp, g) in enumerate(run):
            table = costs[i // band]
            for o in (w if g < 0 else (*w, n_wild + g)):
                if o >= n_wild:  # Guard floor: a camp heals before the guard.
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


def search_best(job) -> tuple[int, ...]:
    """The search's best team, its top ones compared again over the final runs."""
    prep, tried = job[0], search(job)
    return max(sorted(tried, key=tried.get)[-FINALISTS:], key=lambda t: depth(t, prep["costs"], prep["final"], prep["wild"], prep["band"]))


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


def load_rules() -> dict:
    return json.loads((Path(__file__).parent / "data" / "rules.json").read_text(encoding="utf-8"))


def candy_foe(o: sc.Pokemon, floor: int) -> sc.Pokemon:
    """A factory opponent on this floor, as the level-100 Pokémon it is worth: its level (stats, battle HP,
    damage formula, and LEVEL_GAP ×1.06 damage per level of difference, both ways), rank and bonus."""
    first, full = CANDY_LEVELS
    level = min(100, int(first + (100 - first) * (floor - 1) / (full - 1)))
    rank = min(sc.RANK_MAX, 1 + (floor - CANDY_RANK_FROM) // CANDY_RANK_EVERY) if floor >= CANDY_RANK_FROM else 0
    top = CANDY_RANK_FROM + (sc.RANK_MAX - 1) * CANDY_RANK_EVERY
    mult = sc.RANK_STAT ** rank * (1 + CANDY_OVER * max(0, floor - top))
    gap = 1.06 ** (100 - level)  # Game: LEVEL_GAP.
    hits = (2 * level / 5 + 2) / 42 / gap
    stat = lambda v: ((v - 5) * level / 100 + 5) * mult
    s = o.stats
    return replace(o, stats=sc.Stats(
        ((s.hp - 110) * level / 100 + level + 10) * mult * (1 + 1.5 * level / 100) / 2.5,
        stat(s.attack) * hits, stat(s.defense) / gap, stat(s.special_attack) * hits, stat(s.special_defense) / gap,
        stat(s.speed)))


def candy_team(kind: str) -> tuple[list[str], float]:
    """The six that clear the most Candy Factory floors against one type of the day, and that floor. Your team is at rank 5."""
    data = load_data(Path(__file__).parent / "data")
    roster, rules = list(data.pokemon), load_rules()
    wild = [p for p in roster if sc.eligible_underground(p, (kind,))]
    roster = [replace(p, stats=p.stats.scaled(sc.RANK_STAT ** sc.RANK_MAX)) for p in roster]
    base = [[cost(m, o) for o in [candy_foe(w, CANDY_MID + 2) for w in wild]] for m in roster]
    pool = sorted(candidates(roster, base, [1 / len(wild)] * len(wild), rules["mega"]))
    # One cost table per block of floors between heals, at its middle floor.
    # ponytail: 30% of the floors are double battles (DOUBLE_CHANCE); all are fought 1v1 here.
    costs = []
    for floor in range(CANDY_START, CANDY_FLOORS, CANDY_STEP):
        foes = [candy_foe(o, floor + 2) for o in wild]
        costs.append({m: [cost(roster[m], o) for o in foes] for m in pool})

    def plan(n: int, seed: int) -> list:
        rng = random.Random(seed)
        return [[((rng.randrange(len(wild)),), i % CANDY_BLOCK == CANDY_BLOCK - 1, -1)
                 for i in range(CANDY_BLOCK * len(costs))] for _ in range(n)]

    prep = {"pool": pool, "costs": costs, "wild": len(wild), "clashes": clashing(roster, pool, rules), "size": CANDY_TEAM,
            "band": CANDY_BLOCK, "mid": costs[(CANDY_MID - CANDY_START) // CANDY_STEP], "plan": plan(CANDY_SEARCH_RUNS, 1)}
    tried, final = search((prep, [], set())), plan(CANDY_FINAL_RUNS, 2)
    fights = {t: depth(t, costs, final, len(wild), CANDY_BLOCK) for t in sorted(tried, key=lambda t: -tried[t])[:FINALISTS]}
    best = max(fights, key=fights.get)
    return [roster[m].id for m in best], CANDY_START - 1 + fights[best] * CANDY_STEP / CANDY_BLOCK


def with_twins(roster: list) -> list:
    """The roster, then everyone's non-shiny twin: i's is i + len(roster)."""
    return roster + [replace(p, shiny_eligible=False) for p in roster]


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

    # Pool, pruned at floor MID: best mean cost, each opponent's cheapest answers, best scores.
    roster = [replace(p, stats=p.stats.scaled(sc.RANK_STAT ** sc.RANK_MAX)) for p in roster]
    base = [[cost(m, o) for o in foes(stat_mult(MID))] for m in roster]
    rules = load_rules()
    pool = sorted(set(by_score[:12]) | candidates(roster, base, weight, rules["mega"]))
    shiny = {m + len(roster): m for m in pool if roster[m].shiny_eligible}  # Twin -> its shiny.
    pool += shiny
    members = with_twins(roster)

    costs = []  # Per band, costs at its middle floor (pool members only).
    for lo in range(FIRST, FLOORS + 1, BAND):
        opp = foes(stat_mult(lo + BAND // 2))
        costs.append({m: [cost(members[m], o) for o in opp] for m in pool})
    return {"id": biome_id, "types": types, "wild": len(wild), "pool": pool, "costs": costs,
            "clashes": clashing(members, pool, rules), "shiny": shiny, "size": 3, "band": BAND,
            "mid": costs[(MID - FIRST) // BAND],
            "plan": runs(SEARCH_RUNS, len(wild), len(guards), seed=1),
            "final": runs(FINAL_RUNS, len(wild), len(guards), seed=2),
            "by_score": by_score[:12]}


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    root = Path(__file__).parent
    file = root / "data" / "teams.json"
    key = fingerprint(*(root / f for f in ("teams.py", "scorer.py", "data_loader.py")),
                      *(root / "data" / f"{f}.json" for f in ("pokemon", "moves", "biomes", "rules")))
    if file.exists() and json.loads(file.read_text(encoding="utf-8")).get("key") == key:
        return print("teams.json is up to date")
    data = load_data(Path(__file__).parent / "data")
    n = len(data.pokemon)
    names = [p.name for p in data.pokemon] + [f"{p.name} (non-shiny)" for p in data.pokemon]
    with ProcessPoolExecutor() as ex:
        factory = ex.map(candy_team, sc.TYPE_CHART)  # Independent of the biomes: runs alongside.
        preps = list(ex.map(prepare, data.biomes))
        seeds = lambda prep, skip: (lambda r: [r[:3], r[3:6]])([m for m in prep["by_score"] if m not in skip])
        a = assign(ex, preps, set(), [seeds(p, set()) for p in preps])
        used = {m for t in a for m in t}
        # Also from A's non-shiny twins.
        b = assign(ex, preps, used, [seeds(p, used) + [[m + n for m in t]] for p, t in zip(preps, a)])
        # Repeats allowed: searched from the A team too, so it's never worse than A.
        best = list(ex.map(search_best, [(p, seeds(p, set()) + [list(t)], set()) for p, t in zip(preps, a)]))
        candy = dict(zip(sc.TYPE_CHART, factory))
    total = {"best": 0.0, "A": 0.0, "B": 0.0}
    for prep, tbest, ta, tb in zip(preps, best, a, b):
        print(f"{prep['id']} {'/'.join(prep['types'])}: floor reached")
        for label, t in (("best", tbest), ("A", ta), ("B", tb)):
            d = depth(t, prep["costs"], prep["final"], prep["wild"])
            total[label] += d
            print(f"  {label:>4} {FIRST + d:5.1f}  {', '.join(names[m] for m in t)}")
    print(f"total past floor {FIRST}: best {total['best']:.1f}, A {total['A']:.1f}, B {total['B']:.1f}")
    ids = lambda t: [data.pokemon[m].id if m < n else "~" + data.pokemon[m - n].id for m in t]  # ~: the non-shiny twin.
    out = {prep["id"]: {"best": ids(tbest), "teams": [ids(ta), ids(tb)]} for prep, tbest, ta, tb in zip(preps, best, a, b)}
    print("Candy Factory: floor reached per type of the day")
    name = {p.id: p.name for p in data.pokemon}
    for kind, (team, floor) in candy.items():
        print(f"  {kind:>8} {floor:5.1f}  {', '.join(name[i] for i in team)}")
    out["candy"] = {kind: team for kind, (team, _) in candy.items()}
    out["key"] = key
    file.write_text(json.dumps(out, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
