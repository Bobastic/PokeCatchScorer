"""Sanity checks for the provisional scoring formulas."""

import json
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

from data_loader import level_100_stats, load_data
from scorer import (DOT, MAX_ROUNDS, MEAN_ROLL, BossInfo, battle_hp, Move, Pokemon, Stats, best_damage, boss_scores, chapter_time, damage, default_counter,
                    effectiveness, eligible_underground, normalize_scores,
                    pool_scores, rounds_to_ko, status_rates, tower_pool, underground_pool)
from math import inf, sqrt


def pokemon(name: str, types: tuple[str, ...], moves: tuple[Move, ...], *,
            legendary: bool = False, shiny_eligible: bool | None = None,
            speed: int = 100) -> Pokemon:
    if shiny_eligible is None:
        shiny_eligible = not legendary
    return Pokemon(name.lower().replace(" ", "-"), name, types,
                   Stats(200, 100, 100, 100, 100, speed), moves,
                   "legendary" if legendary else "common", shiny_eligible)


def hits_to_ko(attacker: Pokemon, defender: Pokemon) -> float:
    return battle_hp(defender) / (MEAN_ROLL * best_damage(attacker, defender, defender_candidate=False))


GROUND = Move("Earthquake", "Ground", 100, "physical")
ROCK = Move("Rock Slide", "Rock", 75, "physical")
ELECTRIC = Move("Thunderbolt", "Electric", 90, "special")
FLYING = Move("Air Slash", "Flying", 75, "special")
PSYCHIC = Move("Psychic", "Psychic", 90, "special")
FIGHTING = Move("Aura Sphere", "Fighting", 80, "special")


TOXIC = Move("Toxic", "Poison", 0, "status", 1.0, "poison", 0.75)
THUNDER_WAVE = Move("Thunder Wave", "Electric", 0, "status", 1.0, "paralysis", 0.75)


CONFUSE_RAY = Move("Confuse Ray", "Ghost", 0, "status", 1.0, "confusion", 0.75)
WILL_O_WISP = Move("Will-O-Wisp", "Fire", 0, "status", 1.0, "burn", 0.75)
WATER = pokemon("Water", ("Water",), (ROCK,))


class ChapterTimeTests(unittest.TestCase):
    def test_actions_and_harm_split_the_hp_cost(self):
        foe = pokemon("Foe", ("Normal",), (ROCK,), speed=100)
        slow, fast = (pokemon("Carry", ("Normal",), (GROUND,), speed=s) for s in (10, 200))
        (a, cost, harm), = chapter_time(slow, [foe])
        self.assertAlmostEqual(cost, a / 2 * harm)  # Moving last, it takes a hit every turn.
        (a2, cost2, harm2), = chapter_time(fast, [foe])
        self.assertAlmostEqual(a2, a - 1)  # Moving first saves the opponent's last action...
        self.assertAlmostEqual(cost2, cost - harm)
        self.assertAlmostEqual(harm2, harm)  # ...but isn't counted as defense.


class StatusTests(unittest.TestCase):
    def test_rounds_to_ko_without_status_is_hp_over_damage(self):
        self.assertAlmostEqual(rounds_to_ko(0.25), 4)
        toxic = status_rates(pokemon("User", ("Poison",), (TOXIC,)), WATER, None)[1]
        self.assertEqual(rounds_to_ko(0, toxic), inf)

    def test_status_pays_in_long_fights_and_costs_in_short_ones(self):
        toxic = status_rates(pokemon("User", ("Poison",), (TOXIC,)), WATER, None)[1]
        self.assertLess(rounds_to_ko(0.02, toxic), 50)  # Weak attacker gains.
        self.assertGreater(rounds_to_ko(0.5, toxic), 2)  # Lost attack turns.

    def test_ai_uses_the_last_status_move_the_target_can_get(self):
        user = pokemon("User", ("Poison",), (Move("Pound", "Normal", 10, "physical"), TOXIC, THUNDER_WAVE))
        normal = pokemon("Normal", ("Normal",), (ROCK,))
        ground = pokemon("Ground", ("Ground",), (ROCK,))  # Immune to Electric.
        steel = pokemon("Steel", ("Steel",), (ROCK,))  # Can't be poisoned.
        self.assertEqual(status_rates(user, normal, None)[0], (THUNDER_WAVE,))
        self.assertEqual(status_rates(user, ground, None)[0], (TOXIC,))
        moves, rates = status_rates(user, steel, None)
        self.assertEqual(moves, (THUNDER_WAVE,))
        self.assertAlmostEqual(rates(0, 0)[1], 0.3 * 0.75)
        self.assertEqual(rates(0, 0, DOT)[1], 0)  # Paralysis deals no damage.

    def test_confusion_stacks_on_a_major_status(self):
        user = pokemon("Dusknoir", ("Ghost",), (Move("Pound", "Normal", 10, "physical"), CONFUSE_RAY, WILL_O_WISP))
        moves, rates = status_rates(user, WATER, None)
        self.assertEqual(moves, (WILL_O_WISP, CONFUSE_RAY))  # Burns first, then confuses the burned target.
        self.assertEqual(rates(0, 0), (0.3, 0.3 * 0.75, 0))
        self.assertEqual(rates(1, 0), (0.3, 0.3 * 0.75, 0.3 * 0.75))
        self.assertEqual(rates(0, 1), (0.3, 0.3 * 0.75, 0))  # Confused: still burns.
        self.assertEqual(rates(1, 1)[0], 0)  # Both held: attacks.
        fire = pokemon("Fire", ("Fire",), (ROCK,))
        self.assertEqual(status_rates(user, fire, None)[0], (CONFUSE_RAY,))  # Can't be burned.
        boss = pokemon("Boss", ("Water",), (PSYCHIC,), legendary=True)
        score = boss_scores(user, boss)
        self.assertEqual(score.status_moves, ("Will-O-Wisp", "Confuse Ray"))
        self.assertGreater(score.confused, 0)
        burn_only = boss_scores(pokemon("Burner", ("Ghost",), (user.moves[0], WILL_O_WISP)), boss)
        self.assertGreater(score.defense, burn_only.defense)  # Self-hits cost the boss attacks.
        self.assertGreater(score.status_share, burn_only.status_share)

    def test_paralysis_only_costs_attack_turns(self):
        pound = Move("Pound", "Normal", 10, "physical")
        user = pokemon("User", ("Electric",), (pound, THUNDER_WAVE))
        plain = pokemon("Plain", ("Electric",), (pound,))
        boss = pokemon("Boss", ("Water",), (PSYCHIC,), legendary=True)
        self.assertLess(boss_scores(user, boss).offense, boss_scores(plain, boss).offense)
        self.assertGreater(rounds_to_ko(0.02, status_rates(user, WATER, None)[1]), rounds_to_ko(0.02))

    def test_boss_paralysis_and_sleep_credit_defense(self):
        pound = Move("Pound", "Normal", 10, "physical")
        spore = Move("Spore", "Grass", 0, "status", 1.0, "sleep", 1.0)
        plain = pokemon("Plain", ("Electric",), (pound,))
        para = pokemon("Para", ("Electric",), (pound, THUNDER_WAVE))
        sleep = pokemon("Sleep", ("Electric",), (pound, spore))
        boss = pokemon("Boss", ("Water",), (PSYCHIC,), legendary=True)
        base = boss_scores(plain, boss).defense
        self.assertGreater(boss_scores(para, boss).defense, base)
        self.assertGreater(boss_scores(sleep, boss).defense, boss_scores(para, boss).defense)
        self.assertLess(boss_scores(sleep, boss).defense, 1.2 * base)  # A bit, not a lot.

    def test_boss_status_raises_offense_unless_immune(self):
        pound = Move("Pound", "Normal", 10, "physical")
        user = pokemon("User", ("Poison",), (pound, TOXIC))
        plain = pokemon("Plain", ("Poison",), (pound,))
        boss = pokemon("Boss", ("Water",), (PSYCHIC,), legendary=True)
        steel = pokemon("Steel boss", ("Steel",), (PSYCHIC,), legendary=True)
        self.assertGreater(boss_scores(user, boss).offense, boss_scores(plain, boss).offense)
        self.assertEqual(boss_scores(user, boss).status_moves, ("Toxic",))
        self.assertEqual(boss_scores(user, steel).status_moves, ())
        self.assertAlmostEqual(boss_scores(user, steel).offense, boss_scores(plain, steel).offense)


class ScoringTests(unittest.TestCase):
    def test_dual_type_immunities_and_weaknesses(self):
        self.assertEqual(effectiveness("Ground", ("Electric", "Flying")), 0)
        self.assertEqual(effectiveness("Electric", ("Water", "Flying")), 4)
        self.assertEqual(effectiveness("Rock", ("Fire", "Flying")), 4)
        self.assertEqual(effectiveness("Grass", ("Water", "Ground")), 4)

    def test_best_attack_uses_coverage_and_accuracy(self):
        attacker = pokemon("Attacker", ("Ground", "Rock"), (GROUND, ROCK))
        defender = pokemon("Zapdos", ("Electric", "Flying"), (), legendary=True)
        self.assertEqual(damage(attacker, defender, GROUND), 0)
        self.assertEqual(best_damage(attacker, defender), damage(attacker, defender, ROCK))
        shaky = Move("Shaky Rock", "Rock", 100, "physical", 0.5)
        steady = Move("Steady Rock", "Rock", 75, "physical")
        attacker = pokemon("Attacker", ("Rock",), (shaky, steady))
        self.assertEqual(best_damage(attacker, defender), damage(attacker, defender, steady))

    def test_attack_pressure_scales_proportionally_with_stats(self):
        attacker = pokemon("Attacker", ("Rock",), (ROCK,), legendary=True)
        defender = pokemon("Defender", ("Normal",), (), legendary=True)
        stronger = Pokemon("stronger", "Stronger", attacker.types,
                           Stats(200, 200, 100, 100, 100, 100), attacker.moves,
                           "legendary", False)
        tougher = Pokemon("tougher", "Tougher", defender.types,
                          Stats(200, 100, 200, 100, 100, 100), defender.moves,
                          "legendary", False)
        baseline = damage(attacker, defender, ROCK)
        # Game formula at L100: (42 × 75 × A/D / 50 + 2) × 1.5 STAB.
        self.assertAlmostEqual(baseline, (0.84 * 75 + 2) * 1.5)
        self.assertAlmostEqual(damage(stronger, defender, ROCK), (0.84 * 75 * 2 + 2) * 1.5)
        self.assertAlmostEqual(damage(attacker, tougher, ROCK), (0.84 * 75 / 2 + 2) * 1.5)

    def test_shiny_bonus_is_only_for_eligible_candidates(self):
        plain = pokemon("Plain", ("Normal",), ())
        legendary = pokemon("Legendary", ("Normal",), (), legendary=True, shiny_eligible=True)
        arceus = pokemon("Arceus", ("Normal",), (), legendary=True, shiny_eligible=False)
        self.assertAlmostEqual(plain.combat_stats().hp, 220)
        self.assertEqual(plain.combat_stats(candidate=False).hp, 200)
        self.assertAlmostEqual(legendary.combat_stats().hp, 220)
        self.assertEqual(arceus.combat_stats().hp, 200)
        self.assertAlmostEqual(plain.combat_stats().speed, 110)

    def test_boss_damage_per_round_follows_the_game_estimate(self):
        umb = pokemon("Umbreon", ("Dark",), ())
        mewtwo = pokemon("Mewtwo", ("Psychic",), (PSYCHIC, FIGHTING), legendary=True)
        hp = umb.combat_stats().hp
        # Zone counter/burst are Psychic: Dark is immune, only normal attacks (1 in 6) land.
        score = boss_scores(umb, mewtwo, BossInfo(counter=PSYCHIC, burst=PSYCHIC))
        self.assertEqual((score.counter_damage, score.burst_damage), (0, 0))
        self.assertAlmostEqual(score.defense, hp / (score.targeted_damage / 6))
        # Defaults: no usable STAB move, so the counter falls back to the best move,
        # and the burst is the best move against this candidate.
        plain = boss_scores(umb, mewtwo)
        t = plain.targeted_damage
        self.assertEqual((plain.counter_damage, plain.burst_damage), (t, t))
        self.assertAlmostEqual(plain.defense, hp / (t / 6 + 0.3 * t + 6 / 8 * t))

    def test_default_counter_is_the_lower_median_stab_move(self):
        stab = [Move(f"Psy {p}", "Psychic", p, "special") for p in (120, 60, 80)]
        weak, strong = Move("Weak", "Fire", 40, "special"), Move("Strong", "Fire", 100, "special")
        boss = pokemon("Boss", ("Psychic",), (*stab, weak, strong), legendary=True)
        target = pokemon("Target", ("Normal",), ())
        self.assertEqual(default_counter(boss, target).power, 80)
        no_stab = pokemon("No STAB", ("Psychic",), (weak, strong), legendary=True)
        self.assertEqual(default_counter(no_stab, target), weak)  # Weakest non-best move.

    def test_underground_pool_excludes_legendary_and_counts_dual_type_once(self):
        candidate = pokemon("Candidate", ("Normal",), (GROUND,))
        dual = pokemon("Dual", ("Fire", "Rock"), (ROCK,))
        solo = pokemon("Solo", ("Rock",), (ROCK,))
        boss = pokemon("Boss", ("Fire",), (ROCK,), legendary=True)
        roster = [dual, solo, boss, candidate]
        self.assertFalse(eligible_underground(boss, ("Fire", "Rock")))
        unevolved = Pokemon("unevolved", "Unevolved", ("Rock",), solo.stats, solo.moves,
                            "common", True, underground=False)
        self.assertFalse(eligible_underground(unevolved, ("Rock",)))
        roster.append(unevolved)
        pool, weights = underground_pool(roster, ("Fire", "Rock"))
        self.assertEqual(pool, [dual, solo])
        score = pool_scores(candidate, pool, weights)
        self.assertIsNone(score.speed)
        self.assertAlmostEqual(score.offense, 1 / sqrt(
            hits_to_ko(candidate, dual) * hits_to_ko(candidate, solo)))  # Geometric mean.
        flyer = pokemon("Flyer", ("Flying",), (FLYING,))  # Immune to the only move.
        self.assertAlmostEqual(pool_scores(candidate, *underground_pool([flyer], ("Flying",))).offense, 1 / MAX_ROUNDS)
        mean_incoming = MEAN_ROLL * sqrt(best_damage(dual, candidate, attacker_candidate=False)
                             * best_damage(solo, candidate, attacker_candidate=False))
        self.assertAlmostEqual(score.defense,
                               candidate.combat_stats().hp / mean_incoming)
        with self.assertRaises(ValueError):
            pool_scores(candidate, *underground_pool(roster, ("Dragon",)))

    def test_boss_offense_is_a_share_of_boss_hp_and_defense_rewards_own_hp(self):
        attacker = pokemon("Attacker", ("Rock",), (ROCK,))
        boss = pokemon("Boss", ("Psychic",), (PSYCHIC,), legendary=True)
        bigger_boss = Pokemon("bigger-boss", "Bigger boss", boss.types,
                              Stats(20_000, 100, 100, 100, 100, 100), boss.moves,
                              "legendary", False)
        self.assertAlmostEqual(boss_scores(attacker, boss).offense * boss.stats.hp,
                               boss_scores(attacker, bigger_boss).offense * bigger_boss.stats.hp)
        bigger_attacker = Pokemon("bulkier", "Bulkier", attacker.types,
                                  Stats(400, 100, 100, 100, 100, 100), attacker.moves,
                                  "common", True)
        self.assertAlmostEqual(boss_scores(bigger_attacker, boss).defense,
                               2 * boss_scores(attacker, boss).defense)

    def test_normalization_is_roster_relative_and_bounded(self):
        first = pokemon("First", ("Rock",), (ROCK,))
        second = pokemon("Second", ("Normal",), (GROUND,))
        boss = pokemon("Boss", ("Flying",), (FLYING,), legendary=True)
        scores = [boss_scores(candidate, boss) for candidate in (first, second)]
        grades = normalize_scores(scores)
        self.assertGreater(grades[0].offense, grades[1].offense)
        self.assertTrue(all(0 <= grade.offense <= 200 and 0 <= grade.defense <= 200
                            and grade.speed is None for grade in grades))
        self.assertEqual(normalize_scores(scores[:1])[0].offense, 100)

    def test_tower_opponents_are_non_shiny_and_speed_is_separate(self):
        candidate = pokemon("Fast", ("Water",), (ELECTRIC,), speed=120)
        slower = pokemon("Slower", ("Water",), (ELECTRIC,), speed=80)
        tied = pokemon("Tied", ("Water",), (ELECTRIC,), speed=132)
        scores = pool_scores(candidate, [slower, tied], [0.75, 0.25], with_speed=True)
        self.assertAlmostEqual(scores.offense, 1 / (
            0.75 * hits_to_ko(candidate, slower) + 0.25 * hits_to_ko(candidate, tied)))
        self.assertAlmostEqual(scores.speed, 0.75 + 0.25 * 0.5)

    def test_tower_pool_weights_follow_type_pairs_and_boss_floors(self):
        water = pokemon("Water", ("Water",), (ELECTRIC,))
        dual = pokemon("Dual", ("Water", "Fire"), (ELECTRIC,))
        boss = pokemon("Boss", ("Fire",), (ELECTRIC,), legendary=True)
        unevolved = Pokemon("unevolved", "Unevolved", ("Fire",), water.stats, water.moves,
                            "common", True, underground=False, tower=False)
        opponents, weights = tower_pool([water, dual, boss, unevolved])
        self.assertEqual([p.id for p in opponents], ["water", "dual"])
        # 153 type pairs: 17 contain Water (pool: both), 16 more contain Fire only (pool: dual).
        self.assertAlmostEqual(weights[0], 17 * 0.5 / 153)
        self.assertAlmostEqual(weights[1], (17 * 0.5 + 16) / 153)
        self.assertAlmostEqual(sum(weights), 33 / 153)  # The other pairs have empty pools here.

    def test_loader_validates_records(self):
        moves = [{"id": "surf", "name": "Surf", "type": "Water", "category": "special",
                  "power": 90, "accuracy": 0.91}]
        record = {"id": "lapras", "name": "Lokhlass", "types": ["Water", "Ice"],
                  "base_stats": {"hp": 130, "attack": 85, "defense": 80, "special_attack": 85,
                                 "special_defense": 95, "speed": 60},
                  "rarity": "rare", "shiny_eligible": True, "underground": True, "moves": ["surf"]}
        biomes = [{"id": "flooded", "types": ["Water", "Grass", "Electric"], "guards": ["lapras"]}]
        legend = {**record, "id": "suicune", "rarity": "legendary", "shiny_eligible": True,
                  "underground": False}
        bosses = [{"id": "suicune", "burst": "surf", "hp": 10}]
        with tempfile.TemporaryDirectory() as temporary:
            target = Path(temporary)

            def write(pokemon_records, biome_records=biomes, boss_records=bosses):
                for name, rows in (("moves", moves), ("pokemon", [*pokemon_records, legend]),
                                   ("biomes", biome_records), ("bosses", boss_records)):
                    (target / f"{name}.json").write_text(json.dumps(rows), encoding="utf-8")

            write([record])
            data = load_data(target)
            lapras, suicune = data.pokemon
            self.assertEqual(data.guards["flooded"], (lapras,))
            self.assertEqual(data.filter_pokemon(rarity="rare", pokemon_type="Ice"), (lapras,))
            self.assertEqual(data.bosses, (suicune,))
            self.assertEqual(data.boss_info["suicune"].burst.name, "Surf")
            write([{**record, "rarity": "mega"}], boss_records=[*bosses, {"id": "lapras", "hp": 4.5, "raid": True}])
            self.assertTrue(load_data(target).boss_info["lapras"].raid)
            for broken, error in (({"moves": ["missing-move"]}, "unknown move id"),
                                  ({"moves": [["surf"]]}, "distinct move ids"),
                                  ({"rarity": None}, "unknown rarity"),
                                  ({"shiny_eligible": "yes"}, "shiny eligibility"),
                                  ({"underground": "yes"}, "underground")):
                write([{**record, **broken}])
                with self.assertRaisesRegex(ValueError, error):
                    load_data(target)
            write([record, record])
            with self.assertRaisesRegex(ValueError, "Duplicate pokemon id"):
                load_data(target)
            write([record], [{**biomes[0], "guards": ["nobody"]}])
            with self.assertRaisesRegex(ValueError, "guards"):
                load_data(target)
            for broken in ({"id": "lapras"}, {"raid": True}, {"counter": "missing-move"}, {"hp": 0}):
                write([record], biomes, [{**bosses[0], **broken}])
                with self.assertRaises(ValueError):
                    load_data(target)

    def test_level_100_conversion_is_explicit(self):
        stats = level_100_stats({"hp": 100, "attack": 110, "defense": 90,
                                 "special_attack": 85, "special_defense": 90,
                                 "speed": 60})
        self.assertEqual(stats, Stats(310, 225, 185, 175, 185, 125))

    def test_status_only_move_has_no_direct_damage(self):
        user = pokemon("Status user", ("Ghost",),
                       (Move("Will-O-Wisp", "Fire", 0, "status", 0.85, "burn", 1),))
        target = pokemon("Target", ("Normal",), ())
        self.assertEqual(best_damage(user, target), 0)

    def test_underground_guards_are_one_fight_in_eleven_with_doubled_stats(self):
        candidate = pokemon("Candidate", ("Normal",), (GROUND,))
        wild = pokemon("Wild", ("Rock",), (ROCK,))
        guard = pokemon("Guard", ("Rock",), (ROCK,))
        doubled = Pokemon("big", "Big", guard.types, guard.stats.scaled(2), guard.moves,
                          "common", True)
        pool, weights = underground_pool([wild], ("Rock",), (guard,))
        self.assertEqual([p.stats for p in pool], [wild.stats, doubled.stats])
        score = pool_scores(candidate, pool, weights)
        self.assertAlmostEqual(score.offense, 1 / (
            hits_to_ko(candidate, wild) ** (10 / 11) * hits_to_ko(candidate, doubled) ** (1 / 11)))
        incoming = (best_damage(wild, candidate, attacker_candidate=False) ** (10 / 11)
                    * best_damage(doubled, candidate, attacker_candidate=False) ** (1 / 11))
        self.assertAlmostEqual(score.defense, candidate.combat_stats().hp / (MEAN_ROLL * incoming))

    def test_scraper_parses_bundle_literals_without_executing(self):
        from scrape import Parser, Spread
        src = 'x={a:!0,"b-c":[1,.5,1/0,-2,3e4],d:"q\\"uo",e:[{f:void 0},...[["heat","H"]].map(([s])=>({s:`(${s})`}))]};'
        value = Parser(src, 2).value()
        self.assertEqual(value["a"], True)
        self.assertEqual(value["b-c"], [1, 0.5, float("inf"), -2, 30000])
        self.assertEqual(value["d"], 'q"uo')
        self.assertEqual(value["e"][0], {"f": None})
        self.assertIsInstance(value["e"][1], Spread)
        self.assertEqual(list(value["e"][1]), [["heat", "H"]])


class CacheTests(unittest.TestCase):
    def reach(self, source: str) -> tuple[str, ...]:
        """What f reaches in a module with this source."""
        import cache
        with tempfile.TemporaryDirectory() as d:
            file = Path(d) / "module.py"
            file.write_text(source, encoding="utf-8")
            scope = {"__name__": "module"}
            exec(compile(source, str(file), "exec"), scope)
            return cache.reach(scope["f"])

    def test_key_follows_the_code_a_function_reaches(self):
        source = "K = 2\nclass P:\n    def hp(self):\n        return K\ndef g(p):\n    return p.hp()\ndef f(p):\n    return g(p)\ndef other():\n    return 1\n"
        key = self.reach(source)
        self.assertEqual(key, self.reach(source.replace("def f(p):\n", "def f(p):\n    \"\"\"Doc.\"\"\"  # Why.\n")))
        self.assertEqual(key, self.reach(source.replace("return 1", "return 2")))  # f never calls other().
        self.assertNotEqual(key, self.reach(source.replace("K = 2", "K = 3")))  # Through g, then a method.

    def test_each_computes_only_what_is_missing(self):
        import cache
        calls = []

        class Workers:
            def map(self, f, items, chunksize):
                calls.append(list(items))
                return map(f, calls[-1])

        with tempfile.TemporaryDirectory() as d, patch.object(cache, "ROOT", Path(d)), patch.object(cache, "workers", Workers):
            cache._db.cache_clear()
            try:
                for items, base in (([1, 2], 10), ([2, 3], 10), ([2], 11)):
                    self.assertEqual(cache.each(add, items, base=base), [x + base for x in items])
            finally:
                cache._db().close()
                cache._db.cache_clear()
        self.assertEqual(calls, [[1, 2], [3], [2]])


def add(x, base):
    return x + base


class VersionTests(unittest.TestCase):
    def test_bump_follows_the_commit_prefixes(self):
        from export import bump
        self.assertEqual(bump("1.0.0", []), "1.0.0")
        self.assertEqual(bump("1.0.0", ["fix: a", "feat: b", "chore: c", "style: d", "fix(page): e", "features"]), "1.1.2")


class TeamRunTests(unittest.TestCase):
    def test_depth(self):
        from teams import depth
        costs = [{0: [0.5, 2.0], 1: [0.5, 2.0], 2: [0.5, 0.25]}] * 9
        floor = lambda camp=False: ((0,), camp, -1)  # Opponent 0, no guard.
        # Each member takes two fights at half its HP: 6 floors, the 7th wipes the team.
        self.assertEqual(depth((0, 1, 2), costs, [[floor()] * 20], n_wild=1), 6)
        # A camp after floor 5 revives everyone: 5 + 6 floors.
        self.assertEqual(depth((0, 1, 2), costs, [[floor()] * 4 + [floor(True)] + [floor()] * 15], n_wild=1), 11)
        # The cheapest member fights: member 2 (0.25) beats opponent 1 four times before
        # the others (2.0, half a KO each) finish the job: 4 + 0.5 + 0.5 floors -> 5.
        self.assertEqual(depth((0, 1, 2), costs, [[((1,), False, -1)] * 20], n_wild=2), 5)
        # Two wild fights a floor halve it, and the guard (opponent 1) comes after a heal.
        self.assertEqual(depth((0, 1, 2), costs, [[((0, 0), False, -1)] * 20], n_wild=1), 3)
        self.assertEqual(depth((0, 1), [{0: [0.9, 0.9], 1: [0.9, 0.9]}] * 9, [[((0,), False, 0)] * 20], n_wild=1), 20)

    def test_runs_add_wild_fights_past_floor_250(self):
        from teams import FIRST, extra_fights, runs
        self.assertEqual([extra_fights(f) for f in (250, 325, 400, 440)], [0, 1, 2, 2])
        fights = [[len(run[f - FIRST][0]) for run in runs(400, 5, 3, seed=1)] for f in (325, 340, 440)]
        self.assertEqual([set(x) for x in fights], [{2}, {2, 3}, {3}])
        self.assertAlmostEqual(sum(fights[1]) / 400, 2.2, delta=0.07)

    def test_candy_foe(self):
        from teams import candy_foe
        self.assertEqual([candy_foe(WATER, f).stats for f in (56, 59)], [WATER.stats] * 2)  # Level 100, no rank yet.
        for floor, mult in ((60, 1.15), (79, 1.15 ** 4), (80, 1.15 ** 5), (90, 1.15 ** 5 * 1.4)):
            self.assertAlmostEqual(candy_foe(WATER, floor).stats.attack, WATER.stats.attack * mult)
        first, s = candy_foe(WATER, 1).stats, WATER.stats  # Level 80, each level of difference worth 6% damage.
        self.assertAlmostEqual(first.speed, (s.speed - 5) * 0.8 + 5)
        self.assertAlmostEqual(first.defense, ((s.defense - 5) * 0.8 + 5) / 1.06 ** 20)
        self.assertAlmostEqual(first.attack, ((s.attack - 5) * 0.8 + 5) * 34 / 42 / 1.06 ** 20)

    def test_candy_search(self):
        """Six members, at most one mega, healed after every 24 fights."""
        from teams import CANDY_BLOCK, search
        costs = [{m: [0.2 if m < 2 else 0.3 + m / 100] for m in range(8)}] * 2  # 0 and 1 are the best, and clash.
        plan = [[((0,), i % CANDY_BLOCK == CANDY_BLOCK - 1, -1) for i in range(CANDY_BLOCK * 2)]]
        tried = search(({"pool": list(range(8)), "costs": costs, "wild": 1, "clashes": {(0, 1), (1, 0)}, "size": 6,
                         "band": CANDY_BLOCK, "mid": costs[0], "plan": plan}, [], set()))
        best = max(tried, key=tried.get)
        self.assertEqual(len(best), 6)
        self.assertFalse({0, 1} <= set(best))
        self.assertTrue({0, 1} & set(best))

    def test_twins(self):
        """A non-shiny twin joins only once its shiny is taken, and lacks only the shiny bonus."""
        from teams import search, with_twins
        shiny, twin = with_twins([WATER])
        self.assertEqual(twin.combat_stats(), shiny.stats)
        self.assertEqual(shiny.combat_stats(), shiny.stats.scaled(1.1))
        costs = [{0: [0.2], 1: [0.9], 2: [0.9], 3: [0.9], 4: [0.25]}]  # 4 is 0's twin.
        prep = {"pool": [0, 1, 2, 3, 4], "costs": costs, "wild": 1, "clashes": set(), "shiny": {4: 0}, "size": 3,
                "band": 50, "mid": costs[0], "plan": [[((0,), False, -1)] * 40]}
        best = lambda tried: set(max(tried, key=tried.get))
        self.assertLessEqual({0, 4}, best(search((prep, [], set()))))  # Both in one team.
        self.assertIn(4, best(search((prep, [], {0}))))  # The shiny is in another team.
        clash = {**prep, "clashes": {(0, 4), (4, 0)}}  # A mega or a single-form group: never both.
        self.assertFalse(any({0, 4} <= set(t) for t in search((clash, [], set()))))

    def test_foe_status(self):
        from scorer import foe_status
        poisoner = pokemon("Poisoner", ("Poison",), (ROCK, TOXIC))
        # Lands 0.3 x 0.75 a turn while unpoisoned, lasts 5: held 1.125 / 2.125 of the turns,
        # and the status move is used 30% of the remaining ones.
        share, dot, lost, confused = foe_status(poisoner, WATER, ROCK)
        self.assertAlmostEqual(dot, 1.125 / 2.125)
        self.assertAlmostEqual(share, 0.3 * (1 - dot))
        self.assertEqual(lost, 0)
        self.assertEqual(foe_status(poisoner, pokemon("Steel", ("Steel",), (ROCK,)), ROCK), (0, 0, 0, 0))

    def test_clash(self):
        from teams import clash as clash_with
        rules = {"mega": ["tyranitar-mega", "kyogre-primal"], "single": ["arceus", "kyurem", "rotom"],  # As scraped: data/rules.json.
                 "apart": [["reshiram", ["kyurem", "kyurem-white"]], ["zekrom", ["kyurem", "kyurem-black"]]]}
        clash = lambda a, b: clash_with(a, b, rules)
        self.assertTrue(clash("arceus", "arceus-fire"))
        self.assertTrue(clash("rotom-wash", "rotom-heat"))
        self.assertTrue(clash("kyurem-black", "zekrom"))
        self.assertTrue(clash("reshiram", "kyurem"))
        self.assertFalse(clash("reshiram", "kyurem-black"))
        self.assertFalse(clash("reshiram", "zekrom"))
        self.assertFalse(clash("castform-sunny", "castform-rainy"))  # Not a single-form group.
        self.assertTrue(clash("tyranitar-mega", "kyogre-primal"))  # One mega per team.
        self.assertFalse(clash("tyranitar-mega", "tyranitar"))


class ChapterTests(unittest.TestCase):
    def test_chapter_deaths(self):
        from scorer import chapter_deaths
        # HP carries over within a stretch (0.4 x 3 kills once), heals reset it; two runs averaged.
        self.assertEqual(chapter_deaths([0.4, 1.0], [[[0, 0, 0], [0, 0]], [[1], [0]]]), 1)

    def test_hits_to_ko(self):
        from scorer import hits_to_ko
        self.assertEqual(hits_to_ko(1 / 0.85), 1)  # The lowest roll still KOs.
        self.assertTrue(2 < hits_to_ko(0.5) < 3)  # Two rolls rarely reach 100% (crits only).
        self.assertEqual(hits_to_ko(0), inf)
        self.assertAlmostEqual(hits_to_ko(0.01), 100 / MEAN_ROLL + 0.5)  # Long fights: the mean.


if __name__ == "__main__":
    unittest.main()
