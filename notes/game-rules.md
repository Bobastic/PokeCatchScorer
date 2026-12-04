# PokeCatch game rules

What the scorer relies on, from the game bundle. Data files first, then the mechanics.

## Data (`scrape.py`)

`scrape.py` downloads the game's public bundle from its CDN (no account, no game API) and **parses** its data literals without executing any game code. It then writes `data/pokemon.json`, `moves.json`, `biomes.json`, `bosses.json`, `chasm.json` (the Giant Chasm tab's opponents) and `league.json` (the League tab's trainers); `data/` is gitignored, so regenerate it after game updates. The game's rarity and learnset rules are ported from the bundle, and `scrape.py` asserts a few constants (type chart, shiny bonus, guard and boss rules) so a game change fails loudly instead of silently. Region bounds (`a.STORY.REGIONS`) and team rules are read from the bundle (`data/rules.json`); bundle-generated forms or boss zones it doesn't know yet (a new region's) are skipped with a warning instead of failing the update.

- `pokemon.json`: `id`, French `name`, `dex` number, ordered `types`, six `base_stats`, `rarity`, `shiny_eligible`, `underground` (can be an underground/tower opponent) and the list of move ids available at level 100 (no four-move cap): damaging moves, then the status moves the AI can use, in the game's learn order (the AI uses the last one that works on the target). `sprite_bounds` is the sprite's content box, for the web page. Forms are independent records.
- `moves.json`: `id`, French `name`, `type`, `category`, battle `power`, the game's `accuracy` (0–1), and `status`/`status_chance` for moves with an effect (capped like the game: 30% for damaging moves, 75% for status moves and signatures; a status move's chance is its accuracy).
- `names-en.json`: French → English names (Pokémon, moves, biomes) from the game's English language pack, for the web page's flag toggle (top right; the choice is remembered in the browser). The toggle switches the whole page: UI strings live in the `I18N` table of `docs/index.html`, and its CSS only uses the design tokens declared on `:root`.
- `biomes.json`: `id`, French `name`, theme `types` and the `guards` pool.
- `bosses.json`: boss `id`, its elite-5 `hp` multiplier, and the zone's fixed `counter`/`burst` move when it has one.

`data_loader.py` validates everything. `GameData.filter_pokemon(rarity=..., pokemon_type=...)` filters candidates *after* grading, so filters never change grades.

## Mechanics

Verified in the game code (build `355cbfe644`, 2026-11-30) unless marked *(player)*: confirmed in-game by a player.

**Roster and stats**
- 649 species (Gen 1–5) plus forms (Rotom ×5, Deoxys, Giratina-O, Shaymin-S, Arceus ×16, Kyurem B/W, Therians, Meloetta-P, Genesect ×4, Wormadam, Gastrodon, Deerling/Sawsbuck, Castform). Ditto (Transform only) and the event-only `unique` Pikachu are skipped.
- Everything is compared at level 100 and rank 0. Stats: `HP = ⌊2·base·L/100⌋ + L + 10`, `other = ⌊2·base·L/100⌋ + 5`, so `2·base + 110` / `2·base + 5` at level 100. Rank-ups multiply stats by 1.15 per rank (not modeled for candidates).
- Battle HP is the HP stat × `min(2.5, 1 + 1.5·L/100)` (×2.5 at level 100), ×1.1 outside legendary zones.
- Shiny: ×1.1 on every stat. Candidates are scored as shiny when eligible; opponents never are. Legendaries can never be shiny; since the December 2026 update every other species can *(player)*. Porygon and Maractus shinies come from the game corner *(player)*.
- Rarity is computed, not stored: capture rate (≤45 rare, ≤120 uncommon), evolution stage, base-stat total (≥500 rare, ≥450 uncommon), a `TIER_MIN` override list and inheritance from the pre-evolution; spot-checked in game *(player)*. Mythicals count as legendary. Rarity and type are **filters**, not score multipliers.

**Moves and damage**
- Moves at level 100: own learnset plus every pre-evolution's, minus a weaker same-type move learned later, minus a blacklist (Explosion, OHKO moves, Counter, Fake Out…). Multi-hit moves use expected total power; a few legendary signature moves get boosted power.
- **Accuracy ignores the move's listed value**: 100% at power ≤40, falling linearly to 80% at power ≥150.
- Damage: `((2L/5+2) × power × Atk/Def / 50 + 2) × STAB × weather × type`, plus a 0.85–1 roll and crits. Type effectiveness uses the modern chart with Fairy. In battle, the AI uses the move maximizing this × accuracy.
**Status** (same rules in adventure, underground and tower: the underground runs the adventure engine)
- Each turn the AI picks the last status move in learn order whose status the target can get right now (not type-immune, not already holding that kind) and uses it 30% of the time. Otherwise it attacks, and the attack's own effect can trigger on a hit. One major status (burn, poison, paralysis, sleep, freeze) at a time; confusion stacks on top, so a burned target can still be confused (and the AI switches to its confusion move once the target is burned). Type immunities: burn–Fire, poison–Poison/Steel, freeze–Ice.
- Burn/poison: 1/8 of max HP per turn for 5 turns (bosses: 1/60 for 4 turns); burn also cuts Atk and poison SpA by 25%. Paralysis: 25% skipped turns for 3 turns. Sleep: 1–3 skipped turns, Def −25%. Freeze: skipped turns until a 20% thaw, SpD −25%. Confusion: 2–5 turns, 33% self-hit. Bosses lock for at most 2 turns, then resist sleep/freeze for a while; sleep, freeze and paralysis land less often each time. The scorer values every status alike (see scoring.md).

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

**League**: each region's Elite Four and champion (Unova: N, then Ghetis). The scored mode is the elite league (tier 5): every trainer's team at level 100 and rank 5 (rank = tier), HP ×1.3 × the trainer's power × (6 / team size)^0.7 (Sinnoh's Elite Four have 5, Unova's 4), damage ×1.3 × power, status chances ×0.6 (`ELITE.RESIST`). A heal precedes each trainer, and the trainers before them (`LEAGUE_TEAMS`) aren't in elite runs. Fights are 1v1 with the auto-switch; only one legendary per elite team (`ELITE.LEGENDS`).
