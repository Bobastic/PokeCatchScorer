"""Level-100 matchup scores from the game's rules; expected values, not a battle simulator."""

import random
from bisect import bisect_left
from collections.abc import Callable
from dataclasses import dataclass, replace
from functools import cache
from itertools import combinations
from math import exp, inf, isinf, log, log2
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
    types: tuple[str, ...]  # Game order.
    stats: Stats  # Level-100 stats before any shiny bonus.
    moves: tuple[Move, ...]
    rarity: str
    shiny_eligible: bool
    underground: bool = True  # Can be an underground opponent (game: fully evolved, non-baby, no forms).
    tower: bool = True  # Can be a tower opponent: the same rule, with the tower's own dex cap.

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
    status_moves: tuple[str, ...] = ()  # Status moves the AI uses against this boss.
    # Formula parts, for display.
    best_move: str | None = None  # Candidate's best attack on the boss.
    hit: float = 0.0  # Share of boss HP removed by one best-move hit (mean roll).
    status_share: float = 0.0  # Share of turns spent on status moves.
    targeted_move: str | None = None
    counter_move: str | None = None
    burst_move: str | None = None
    dot: float = 0.0  # Share of rounds the boss is burned or poisoned by this candidate.
    para: float = 0.0  # Share of rounds the boss is paralysed by this candidate.
    lock: float = 0.0  # Share of rounds the boss is asleep or frozen by this candidate.
    confused: float = 0.0  # Share of rounds the boss is confused by this candidate.


@dataclass(frozen=True)
class PoolScores:
    offense: float  # 1 / geometric mean rounds to KO (status included).
    defense: float  # HP / geometric mean damage taken per own action (statuses included), not hits survived.
    opponents: int
    speed: float | None = None  # Fraction outsped, with ties worth 0.5.
    # Formula parts, for display.
    rounds: float = 0.0  # Geometric mean rounds to KO.
    incoming: float = 0.0  # Geometric mean damage taken per own action.
    slowest: tuple = ()  # Top 3 (opponent, rounds to KO).
    hardest: tuple = ()  # Top 3 (opponent, damage taken).


@dataclass(frozen=True)
class Grades:
    offense: float  # 0–200 relative to this mode/matchup's unfiltered roster.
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


def best_attack(attacker: Pokemon, defender: Pokemon, **flags) -> tuple[Move | None, float]:
    """The battle AI's pick: the move with the highest expected damage, and that damage.
    (None, 0) when no move can hurt the defender: a 0-damage move triggers no effect either."""
    dealt, move = max(((damage(attacker, defender, m, **flags), m) for m in attacker.moves),
                      key=lambda pair: pair[0], default=(0.0, None))
    return (move, dealt) if dealt else (None, 0.0)


def best_damage(attacker: Pokemon, defender: Pokemon, **flags) -> float:
    return best_attack(attacker, defender, **flags)[1]


def defensive_index(hp: float, incoming: float) -> float:
    """HP divided by incoming move pressure; not a survival estimate."""
    return hp / incoming if incoming else inf


# Status (a.STATUS + battle code). Only burn and poison deal damage (game: es). Other major
# statuses still cost the AI its status-move turns and block a burn/poison while held;
# confusion stacks on top. Against bosses, paralysis, sleep/freeze and confusion also blunt
# its attacks (boss_scores, in defense); elsewhere their skipped turns aren't scored, nor
# confusion self-hits.
STATUS_MOVE_CHANCE = 0.3  # Game: chance to use the status move while the target can get it.
STATUS_IMMUNE = {"burn": {"Fire"}, "poison": {"Poison", "Steel"}, "freeze": {"Ice"}, "paralysis": {"Electric"}}
DOT, LOCK, CONFUSION = frozenset({"burn", "poison"}), frozenset({"sleep", "freeze"}), frozenset({"confusion"})
MAJOR = frozenset({"burn", "poison", "paralysis", "sleep", "freeze"})  # One at a time; confusion stacks on top.
CONFUSION_TURNS = (2, 3, 4, 5)  # Game: 2 + 0-3 of the confused mon's actions, uniform.
CONFUSION_SELF_HIT = 0.33  # Game: CONFUSION_SELF_HIT, the confused mon hits itself instead of acting.
STATUS_TICK, STATUS_TURNS = 1 / 8, 5  # Game: burn/poison maxHp/8 per turn, STATUS_FX.DOT_TURNS.
BOSS_STATUS_TICK, BOSS_STATUS_TURNS = 1 / 60, 4  # Game: ELITE.HURT[5] and BOSS_STATUS.DOT_TURNS.
ELITE_RESIST = 0.6  # Game: ELITE.RESIST[5], multiplies every status chance on an elite-5 boss.
# Each new sleep/freeze/paralysis on a boss lands less often (STATUS_RESIST: x0.6 per land,
# floor 0.25) and lasts less (BOSS_STATUS.FADE). Like the game's estimate, average the first
# 6 lands (STATUS_RESIST.EDGE_LANDS).
REPEAT_RESIST = sum(max(0.25, 0.6 ** k) for k in range(6)) / 6
PARA_TURNS = (3 + 2 + 1 * 4) / 6  # FADE.paralysis [3, 2, 1].
PARA_BLOCK = 0.2  # BOSS_STATUS.PARA_BLOCK: chance a paralysed boss skips a counter.
# ponytail: sleep/freeze last FADE [2, 1] actions, ignoring early wake-ups (random sleep
# length, 1/5 thaw per turn); exact would need the per-land durations.
LOCK_TURNS = (2 + 1 * 5) / 6
LOCK_COOLDOWN = 3  # BOSS_STATUS.LOCK_CD + 1: rounds after waking before the next sleep/freeze.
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


def status_chance(move: Move | None, target: Pokemon, only: set[str] | None = None) -> float:
    """Chance that this move gives the target a status (only those listed, if given) when it hits/lands."""
    if move is None or not move.status:
        return 0.0
    kinds = ("burn", "paralysis", "freeze") if move.status == "tri" else (move.status,)  # Tri Attack: at random.
    return move.status_chance * sum(can_get(x, target) and (only is None or x in only) for x in kinds) / len(kinds)


def status_rates(attacker: Pokemon, target: Pokemon, best: Move | None,
                 resist: float = 1.0) -> tuple[tuple[Move, ...], Callable]:
    """The AI's status moves against this target. Each turn it re-picks (game: is()) the last
    status move in learn order whose status the target can get right now: not type-immune and,
    since confusion stacks on top of the one major status, not already holding that kind. It
    uses it 30% of the time; otherwise it attacks, and the attack's own effect can trigger on
    a hit. So a burned target still gets confused, and a confused one still gets burned.
    Returns (moves used, rates). rates(held, confused, kinds) is for a target holding a major
    status / confusion with those probabilities (assumed independent): (share of turns on a
    status move, chance per round of a major status (only kinds) while it has none, chance of
    confusion while not confused). resist multiplies every status chance."""
    usable = [m for m in attacker.moves if m.category == "status"
              and effectiveness(m.type, target.types) > 0 and status_chance(m, target)]
    last = lambda ok: next((m for m in reversed(usable) if ok(m)), None)
    free = last(lambda m: True)  # The pick while the target holds neither,
    major = last(lambda m: m.status != "confusion")  # while it is confused,
    confuse = last(lambda m: m.status == "confusion")  # while it holds a major status.
    effect = lambda kinds: best.accuracy * status_chance(best, target, kinds) if best else 0.0

    @cache
    def pick(move: Move | None, kinds: frozenset) -> tuple[float, float]:  # (use, chance of a kinds status)
        use = STATUS_MOVE_CHANCE if move else 0.0
        return use, resist * (use * status_chance(move, target, kinds) + (1 - use) * effect(kinds))

    def rates(held: float, confused: float, kinds: frozenset = MAJOR) -> tuple[float, float, float]:
        (u_free, m_free), (u_major, m_major) = pick(free, kinds), pick(major, kinds)
        (_, c_free), (u_conf, c_conf) = pick(free, CONFUSION), pick(confuse, CONFUSION)
        share = (1 - held) * ((1 - confused) * u_free + confused * u_major) + held * (1 - confused) * u_conf
        return share, (1 - confused) * m_free + confused * m_major, (1 - held) * c_free + held * c_conf

    return tuple(dict.fromkeys(m for m in (free, major, confuse) if m)), rates


def rounds_to_ko(hit: float, rates: Callable | None = None) -> float:
    """Expected rounds until expected damage reaches the target's HP (all in fractions of
    HP), with status_rates' rates: status-move turns deal no damage; a major status lasts 5
    turns, burn/poison dealing 1/8 HP each; confusion lasts 2-5 (self-hits aren't scored)."""
    if not hit:
        return inf  # ponytail: the game would fall back to Struggle; accepted as 0 offense.
    if rates is None or not any(rates(0, 0)):
        return 1 / hit
    # held/dot/conf[i]: P(major status / burn-poison / confusion with i+1 turns left).
    held, dot, conf, done = [0.0] * STATUS_TURNS, [0.0] * STATUS_TURNS, [0.0] * max(CONFUSION_TURNS), 0.0
    for n in range(1, MAX_ROUNDS + 1):
        h, c = sum(held), sum(conf)
        share, major, confuse = rates(h, c)
        gain = hit * (1 - share) + STATUS_TICK * sum(dot)
        if done + gain >= 1 or n == MAX_ROUNDS:
            return n - 1 + (1 - done) / gain
        done += gain
        held, dot = held[1:] + [(1 - h) * major], dot[1:] + [(1 - h) * rates(h, c, DOT)[1]]
        conf = [x + (1 - c) * confuse / len(CONFUSION_TURNS) * (i + 1 in CONFUSION_TURNS)
                for i, x in enumerate(conf[1:] + [0.0])]


@dataclass(frozen=True)
class BossInfo:
    counter: Move | None = None  # Zone-defined counter move, if any.
    burst: Move | None = None  # Zone-defined burst move, if any.
    hp: float = 3.0  # Elite-5 HP multiplier (game: eliteKnobs().hp).
    raid: bool = False  # Weekly mega raid (game: MEGA_ZONES): the same fight, ranked in its own tab.


BOSS_TEAM = 6  # Game: TEAM_SIZE; all six are on the field against a boss.
COUNTER_MULT = 0.3  # Game: LEGEND_ZONE.COUNTER, damage multiplier of a counter.
RAGE_HITS = 8  # Game: LEGEND_ZONE.RAGE, team hits between bursts.
BURST_MULT = 1.0  # Game: LEGEND_ZONE.BURST.
BOSS_HP_PER_ALLY = 0.7  # Game: ENEMY_HP_PER_ALLY, boss HP x(1 + 0.7 per extra team member).


def boss_hp(boss: Pokemon, info: BossInfo) -> float:
    return battle_hp(boss, zone=True) * (1 + BOSS_HP_PER_ALLY * (BOSS_TEAM - 1)) * info.hp


def default_counter(boss: Pokemon, target: Pokemon) -> Move | None:
    """Counter move when the zone defines none (game: Ws, the zone-fight rule)."""
    # ponytail: ties in power are broken by learnset order, which may differ from the game's.
    hits = [m for m in boss.moves if m.power > 0 and effectiveness(m.type, target.types) > 0]
    stab = sorted((m for m in hits if m.type in boss.types), key=lambda m: m.power)
    if stab:  # Lower-median-power STAB move.
        return stab[(len(stab) - 1) // 2]
    best, _ = best_attack(boss, target, attacker_candidate=False)  # Weakest other move, coverage first.
    others = [m for m in hits if m is not best]
    coverage = [m for m in others if m.type not in boss.types]
    return min(coverage or others, key=lambda m: m.power, default=best)


def steady(rate: float, turns: float) -> float:
    """Share of rounds a status lasting `turns` is held, landing at `rate` per round without it."""
    return turns * rate / (turns * rate + 1)


# Statuses on your side, in the holder's turns: (turns held, share of them lost). Game:
# STATUS_FX.DOT_TURNS 5; PARA_TURNS 3 at FULL_PARA_CHANCE 1/4; sleep 1-3 lost turns, then it
# wakes and acts; freeze until a THAW_CHANCE 1/5 per turn (the thaw turn acts).
HOLD = {"burn": (5, 0.0), "poison": (5, 0.0), "paralysis": (3, 0.25), "sleep": (3, 2 / 3), "freeze": (5, 0.8)}


def foe_status(foe: Pokemon, target: Pokemon, best: Move | None) -> tuple[float, float, float, float]:
    """The foe's statuses on a candidate: (share of the foe's turns on a status move, share of
    the target's turns burned or poisoned, share of its turns lost, share confused). A major
    status outlasts the fight (only its turns or a heal end it), so the target holds one for a
    steady share of its turns: per kind, rate x turns / (1 + sum of rate x turns). Confusion
    ends with the fight but is treated alike; it stacks on top, so it is tracked separately."""
    _, rates = status_rates(foe, target, best)
    held = dict.fromkeys(HOLD, 0.0)
    confused = 0.0
    if any(rates(0, 0)):
        for _ in range(30):  # Fixed point: landing rates depend on the shares held.
            h = sum(held.values())
            load = {k: rates(h, confused, frozenset({k}))[1] * t for k, (t, _) in HOLD.items()}
            held = {k: x / (1 + sum(load.values())) for k, x in load.items()}
            confused = steady(rates(h, confused)[2], sum(CONFUSION_TURNS) / len(CONFUSION_TURNS))
    lost = sum(held[k] * skip for k, (_, skip) in HOLD.items()) + confused * CONFUSION_SELF_HIT
    return rates(sum(held.values()), confused)[0], held["burn"] + held["poison"], min(lost, 0.95), confused


def taken(foe: Pokemon, target: Pokemon) -> tuple[float, float, float]:
    """Per round against this foe: (the foe's hit, status damage, share of the target's turns
    lost). Hits use the mean roll with crits and skip the foe's status-move turns; status
    damage is burn/poison ticks (1/8 of battle HP) plus confusion self-hits (game: a typeless
    40-power hit on itself, no roll)."""
    best, dealt = best_attack(foe, target, attacker_candidate=False)
    share, dot, lost, confused = foe_status(foe, target, best)
    own = target.combat_stats()
    self_hit = (2 * 100 / 5 + 2) * 40 * own.attack / own.defense / 50 + 2
    status = dot * STATUS_TICK * battle_hp(target, candidate=True) + confused * CONFUSION_SELF_HIT * self_hit
    return MEAN_ROLL * dealt * (1 - share), status, lost


def boss_scores(candidate: Pokemon, boss: Pokemon, info: BossInfo = BossInfo()) -> BossScores:
    """Offense: share of the elite-5 boss's HP removed per round. Like the game's estimate
    ($n), the fight is endless: the boss holds a major status for a steady share of rounds
    (burn/poison: each worth 1/60 of its HP) and confusion for its own. Unlike it,
    status-move turns cost attacks.
    Defense: HP / damage taken per round, the game's own estimate (Oa): a 1-in-6 normal
    attack, one counter per team hit, a burst every 8 hits. A sleeping/frozen boss skips its
    attack and counters, a paralysed one 1 in 5 counters, a confused one hits itself instead
    of 1 in 3 attacks (only this candidate's own statuses: teammates' are unknown)."""
    best, dealt = best_attack(candidate, boss, defender_candidate=False)
    hit = MEAN_ROLL * dealt / boss_hp(boss, info)
    moves, rates = status_rates(candidate, boss, best, ELITE_RESIST)
    held = confused = 0.0
    if any(rates(0, 0)):
        for _ in range(30):  # Fixed point: each kind's landing rate depends on the other's share.
            _, major, confuse = rates(held, confused)
            held, confused = steady(major, BOSS_STATUS_TURNS), steady(confuse, sum(CONFUSION_TURNS) / len(CONFUSION_TURNS))
    share, major, _ = rates(held, confused)
    dot = held * rates(held, confused, DOT)[1] / major if major else 0.0
    offense = hit * (1 - share) + dot * BOSS_STATUS_TICK
    para = rates(held, confused, frozenset({"paralysis"}))[1] * REPEAT_RESIST
    lock = rates(held, confused, LOCK)[1] * REPEAT_RESIST
    para, lock = steady(para, PARA_TURNS), LOCK_TURNS * lock / (1 + (LOCK_TURNS + LOCK_COOLDOWN) * lock)

    targeted_move, targeted = best_attack(boss, candidate, attacker_candidate=False)
    counter_move = info.counter or default_counter(boss, candidate)
    counter = damage(boss, candidate, counter_move, attacker_candidate=False) if counter_move else 0.0
    # Without a zone burst move, the game uses the best move against the whole team; like
    # the game's own estimate, we use the best move against this candidate.
    burst = damage(boss, candidate, info.burst, attacker_candidate=False) if info.burst else targeted
    per_round = ((1 - lock) * (1 - CONFUSION_SELF_HIT * confused) * targeted / BOSS_TEAM
                 + (1 - lock - PARA_BLOCK * para) * COUNTER_MULT * counter
                 + BOSS_TEAM / RAGE_HITS * BURST_MULT * burst)
    name = lambda m: m and m.name
    return BossScores(offense, defensive_index(candidate.combat_stats().hp, per_round),
                      targeted, counter, burst, tuple(m.name for m in moves), name(best), hit, share,
                      name(targeted_move), name(counter_move), name(info.burst or targeted_move),
                      dot, para, lock, confused)


def eligible_underground(pokemon: Pokemon, biome_types: tuple[str, ...]) -> bool:
    return (pokemon.underground and not pokemon.legendary
            and bool(set(pokemon.types) & set(biome_types)))


def _pool_scores(candidate: Pokemon, opponents: list[Pokemon], *,
                 with_speed: bool, weights: list[float] | None = None) -> PoolScores:
    if not opponents:
        raise ValueError("Cannot score an empty opponent pool")
    weights = weights or [1 / len(opponents)] * len(opponents)
    # Geometric means, so a x2 matchup and a x0.5 one cancel out like on the type chart (an
    # arithmetic mean lets the bad one dominate, favouring all-neutral types such as Normal).
    each_rounds, each_damage = [], []
    for w, o in zip(weights, opponents):
        best, dealt = best_attack(candidate, o, defender_candidate=False)
        _, rates = status_rates(candidate, o, best)
        each_rounds.append(rounds_to_ko(MEAN_ROLL * dealt / battle_hp(o), rates))
        hit, status, lost = taken(o, candidate)
        each_damage.append((hit + status) / (1 - lost))  # Per turn it gets to act.
    geomean = lambda values: exp(sum(w * log(v) for w, v in zip(weights, values)))
    rounds = geomean(min(r, MAX_ROUNDS) for r in each_rounds)  # Can't hurt it: the game's round limit.
    offense = 1 / rounds
    incoming = geomean(max(d, 1) for d in each_damage)  # Immune to it: a minimal 1-damage hit.
    top3 = lambda values: tuple((opponents[i], values[i]) for i in sorted(
        range(len(opponents)), key=lambda i: values[i], reverse=True)[:3])
    own_stats = candidate.combat_stats()
    speed = None
    if with_speed:
        rival = [o.combat_stats(candidate=False).speed for o in opponents]
        speed = sum(w * ((own_stats.speed > v) + 0.5 * (own_stats.speed == v)) for w, v in zip(weights, rival))
    return PoolScores(offense, defensive_index(own_stats.hp, incoming),
                      len(opponents), speed, rounds, incoming, top3(each_rounds), top3(each_damage))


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
    opponents are drawn uniformly from the pair's pool (the underground rule, tower dex cap),
    except every 10th floor, which draws from the pool's top 8 by stat total."""
    eligible = [p for p in roster if p.tower and not p.legendary]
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


CARRY_RANK = RANK_MAX  # Chapter tab: a rank-5 carry, every stat x1.15^5 (game: UNDERGROUND.RANK_STAT).
HIT_SAMPLES, HIT_MAX = 4000, 40
GYM_HP_MULT = 1.3  # Game: GYM_HP_MULT x the gym's power x (6 / team size) ** GYM_TEAM_EXP.
GYM_TEAM_EXP = 0.7
GYM_DAMAGE = 1.3  # Game: GYM_DAMAGE x the gym's power, a leader's damage (league fights).
CHAPTER_FOE_DAMAGE = 0.9  # Game: ENEMY_DAMAGE.trainer.
WIPE_ACTIONS = 15  # Estimate: the other five falling (about 3 actions each) once the carry is down.


@cache
def _hit_sums() -> list[list[float]]:
    """Sorted samples of the sum of j landed hits' multipliers (0.85-1 roll, 1/24 crits x1.5), j = 0..HIT_MAX.
    Shared by every matchup, so rankings don't jitter."""
    rng = random.Random(0)
    sums, out = [0.0] * HIT_SAMPLES, [[0.0] * HIT_SAMPLES]
    for _ in range(HIT_MAX):
        sums = [s + rng.uniform(0.85, 1) * (1.5 if rng.random() < 1 / 24 else 1) for s in sums]
        out.append(sorted(sums))
    return out


def hits_to_ko(share: float) -> float:
    """Expected landed hits to KO when one unrolled hit takes `share` of the target's HP."""
    if not share:
        return inf
    need, sums = 1 / share, _hit_sums()
    if sums[-1][0] < need:  # Long fights: rolls average out.
        return need / MEAN_ROLL + 0.5
    return sum(bisect_left(s, need) / HIT_SAMPLES for s in sums)  # Sum of P(not KO after j hits).


def chapter_time(candidate: Pokemon, opponents: list[Pokemon], foe_damage: float = CHAPTER_FOE_DAMAGE,
                 resist: float = 1.0) -> list[tuple[float, float, float]]:
    """Per opponent, solo for a rank-5 carry: mean actions to beat it (the carry's turns plus the
    opponent's), the share of the carry's HP it takes, and that share per turn the opponent acts. Hits to KO over accuracy, turns lost to
    status moves and to the opponent's statuses (taken()), and the opponent skips the last round
    when the carry is faster. resist multiplies the carry's status chances (elite foes)."""
    carry = replace(candidate, stats=candidate.stats.scaled(RANK_STAT ** CARRY_RANK))
    own, hp = carry.combat_stats().speed, battle_hp(carry, candidate=True)
    out = []
    for o in opponents:
        best, dealt = best_attack(carry, o, defender_candidate=False)
        if best:
            _, rates = status_rates(carry, o, best, resist)
            turns = hits_to_ko(dealt / best.accuracy / battle_hp(o)) / best.accuracy / (1 - rates(0, 0)[0])
        else:
            turns = inf
        hit, status, lost = taken(o, carry)
        turns = min(turns / (1 - lost), MAX_ROUNDS)
        theirs = o.combat_stats(candidate=False).speed
        first = 1 if own > theirs else 0.5 if own == theirs else 0
        # ponytail: trainer damage (x0.9) for everyone; wild opponents hit x0.85.
        out.append((2 * turns - first, ((turns - first) * foe_damage * hit + turns * status) / hp,
                    (foe_damage * hit + status) / hp))
    return out


def chapter_deaths(costs: list[float], plan: list[list[list[int]]]) -> float:
    """Mean carry deaths per run. plan: per run, per stretch between heals, the opponents (indexes
    into costs, HP shares). HP carries over within a stretch; a wipe restarts with everyone healed.
    ponytail: the fight it dies in counts as won and the run goes on, progress is kept."""
    deaths = 0
    for run in plan:
        for stretch in run:
            hp = 1.0
            for o in stretch:
                hp -= costs[o]
                if hp <= 0:
                    deaths += 1
                    hp = 1.0
    return deaths / len(plan)


def roster_median(values: list[float]) -> float | None:
    """The grade-100 point: median of the positive finite values."""
    positive = [value for value in values if 0 < value < inf]
    return median(positive) if positive else None


GRADE_K = log2(3)  # Twice the median grades 150, half of it 50.


def _normalize(values: list[float]) -> list[float]:
    """Map each index to 0–200: 200·xᵏ / (xᵏ + medianᵏ), the positive finite roster median grading 100."""
    midpoint = roster_median(values)
    if midpoint is None:
        return [200.0 if isinf(value) else 0.0 for value in values]
    return [200.0 if isinf(value) else 200 / (1 + (midpoint / value) ** GRADE_K) if value else 0.0
            for value in values]


def normalize_scores(scores: list[BossScores | PoolScores]) -> list[Grades]:
    """Normalize one matchup across the complete, unfiltered candidate roster."""
    if not scores:
        return []
    offense = _normalize([score.offense for score in scores])
    defense = _normalize([score.defense for score in scores])
    if getattr(scores[0], "speed", None) is None:
        return [Grades(o, d) for o, d in zip(offense, defense)]
    # Graded like the others, so speed weighs as much as offense or defense in a mean.
    speed = _normalize([score.speed for score in scores])
    return [Grades(o, d, s) for o, d, s in zip(offense, defense, speed)]
