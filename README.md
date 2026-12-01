# PokeCatch scorer

**Separate offensive and defensive rankings** of PokeCatch Pokémon for boss fights, underground biomes and the Battle Tower, computed from the game's real data. Grades are relative measures within one matchup, not predictions of time to win.

**Live page**: https://bobastic.github.io/PokeCatchScorer/

```
uv run scrape.py                                   # build data/ from the game's public bundle
uv run rank.py boss mewtwo --rarity legendary      # best legendary against Mewtwo
uv run rank.py biome dark --rarity uncommon        # best uncommon for the Obscurs biome
uv run rank.py tower --type Flying --sort speed    # Flying types for the tower, by speed
uv run rank.py tower --floor 140 --rarity common   # tower floor 140 (opponents ranked up)
uv run teams.py                                    # best, A and B underground teams per biome into data/teams.json (~1 min), before export.py
uv run python -m unittest -v test_scorer
uv run --with playwright python smoke.py           # page check before publishing (see Updating the site)
```

**Updating the site**: run the *Update data* workflow from the repo's Actions tab (works from the GitHub mobile app). It runs scrape, tests, teams, export and `smoke.py` (no fewer Pokémon, bosses or biomes than the live page, and every tab renders without a JavaScript error), then commits `docs/scores.js`. A failed run publishes nothing, so the site stays as it was. *Undo last data update* reverts the last data commit. To try changes without touching the site, run the workflow on another branch.

**Web page**: `uv run export.py` (~1 min) precomputes every ranking into `docs/scores.js` (committed, so GitHub Pages can serve `docs/` as is), then open `docs/index.html` directly in a browser. It has three tabs (Bosses, Underground, Tower). Bosses and Underground show a top 20 (the mean grade over every boss or biome, ±10 cards at a time), then a full ranking per boss or biome (each column scrolls); Tower shows a top 50 of its single ranking at base stats. Rarity and type are toggle tags: selected rarities are combined, and a Pokémon matches if it has any selected type. An Overall tab ranks (top 50) the mean of the three tabs' scores. Click a Pokémon for its stats, moves and breakdown: each grade's formula with its parts colored and their values (moves, damage, status chances, slowest KOs, hardest hitters); from the overall ranking, its best and worst bosses or biomes. The view is kept in the URL hash, so it can be bookmarked. Sprites load from the game's site, cropped with its `SPRITE_BOUNDS`.

`rank.py` options: `--rarity common|uncommon|rare|legendary`, `--type <Type>`, `--top N`, `--sort offense|defense|sum|speed` (tower: sum includes speed) and `--floor N` (tower). In boss rankings, `+Toxik` after a name is a status move the AI uses against that boss (several when it confuses on top of a major status). Ids are the English slugs (`mewtwo`, `rotom-heat`, `kyurem-black`); names are the game's French ones.

## Data (`scrape.py`)

`scrape.py` downloads the game's public bundle from its CDN (no account, no game API) and **parses** its data literals without executing any game code. It then writes `data/pokemon.json`, `moves.json`, `biomes.json`, `bosses.json` and `chasm.json` (the Giant Chasm tab's opponents); `data/` is gitignored, so regenerate it after game updates. The game's rarity and learnset rules are ported from the bundle, and `scrape.py` asserts a few constants (type chart, shiny bonus, guard and boss rules) so a game change fails loudly instead of silently. Region bounds (`a.STORY.REGIONS`) and team rules are read from the bundle (`data/rules.json`); bundle-generated forms or boss zones it doesn't know yet (a new region's) are skipped with a warning instead of failing the update.

- `pokemon.json`: `id`, French `name`, `dex` number, ordered `types`, six `base_stats`, `rarity`, `shiny_eligible`, `underground` (can be an underground/tower opponent) and the list of move ids available at level 100 (no four-move cap): damaging moves, then the status moves the AI can use, in the game's learn order (the AI uses the last one that works on the target). `sprite_bounds` is the sprite's content box, for the web page. Forms are independent records.
- `moves.json`: `id`, French `name`, `type`, `category`, battle `power`, the game's `accuracy` (0–1), and `status`/`status_chance` for moves with an effect (capped like the game: 30% for damaging moves, 75% for status moves and signatures; a status move's chance is its accuracy).
- `names-en.json`: French → English names (Pokémon, moves, biomes) from the game's English language pack, for the web page's flag toggle (top right; the choice is remembered in the browser). The toggle switches the whole page: UI strings live in the `I18N` table of `docs/index.html`, and its CSS only uses the design tokens declared on `:root`.
- `biomes.json`: `id`, French `name`, theme `types` and the `guards` pool.
- `bosses.json`: boss `id`, its elite-5 `hp` multiplier, and the zone's fixed `counter`/`burst` move when it has one.

`data_loader.py` validates everything. `GameData.filter_pokemon(rarity=..., pokemon_type=...)` filters candidates *after* grading, so filters never change grades.

## Game rules

Verified in the game code (build `355cbfe644`, 2026-11-30) unless marked *(player)*: confirmed in-game by a player.

**Roster and stats**
- 649 species (Gen 1–5) plus forms (Rotom ×5, Deoxys, Giratina-O, Shaymin-S, Arceus ×16, Kyurem B/W, Therians, Meloetta-P, Genesect ×4, Wormadam, Gastrodon, Deerling/Sawsbuck, Castform). Ditto (Transform only) and the event-only `unique` Pikachu are skipped.
- Everything is compared at level 100 and rank 0. Stats: `HP = ⌊2·base·L/100⌋ + L + 10`, `other = ⌊2·base·L/100⌋ + 5`, so `2·base + 110` / `2·base + 5` at level 100. Rank-ups multiply stats by 1.15 per rank (not modeled for candidates).
- Battle HP is the HP stat × `min(2.5, 1 + 1.5·L/100)` (×2.5 at level 100), ×1.1 outside legendary zones.
- Shiny: ×1.1 on every stat. Candidates are scored as shiny when eligible; opponents never are. Spiritomb and all Rotom forms can never be shiny *(player)*, and neither can legendaries. Porygon and Maractus shinies come from the game corner *(player)*.
- Rarity is computed, not stored: capture rate (≤45 rare, ≤120 uncommon), evolution stage, base-stat total (≥500 rare, ≥450 uncommon), a `TIER_MIN` override list and inheritance from the pre-evolution; spot-checked in game *(player)*. Mythicals count as legendary. Rarity and type are **filters**, not score multipliers.

**Moves and damage**
- Moves at level 100: own learnset plus every pre-evolution's, minus a weaker same-type move learned later, minus a blacklist (Explosion, OHKO moves, Counter, Fake Out…). Multi-hit moves use expected total power; a few legendary signature moves get boosted power.
- **Accuracy ignores the move's listed value**: 100% at power ≤40, falling linearly to 80% at power ≥150.
- Damage: `((2L/5+2) × power × Atk/Def / 50 + 2) × STAB × weather × type`, plus a 0.85–1 roll and crits. Type effectiveness uses the modern chart with Fairy. In battle, the AI uses the move maximizing this × accuracy.
**Status** (same rules in adventure, underground and tower: the underground runs the adventure engine)
- Each turn the AI picks the last status move in learn order whose status the target can get right now (not type-immune, not already holding that kind) and uses it 30% of the time. Otherwise it attacks, and the attack's own effect can trigger on a hit. One major status (burn, poison, paralysis, sleep, freeze) at a time; confusion stacks on top, so a burned target can still be confused (and the AI switches to its confusion move once the target is burned). Type immunities: burn–Fire, poison–Poison/Steel, freeze–Ice.
- Burn/poison: 1/8 of max HP per turn for 5 turns (bosses: 1/60 for 4 turns); burn also cuts Atk and poison SpA by 25%. Paralysis: 25% skipped turns for 3 turns. Sleep: 1–3 skipped turns, Def −25%. Freeze: skipped turns until a 20% thaw, SpD −25%. Confusion: 2–5 turns, 33% self-hit. Bosses lock for at most 2 turns, then resist sleep/freeze for a while; sleep, freeze and paralysis land less often each time. The scorer values every status alike (see below).

**Bosses** are scored in their **elite tier-5** fight, the hardest repeatable one. That covers 45 legendary zones plus the 8 roaming legendaries, 56 bosses in total. Deoxys counts as 4 bosses: its elite fight cycles Normal → Attaque → Défense → Vitesse weekly, the same for every player, while the capture fight picks a form you haven't caught yet. The 4 Genesect drive zones have no elite fight; Arceus is a separate world boss; Phione, Manaphy and the Arceus forms aren't bosses.
- Elite fights are zone fights, roaming legendaries included (they're fought in their zone, e.g. Tour Cendrée). Boss HP is battle HP × 4.5 (team of six) × the zone's multiplier × `ELITE.HP[5]` (1): Mewtwo ×4.87, Deoxys-Attaque ×17.61, roaming legendaries ×10, Therians ×7.7–10.73. A fight lasts ~10–85 rounds for a median team.
- Elite 5 multiplies every status chance by 0.6 (`ELITE.RESIST`); status damage stays 1/60 of the boss's HP per tick (`ELITE.HURT`). Lower tiers aren't scored: tier 1 is 1/44 at ×0.92, so status is worth ~30% more there. Elite power (×1.65) scales the boss's damage only, which cancels out of the grades. Late in a fight few of your Pokémon are usually left, so status keeps paying: the boss score treats fights as endless. Your whole team of six is on the field, and Speed doesn't matter *(player)*.
- **Normal attack**: on its own turn the boss hits one random member with its best move against them.
- **Counter**: every hit the boss takes triggers a counter on a random member at ×0.3. It uses the zone's counter move if defined (only Mewtwo: Confusion). Otherwise the boss uses its lower-median-power STAB move, skipping moves the target is immune to (in zone fights; a roaming legendary met on a route would use its weakest coverage move instead).
- **Burst**: every 8 hits the boss takes (rage), it hits the whole team at full power. It uses the zone's burst move (usually a signature: Psystrike, Sacred Fire, Roar of Time…), otherwise its best move against the whole team. It isn't tied to the boss's first type.

**Underground**: teams of three; up to twelve expeditions a day; each Pokémon goes once a day *(player)*.
- **Biomes**: Inondés Water/Grass/Electric, Volcaniques Fire/Rock/Ground, Cristaux Ice/Psychic/Steel, Obscurs Ghost/Dark/Poison, Anciens Dragon/Fighting, Galeries Normal/Bug/Flying.
- **Opponents**: a uniform random pick per floor among matching species that are non-legendary, non-baby, fully evolved and base forms only (ids up to the last region's, 649 at Unova; assumes every region is completed). The tower uses the same rule, capped at its own `TOWER.MAX_DEX` and skipping regions flagged `wip`. Opponent level is `min(100, 30 + 0.7·(floor−1))`, and stats grow +0.7%/floor past that (floor 101), then +0.2%/floor from floor 200.
- **Start floor**: a run can start at floor 25, 50, 75, 100 or 150 (loot ×1.05–1.3 from floor 50). From floor 100 every opponent is level 100, as scored.
- **Guards**: every 10th floor adds a heal and then a guard: one of the 10 highest-BST matching Sinnoh species, with all stats ×2.
- **Runs**: a run ends when the whole team faints. Any floor also has a 17% chance of a camp (full heal). Fainted members only slow the pace (each floor takes ×1.2 with two left, ×1.8 with one). None of this changes a single fight, so the grades ignore it.

**Battle Tower**
- **Your team**: all your Pokémon (one per species) at level ≥ floor level − 10, ordered by total stats; there's no way to reorder it *(player)*. For each enemy, the game sends whichever of the **6 strongest living** has the best type-matchup score: your best move's effectiveness (+3 strong, −3 resisted, −5 immune), then the enemy's types against you (−2 exposed, +2 resists). The main dev plans to rework this swap logic *(player)*.
- **Fights**: 1v1 *(player)*, acting in Speed order. **No healing during a run**: HP carries over between floors, and a fainted Pokémon is out until the weekly reset.
- **Themes**: each block of 10 floors has a two-type theme. The 18 types are reshuffled into 9 pairs weekly.
- **Opponents**: each floor is 3 opponents drawn uniformly from the theme's pool, using the underground species rule. Every 10th floor is a boss floor drawing from the pool's top 8 by BST, at +3 levels.
- **Opponent strength**: level `min(100, 50 + 1.5·(floor−1))`. Rank points (interpolated: 0 up to floor 35, 3 at 65, 6 at 85, 15 at 160, extrapolated beyond; +2 on boss floors) are split over the floor's 3 opponents, up to 5 ranks each (×1.15 stats per rank); each point beyond 15 adds +10% stats. Floor 140: ×1.75, floor 200: ×2.8.

**League**: fixed trainer teams (`LEAGUE_TEAMS`); not examined yet.

## Scoring (`scorer.py`)

`damage()` is the game formula at level 100 without the random roll, crits or weather. `best_damage()` takes the best available move. Wherever status is counted, hits use the mean roll with crits (×0.944) against battle HP, since status value is a share of max HP.

**Status in offense.** Only burn and poison deal damage; the stat drops and skipped turns aren't modeled separately (except a boss's, in defense). The AI's status move is the game's pick each turn: the last one in learn order whose status the target can get right now. The major status and confusion are tracked independently: whenever a pick exists, it's used 30% of the time, and those turns deal no damage; otherwise the best attack's own status chance applies on a hit.

- **Bosses** use the game's own estimate (`$n`, from its boss auto-team): an endless fight in which the boss holds a status for `4r / (4r + 1)` of the rounds (`r` = chance per round of giving a status, ×0.6 at elite 5, 4 turns each), each worth 1/60 of its HP, and confusion for `3.5c / (3.5c + 1)` (2–5 turns; the two rates depend on each other, solved together). The scorer adds what the game leaves out: the attacks lost to status-move turns, and in defense, the boss's own attacks lost to sleep/freeze and confusion self-hits (1 in 3) and the counters blocked by paralysis.
- **Tower and underground**: fights are short, so a round-by-round expectation tracks whether the target has a status yet (1/8 HP for 5 turns). Tower fights at base stats last 1–3 rounds, so status only pays on deep floors (`--floor`) and for weak attackers.
- **Statuses on your side** (tower and underground defense, underground teams): opponents' statuses hit you too, and a major status outlasts the fight (only its turns or a heal end it), so a candidate holds each one for a steady share of its turns: per kind, `rate × turns / (1 + Σ rate × turns)` (burn/poison 5 ticks of 1/8 battle HP; paralysis 3 turns, 1 in 4 lost; sleep 1–3 lost turns, then a waking turn; freeze until a 1-in-5 thaw). Confusion stacks on top and is tracked separately (2–5 turns, 1 in 3 a 40-power self-hit). Defense counts the damage taken per turn the candidate gets to act: lost turns stretch its fights, and the opponent's status-move turns deal no damage.

| Mode | Offense | Defense | Extra |
| --- | --- | --- | --- |
| Boss | share of boss HP removed per round, status included (endless fight) | `HP / damage taken per round`, the game's own estimate: `normal/6 + 0.3 × counter + 6/8 × burst` (without a zone burst move, the burst is the best move against the candidate itself, as in the game's estimate) | normal, counter and burst damage kept separately |
| Underground | `1 / geometric mean rounds to KO` over the wild pool, guards weighted as 1 fight in 11 at ×2 stats | `HP / geometric mean damage taken per own action` (best hit, burn/poison, confusion self-hits), same weighting | — |
| Tower | `1 / geometric mean rounds to KO` over the tower pool, weighted by how often each species appears (uniform random type pair per floor; boss floors 1 in 10), opponents ranked up for `--floor` | `HP / geometric mean damage taken per own action`, same weighting | speed: weighted fraction of opponents outsped (ties ½); fights are 1v1 in Speed order, so the tower score is the mean of all three grades |

- **Geometric means** over opponents (rounds to KO, incoming hit), so a ×2 matchup and a ×½ one cancel out as on the type chart. An arithmetic mean lets the bad matchups dominate, which favoured all-neutral types like Normal. An opponent immune to all of a candidate's moves counts as the game's 200-round limit (it would fall back to Struggle); an opponent that can't hurt the candidate counts as a 1-damage hit.
- **Grades**: every index maps to a 0–200 grade within its matchup: `200 × xᵏ / (xᵏ + medianᵏ)` with `k = log2 3`, so the median candidate gets 100, twice the median 150 and half of it 50; 0 stays 0 and ∞ becomes 200. The baseline is the full roster, before filters. A tab's top ranking is the mean grade over its bosses or biomes: each grade is relative to its own matchup, so the mean rewards doing well everywhere rather than raw strength against one opponent.
- **Deliberately not modeled**: zone damage multipliers (shared by every candidate of a boss), the burst's whole-team move choice, the boss's own status moves (used 30% of the time when they can land), status stat drops (−25% Atk burned, SpA poisoned, Def asleep, SpD frozen; paralysis also quarters Speed) and skipped enemy turns, status overlap in a team (a boss holds one major status at a time: a second status user makes it more consistent, a third adds little; the game's auto-team counts the second at half), boss floors' +2 tower rank points, per-floor level/stat scaling (it's shared by every opponent on a floor and cancels out of the grades) and the tower's auto-switch (it depends on your other Pokémon, and the dev plans to rework it).

## Underground teams (`teams.py`)

An underground fight is 1v1: against a single wild opponent the game sends the living member with the best matchup (auto-switch, on by default), so a team is worth more than its members' scores. `teams.py` simulates runs from floor 100: a member's cost against an opponent is the share of its HP the fight takes (hits taken, one fewer when it moves first, ×0.9 trainer damage, plus status damage), HP carries over, a member fainting mid-fight hands the rest of the fight to the next best, camps revive everyone, and the run ends when all three have fainted. A Pokémon goes once a day, so no Pokémon is in two teams: the six A teams together clear the most floors in total, then the six B teams do the same with the Pokémon left. Every form counts as its own Pokémon, but a team follows the game's team editor: one form per group flagged `single` (Deoxys, Rotom, Giratina, Shaymin, Arceus, Kyurem, Tornadus, Thundurus, Landorus, Meloetta, Genesect), and Reshiram can't team with Kyurem or Kyurem-White, nor Zekrom with Kyurem or Kyurem-Black (`TEAM_APART`). Opponents' statuses count as in the scores (see Scoring): they're what makes Obscurs hard (Poison types), and why poison-immune Steel and Poison members go there. Floors are at rank 0, so only the comparison between teams means something. The A team beats the top 3 by score in every biome, often by a wide margin. Above them, each biome's best team on its own, repeats allowed (never worse than A). The page shows the best team atop each biome column, then A (left) and B (right).

## Giant Chasm tab

The last Unova chapter (Route 11 to the Giant Chasm, then Alder), cleared by one rank-5 Pokémon (every stat ×1.15⁵). The score is the mean number of actions per run: your attacks plus the opponents' (the opponent skips the last round when you're faster), with damage rolls, crits, accuracy and the 30% of turns spent on a status move. `scrape.py` ports the run: each route's wild and trainer count, its wild pool (`a.HABITATS`, base weights), trainer classes filtering their pool by type, 1–3 Pokémon per trainer (3–4 in Black City), and the stage roll (`STAGE_ODDS` 70/25/5: wild Pokémon favour the base stage and only evolve by level, trainers favour the last stage and evolve any way). Day-only and night-only routes count half each. Alder's team has ×1.3 × 0.99 HP (`GYM_HP_MULT` × the gym's power). The carry's HP carries over between fights until the next Pokémon Center (5 stops per run), and its own lost turns to the opponents' statuses stretch each fight. A wipe restarts the chapter with everyone healed; each carry KO costs 15 actions (`WIPE_ACTIONS`, an estimate of the opponent beating the other five), counted over 200 fixed random runs. Progress is treated as kept after a wipe. Everything is treated as level 100, and double and triple wild battles are not counted. The tab is not part of Overall.

## Open questions

- **Tower attrition**: with no healing, "KOs before fainting" may summarize tower value better than averaging offense, defense and speed. A duel model (whole rounds, speed decides who lands the last hit, a lost fight costs all battle HP) was tried and judged harder to read.
- **League** and the **Arceus world boss**: not modeled yet.
- **Combined weights**: combined offense/defense weights, boss team building and the daily underground assignment remain future work.
