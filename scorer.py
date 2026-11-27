"""Level-100 matchup scores from the game's rules; expected values, not a battle simulator."""

from dataclasses import dataclass, replace
from itertools import combinations
from math import inf, isinf
from statistics import median


# Attacking type: (super-effective targets, resisted targets, immune targets).
TYPE_CHART = {
    "Normal": (set(), {"Rock", "Steel"}, {"Ghost"}),
    "Fire": ({"Grass", "Ice", "Bug", "Steel"}, {"Fire", "Water", "Rock", "Dragon"}, set()),
    "Water": ({"Fire", "Ground", "Rock"}, {"Water", "Grass", "Dragon"}, set()),
    "Electric": ({"Water", "Flying"}, {"Electric", "Grass", "Dragon"}, {"Ground"}),
    "Grass": ({"Water", "Ground", "Rock"}, {"Fire", "Grass", "Poison", "Flying", "Bug", "Dragon", "Steel"}, set()),
    "Ice": ({"Grass", "Ground", "Flying", "Dragon"}, {"Fire", "Water", "Ice", "Steel"}, set()),
    "Fighting": ({"Normal", "Ice", "Rock", "Dark", "Steel"}, {"Poison", "Flying", "Psychic", "Bug", "Fairy"}, {"Ghost"}),
    "Poison": ({"Grass", "Fairy"}, {"Poison", "Ground", "Rock", "Ghost"}, {"Steel"}),
    "Ground": ({"Fire", "Electric", "Poison", "Rock", "Steel"}, {"Grass", "Bug"}, {"Flying"}),
    "Flying": ({"Grass", "Fighting", "Bug"}, {"Electric", "Rock", "Steel"}, set()),
    "Psychic": ({"Fighting", "Poison"}, {"Psychic", "Steel"}, {"Dark"}),
    "Bug": ({"Grass", "Psychic", "Dark"}, {"Fire", "Fighting", "Poison", "Flying", "Ghost", "Steel", "Fairy"}, set()),
    "Rock": ({"Fire", "Ice", "Flying", "Bug"}, {"Fighting", "Ground", "Steel"}, set()),
    "Ghost": ({"Psychic", "Ghost"}, {"Dark"}, {"Normal"}),
    "Dragon": ({"Dragon"}, {"Steel"}, {"Fairy"}),
    "Dark": ({"Psychic", "Ghost"}, {"Fighting", "Dark", "Fairy"}, set()),
    "Steel": ({"Ice", "Rock", "Fairy"}, {"Fire", "Water", "Electric", "Steel"}, set()),
    "Fairy": ({"Fighting", "Dragon", "Dark"}, {"Fire", "Poison", "Steel"}, set()),
}


@dataclass(frozen=True)
class Stats:
    hp: float
    attack: float
    defense: float
    special_attack: float
    special_defense: float
    speed: float

    def scaled(self, multiplier: float) -> "Stats":
        return Stats(*(value * multiplier for value in (
            self.hp, self.attack, self.defense, self.special_attack,
            self.special_defense, self.speed,
        )))


@dataclass(frozen=True)
class Move:
    name: str
    type: str
    power: float
    category: str  # "physical", "special", or "status"
    accuracy: float = 1.0  # Probability in [0, 1].
    status: str | None = None
    status_chance: float = 0.0


@dataclass(frozen=True)
class Pokemon:
    id: str
    name: str
    types: tuple[str, ...]  # Order matters for the boss pulse.
    stats: Stats  # Level-100 stats before any shiny bonus.
    moves: tuple[Move, ...]
    rarity: str
    shiny_eligible: bool
    underground: bool = True  # Can be an underground opponent (game: fully evolved, non-baby, no forms).

    @property
    def legendary(self) -> bool:
        return self.rarity == "legendary"

    def combat_stats(self, *, candidate: bool = True) -> Stats:
        # Opponents are never shiny, including tower and underground encounters.
        return self.stats.scaled(1.1) if candidate and self.shiny_eligible else self.stats


@dataclass(frozen=True)
class BossScores:
    offense: float  # Share of the boss's HP removed per round, status included.
    defense: float  # HP / expected damage taken per round.
    targeted_damage: float  # Boss's best hit on this candidate (normal attacks).
    counter_damage: float  # Counter-attack move damage, before the x0.3 multiplier.
    burst_damage: float  # Team-wide burst damage on this candidate.
    status_move: str | None = None  # Status move the AI uses against this boss.


@dataclass(frozen=True)
class PoolScores:
    offense: float  # 1 / mean rounds to KO (status included); 0 if any opponent is immune.
    defense: float  # HP / mean incoming pressure, not hits survived.
    opponents: int
    speed: float | None = None  # Fraction outsped, with ties worth 0.5.


@dataclass(frozen=True)
class Grades:
    offense: float  # 0–100 relative to this mode/matchup's unfiltered roster.
    defense: float
    speed: float | None = None


def effectiveness(attack_type: str, defender_types: tuple[str, ...]) -> float:
    strong, resisted, immune = TYPE_CHART[attack_type]
    multiplier = 1.0
    for defender_type in defender_types:
        if defender_type not in TYPE_CHART:
            raise ValueError(f"Unknown type: {defender_type}")
        if defender_type in immune:
            return 0.0
        if defender_type in strong:
            multiplier *= 2
        elif defender_type in resisted:
            multiplier *= 0.5
    return multiplier


def damage(attacker: Pokemon, defender: Pokemon, move: Move, *,
           attacker_candidate: bool = True, defender_candidate: bool = True) -> float:
    """Expected level-100 damage with the game's formula: ((2L/5+2)·P·A/D/50 + 2) · mods.

    Omits the 0.85–1 random roll, crits, weather and mode scaling (boss/floor/gym)."""
    if move.category == "status":
        return 0.0
    if move.category not in ("physical", "special"):
        raise ValueError(f"Unknown move category: {move.category}")
    if move.power < 0 or not 0 <= move.accuracy <= 1:
        raise ValueError("Move power and accuracy must be nonnegative and accuracy at most 1")
    attacking = attacker.combat_stats(candidate=attacker_candidate)
    defending = defender.combat_stats(candidate=defender_candidate)
    attack = attacking.attack if move.category == "physical" else attacking.special_attack
    defense = defending.defense if move.category == "physical" else defending.special_defense
    stab = 1.5 if move.type in attacker.types else 1.0
    level = 100
    return ((2 * level / 5 + 2) * move.power * attack / defense / 50 + 2) * stab * effectiveness(
        move.type, defender.types
    ) * move.accuracy


def best_damage(attacker: Pokemon, defender: Pokemon, *,
                attacker_candidate: bool = True, defender_candidate: bool = True) -> float:
    return max((damage(attacker, defender, move,
                       attacker_candidate=attacker_candidate,
                       defender_candidate=defender_candidate)
                for move in attacker.moves), default=0.0)


def defensive_index(hp: float, incoming: float) -> float:
    """HP divided by incoming move pressure; not a survival estimate."""
    return hp / incoming if incoming else inf


# Status (a.STATUS + battle code). Every status is valued alike, as burn/poison damage: sleep
# and freeze also lower Def/SpD, paralysis skips turns... but one value keeps it simple.
STATUS_MOVE_CHANCE = 0.3  # Game: chance to use the status move while the target can get it.
STATUS_IMMUNE = {"burn": {"Fire"}, "poison": {"Poison", "Steel"}, "freeze": {"Ice"}}
STATUS_TICK, STATUS_TURNS = 1 / 8, 5  # Game: burn/poison maxHp/8 per turn, STATUS_FX.DOT_TURNS.
BOSS_STATUS_TICK, BOSS_STATUS_TURNS = 1 / 60, 4  # Game: ELITE.HURT[5] and BOSS_STATUS.DOT_TURNS.
ELITE_RESIST = 0.6  # Game: ELITE.RESIST[5], multiplies every status chance on an elite-5 boss.
MAX_ROUNDS = 200  # Game: MAX_ROUNDS.
# Battle HP = HP stat x min(HP_LEVEL_MAX, 1 + HP_LEVEL_SCALE*L/100) (2.5 at L100), x HP_BOOST
# outside legendary zones. Uniform scales cancel out of grades, but status value is a
# share of max HP while hits are absolute, so it matters once status is counted.
HP_LEVEL_MULT, HP_BOOST = 2.5, 1.1
MEAN_ROLL = 0.925 * (1 + 0.5 / 24)  # Game: 0.85-1 damage roll, 1/24 crits at x1.5.


def battle_hp(pokemon: Pokemon, *, candidate: bool = False, zone: bool = False) -> float:
    return pokemon.combat_stats(candidate=candidate).hp * HP_LEVEL_MULT * (1 if zone else HP_BOOST)


def can_get(status: str, target: Pokemon) -> bool:
    return not STATUS_IMMUNE.get(status, set()) & set(target.types)


def status_chance(move: Move | None, target: Pokemon) -> float:
    """Chance that this move gives the target a status when it hits/lands."""
    if move is None or not move.status:
        return 0.0
    if move.status == "tri":  # Tri Attack: burn, paralysis or freeze at random.
        return move.status_chance * sum(can_get(x, target) for x in ("burn", "paralysis", "freeze")) / 3
    return move.status_chance if can_get(move.status, target) else 0.0


def status_rates(attacker: Pokemon, target: Pokemon, best: Move | None) -> tuple[Move | None, float, float]:
    """The AI's status move (bs: the last one in learn order the target can get, not
    type-immune), how often it's used while the target is status-free, and the per-round
    chance of giving a status then (status move, or the best attack's own effect on a hit)."""
    move = next((m for m in reversed(attacker.moves) if m.category == "status"
                 and effectiveness(m.type, target.types) > 0 and status_chance(m, target)), None)
    use = STATUS_MOVE_CHANCE if move else 0.0
    rate = use * status_chance(move, target) + (1 - use) * (
        best.accuracy * status_chance(best, target) if best else 0.0)
    return move, use, rate


def rounds_to_ko(hit: float, use: float, rate: float) -> float:
    """Expected rounds until expected damage reaches the target's HP (all in fractions of
    HP): status-move turns deal no damage, and a status is worth 1/8 HP for 5 turns."""
    if not hit:
        return inf  # ponytail: the game would fall back to Struggle; accepted as 0 offense.
    if not use and not rate:
        return 1 / hit
    free, held, done = 1.0, [0.0] * STATUS_TURNS, 0.0  # held[i]: P(status, i+1 turns left)
    for n in range(1, MAX_ROUNDS + 1):
        gain = hit * (1 - free * use) + STATUS_TICK * sum(held)
        if done + gain >= 1 or n == MAX_ROUNDS:
            return n - 1 + (1 - done) / gain
        done += gain
        new = free * rate
        free += held[0] - new
        held = held[1:] + [new]


@dataclass(frozen=True)
class BossInfo:
    counter: Move | None = None  # Zone-defined counter move, if any.
    burst: Move | None = None  # Zone-defined burst move, if any.
    hp: float = 3.0  # Elite-5 HP multiplier (game: eliteKnobs().hp).


BOSS_TEAM = 6  # Game: TEAM_SIZE; all six are on the field against a boss.
COUNTER_MULT = 0.3  # Game: LEGEND_ZONE.COUNTER, damage multiplier of a counter.
RAGE_HITS = 8  # Game: LEGEND_ZONE.RAGE, team hits between bursts.
BURST_MULT = 1.0  # Game: LEGEND_ZONE.BURST.
BOSS_HP_PER_ALLY = 0.7  # Game: ENEMY_HP_PER_ALLY, boss HP x(1 + 0.7 per extra team member).


def boss_hp(boss: Pokemon, info: BossInfo) -> float:
    return battle_hp(boss, zone=True) * (1 + BOSS_HP_PER_ALLY * (BOSS_TEAM - 1)) * info.hp


def _best_move(attacker: Pokemon, defender: Pokemon, **flags) -> Move | None:
    flags = flags or {"attacker_candidate": False}
    return max(attacker.moves, default=None, key=lambda m: damage(attacker, defender, m, **flags))


def default_counter(boss: Pokemon, target: Pokemon) -> Move | None:
    """Counter move when the zone defines none (game: Ws, the zone-fight rule)."""
    # ponytail: ties in power are broken by learnset order, which may differ from the game's.
    hits = [m for m in boss.moves if m.power > 0 and effectiveness(m.type, target.types) > 0]
    stab = sorted((m for m in hits if m.type in boss.types), key=lambda m: m.power)
    if stab:  # Lower-median-power STAB move.
        return stab[(len(stab) - 1) // 2]
    best = _best_move(boss, target)  # Weakest other move, coverage first.
    others = [m for m in hits if m is not best]
    coverage = [m for m in others if m.type not in boss.types]
    return min(coverage or others, key=lambda m: m.power, default=best)


def boss_offense(candidate: Pokemon, boss: Pokemon, info: BossInfo) -> tuple[float, str | None]:
    """Elite-5 fight: share of boss HP removed per round, and the status move the AI uses. Like the game's
    estimate ($n), the fight is endless: the boss holds a status for a steady share of rounds
    (each worth 1/60 of its HP). Unlike it, status-move turns cost attacks."""
    hit = MEAN_ROLL * best_damage(candidate, boss, defender_candidate=False) / boss_hp(boss, info)
    move, use, rate = status_rates(candidate, boss, _best_move(candidate, boss, defender_candidate=False))
    rate *= ELITE_RESIST
    held = BOSS_STATUS_TURNS * rate / (BOSS_STATUS_TURNS * rate + 1)
    return hit * (1 - use * (1 - held)) + held * BOSS_STATUS_TICK, move and move.name


def boss_scores(candidate: Pokemon, boss: Pokemon, info: BossInfo = BossInfo()) -> BossScores:
    """Offense: see boss_offense. Defense: HP / damage taken per round, the game's own
    estimate (Oa): a 1-in-6 normal attack, one counter per team hit, a burst every 8 hits."""
    offense, status_move = boss_offense(candidate, boss, info)
    targeted = best_damage(boss, candidate, attacker_candidate=False)
    counter_move = info.counter or default_counter(boss, candidate)
    counter = damage(boss, candidate, counter_move, attacker_candidate=False) if counter_move else 0.0
    # Without a zone burst move, the game uses the best move against the whole team; like
    # the game's own estimate, we use the best move against this candidate.
    burst = damage(boss, candidate, info.burst, attacker_candidate=False) if info.burst else targeted
    per_round = (targeted / BOSS_TEAM + COUNTER_MULT * counter
                 + BOSS_TEAM / RAGE_HITS * BURST_MULT * burst)
    return BossScores(offense, defensive_index(candidate.combat_stats().hp, per_round),
                      targeted, counter, burst, status_move)


def eligible_underground(pokemon: Pokemon, biome_types: tuple[str, ...]) -> bool:
    return (pokemon.underground and not pokemon.legendary
            and bool(set(pokemon.types) & set(biome_types)))


def _pool_scores(candidate: Pokemon, opponents: list[Pokemon], *,
                 with_speed: bool, weights: list[float] | None = None) -> PoolScores:
    if not opponents:
        raise ValueError("Cannot score an empty opponent pool")
    weights = weights or [1 / len(opponents)] * len(opponents)
    # Offense = 1 / expected rounds to KO, so tanky opponents and bad matchups weigh by fight length.
    rounds = 0.0
    for w, o in zip(weights, opponents):
        hit = MEAN_ROLL * best_damage(candidate, o, defender_candidate=False) / battle_hp(o)
        _, use, rate = status_rates(candidate, o, _best_move(candidate, o, defender_candidate=False))
        rounds += w * rounds_to_ko(hit, use, rate)
    offense = 1 / rounds
    incoming = sum(w * best_damage(opponent, candidate, attacker_candidate=False)
                   for w, opponent in zip(weights, opponents))
    own_stats = candidate.combat_stats()
    speed = None
    if with_speed:
        speed = sum(w * ((own_stats.speed > opponent.combat_stats(candidate=False).speed)
                         + 0.5 * (own_stats.speed == opponent.combat_stats(candidate=False).speed))
                    for w, opponent in zip(weights, opponents))
    return PoolScores(offense, defensive_index(own_stats.hp, incoming),
                      len(opponents), speed)


GUARD_STAT_MULT = 2.0  # Game: UNDERGROUND.GUARD_MULT, applied to every stat including HP.
FIGHTS_PER_GUARD = 10  # Game: a guard follows the wild fight on every 10th floor.


def underground_scores(candidate: Pokemon, biome_types: tuple[str, ...],
                       roster: list[Pokemon], guards: tuple[Pokemon, ...] = ()) -> PoolScores:
    # One entry per eligible species, even when both types match the biome. Guards are
    # 1 fight in 11, drawn uniformly from their own pool with doubled stats.
    wild = [pokemon for pokemon in roster if eligible_underground(pokemon, biome_types)]
    if not wild or not guards:
        return _pool_scores(candidate, wild, with_speed=False)
    strong = [replace(g, stats=g.stats.scaled(GUARD_STAT_MULT)) for g in guards]
    share = 1 / (FIGHTS_PER_GUARD + 1)
    weights = ([(1 - share) / len(wild)] * len(wild) + [share / len(strong)] * len(strong))
    score = _pool_scores(candidate, wild + strong, with_speed=False, weights=weights)
    return replace(score, opponents=len(wild))


TOWER_BOSS_EVERY = 10  # Game: TOWER.BOSS_EVERY floors.
TOWER_BOSS_TOP = 8  # Game: boss floors draw from the theme pool's 8 highest base-stat totals.


def tower_pool(roster: list[Pokemon]) -> tuple[list[Pokemon], list[float]]:
    """Tower opponents with their appearance probability per fight.

    Each floor's theme is a uniformly random pair of the 18 types (weekly random pairing);
    opponents are drawn uniformly from the pair's pool (underground-eligible species),
    except every 10th floor, which draws from the pool's top 8 by stat total."""
    eligible = [p for p in roster if p.underground and not p.legendary]
    weights = {p.id: 0.0 for p in eligible}
    pairs = list(combinations(TYPE_CHART, 2))
    boss_share = 1 / TOWER_BOSS_EVERY
    total = lambda p: sum(vars(p.stats).values())  # Same order as base-stat total.
    for pair in pairs:
        pool = [p for p in eligible if set(p.types) & set(pair)]
        bosses = sorted(pool, key=total, reverse=True)[:TOWER_BOSS_TOP]  # Stable, like the game.
        for p in pool:
            weights[p.id] += (1 - boss_share) / len(pool) / len(pairs)
        for p in bosses:
            weights[p.id] += boss_share / len(bosses) / len(pairs)
    opponents = [p for p in eligible if weights[p.id] > 0]
    return opponents, [weights[p.id] for p in opponents]


TOWER_RANK_CURVE = ((35, 0), (65, 3), (85, 6), (160, 15))  # Game: TOWER.RANKS.CURVE (floor, points)
TOWER_SIZE, RANK_MAX, RANK_STAT, TOWER_OVER_PT = 3, 5, 1.15, 0.1


def tower_stat_mult(floor: int) -> float:
    """Mean opponent stat multiplier on a (non-boss) floor: rank points split over the floor's
    three opponents (max 5 ranks each, x1.15 stats per rank), +10% per point beyond 15.
    Floors below 34 also have opponents under level 100, which is not modeled."""
    (f0, p0), (f1, p1) = next(((a, b) for a, b in zip(TOWER_RANK_CURVE, TOWER_RANK_CURVE[1:])
                               if b[0] >= floor), TOWER_RANK_CURVE[-2:])
    points = (0 if floor <= TOWER_RANK_CURVE[0][0]
              else max(0, int(p0 + (floor - f0) * (p1 - p0) / (f1 - f0))))
    used = min(points, TOWER_SIZE * RANK_MAX)
    ranks = [used // TOWER_SIZE + (i < used % TOWER_SIZE) for i in range(TOWER_SIZE)]
    return (sum(RANK_STAT ** r for r in ranks) / TOWER_SIZE
            * (1 + TOWER_OVER_PT * max(0, points - TOWER_SIZE * RANK_MAX)))


def tower_scores(candidate: Pokemon, opponents: list[Pokemon],
                 weights: list[float] | None = None, floor: int | None = None) -> PoolScores:
    # Opponents are non-shiny; the game's matchup-based auto-switch is not modeled.
    if floor:  # ponytail: boss floors' +2 rank points are ignored.
        mult = tower_stat_mult(floor)
        opponents = [replace(o, stats=o.stats.scaled(mult)) for o in opponents]
    return _pool_scores(candidate, opponents, with_speed=True, weights=weights)


def _normalize(values: list[float]) -> list[float]:
    """Map each index to 0–100 using the positive finite roster median as 50."""
    positive = [value for value in values if 0 < value < inf]
    if not positive:
        return [100.0 if isinf(value) else 0.0 for value in values]
    midpoint = median(positive)
    return [100.0 if isinf(value) else 100 * value / (value + midpoint)
            for value in values]


def normalize_scores(scores: list[BossScores | PoolScores]) -> list[Grades]:
    """Normalize one matchup across the complete, unfiltered candidate roster."""
    if not scores:
        return []
    offense = _normalize([score.offense for score in scores])
    defense = _normalize([score.defense for score in scores])
    return [Grades(offense[i], defense[i],
                   score.speed * 100 if isinstance(score, PoolScores) and score.speed is not None else None)
            for i, score in enumerate(scores)]
