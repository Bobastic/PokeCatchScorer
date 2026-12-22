"""Load and validate independent Pokémon/form, move, and biome records."""

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path

from scorer import BossInfo, Move, Pokemon, Stats, TYPE_CHART


RARITIES = {"common", "uncommon", "rare", "legendary", "mega"}  # mega: megas and primals of legendaries ("Suprême").
STATUSES = ("burn", "poison", "paralysis", "sleep", "freeze", "confusion", "tri")
STAT_NAMES = ("hp", "attack", "defense", "special_attack", "special_defense", "speed")


def fingerprint(*paths: Path) -> str:
    """Hash of a step's inputs, code included: stored in its output, so it reruns only when one changed."""
    # Read as text, so Windows and Linux line endings give the same hash.
    return hashlib.sha256("\0".join(f"{p.name}\0{p.read_text(encoding='utf-8')}" for p in paths).encode()).hexdigest()[:16]


@dataclass(frozen=True)
class GameData:
    pokemon: tuple[Pokemon, ...]
    moves: dict[str, Move]
    biomes: dict[str, tuple[str, ...]]
    guards: dict[str, tuple[Pokemon, ...]]  # Per biome; empty when the data has none.
    boss_info: dict[str, BossInfo]  # Elite-5 boss fights (legendary zones, roaming legendaries and mega raids).

    @property
    def bosses(self) -> tuple[Pokemon, ...]:
        return tuple(pokemon for pokemon in self.pokemon if pokemon.id in self.boss_info)

    def filter_pokemon(self, *, rarity: str | None = None,
                       pokemon_type: str | None = None) -> tuple[Pokemon, ...]:
        """Filter candidates without changing the roster used for score normalization."""
        if rarity is not None and (not isinstance(rarity, str) or rarity not in RARITIES):
            raise ValueError(f"Unknown rarity: {rarity}")
        if pokemon_type is not None and (not isinstance(pokemon_type, str)
                                         or pokemon_type not in TYPE_CHART):
            raise ValueError(f"Unknown type: {pokemon_type}")
        return tuple(pokemon for pokemon in self.pokemon
                     if (rarity is None or pokemon.rarity == rarity)
                     and (pokemon_type is None or pokemon_type in pokemon.types))


def _records(path: Path) -> list[dict]:
    with path.open(encoding="utf-8") as file:
        records = json.load(file)
    if not isinstance(records, list) or any(not isinstance(record, dict) for record in records):
        raise ValueError(f"{path}: expected a list of records")
    return records


def _id(record: dict, kind: str) -> str:
    value = record.get("id")
    if not isinstance(value, str) or not value:
        raise ValueError(f"{kind}: id must be a nonempty string")
    return value


def _types(values: object, label: str, *, max_types: int = 3) -> tuple[str, ...]:
    if (not isinstance(values, list) or not 1 <= len(values) <= max_types
            or any(not isinstance(value, str) or value not in TYPE_CHART for value in values)
            or len(set(values)) != len(values)):
        raise ValueError(f"{label}: expected 1–{max_types} distinct known types")
    return tuple(values)


def _number(value: object, label: str, *, zero_allowed: bool = False) -> float:
    if (isinstance(value, bool) or not isinstance(value, (int, float))
            or not (value >= 0 if zero_allowed else value > 0)
            or not value < float("inf")):
        raise ValueError(f"{label}: expected a finite {'nonnegative' if zero_allowed else 'positive'} number")
    return float(value)


def level_100_stats(base_stats: object) -> Stats:
    """The game's level-100 stats: HP 2·base + 110, others 2·base + 5 (notes/game-rules.md)."""
    if not isinstance(base_stats, dict) or set(base_stats) != set(STAT_NAMES):
        raise ValueError("base_stats: expected exactly HP/Attack/Defense/SpA/SpD/Speed")
    values = [_number(base_stats[key], f"base_stats.{key}") for key in STAT_NAMES]
    return Stats(2 * values[0] + 110, *(2 * value + 5 for value in values[1:]))


def load_data(directory: Path) -> GameData:
    """Load and validate the scraped dataset (see scrape.py)."""
    moves: dict[str, Move] = {}
    for record in _records(directory / "moves.json"):
        move_id = _id(record, "move")
        if move_id in moves:
            raise ValueError(f"Duplicate move id: {move_id}")
        name = record.get("name")
        category = record.get("category")
        move_type = record.get("type")
        if not isinstance(name, str) or not name or not isinstance(move_type, str) or move_type not in TYPE_CHART:
            raise ValueError(f"{move_id}: invalid move name or type")
        if not isinstance(category, str) or category not in ("physical", "special", "status"):
            raise ValueError(f"{move_id}: invalid category")
        power = _number(record.get("power"), f"{move_id}.power", zero_allowed=True)
        if (power == 0) != (category == "status"):
            raise ValueError(f"{move_id}: status moves need zero power, attacks positive power")
        accuracy = _number(record.get("accuracy"), f"{move_id}.accuracy", zero_allowed=True)
        chance = _number(record.get("status_chance", 0), f"{move_id}.status_chance",
                         zero_allowed=True)
        status = record.get("status")
        if accuracy > 1 or chance > 1 or status not in (None, *STATUSES):
            raise ValueError(f"{move_id}: invalid probability or status")
        if chance and not status:
            raise ValueError(f"{move_id}: status chance requires a status")
        moves[move_id] = Move(name, move_type, power, category, accuracy, status, chance)

    pokemon: list[Pokemon] = []
    ids: set[str] = set()
    for record in _records(directory / "pokemon.json"):
        pokemon_id = _id(record, "pokemon")
        if pokemon_id in ids:
            raise ValueError(f"Duplicate pokemon id: {pokemon_id}")
        ids.add(pokemon_id)
        rarity = record.get("rarity")
        if not isinstance(rarity, str) or rarity not in RARITIES:
            raise ValueError(f"{pokemon_id}: unknown rarity {rarity!r}")
        shiny_eligible = record.get("shiny_eligible")
        if not isinstance(shiny_eligible, bool):
            raise ValueError(f"{pokemon_id}: invalid shiny eligibility")
        name = record.get("name")
        if not isinstance(name, str) or not name:
            raise ValueError(f"{pokemon_id}: missing name")
        move_ids = record.get("moves")
        if (not isinstance(move_ids, list) or not move_ids
                or any(not isinstance(move_id, str) for move_id in move_ids)
                or len(set(move_ids)) != len(move_ids)):
            raise ValueError(f"{pokemon_id}: expected distinct move ids")
        if any(move_id not in moves for move_id in move_ids):
            raise ValueError(f"{pokemon_id}: unknown move id")
        underground = record.get("underground", True)
        tower = record.get("tower", underground)
        if not isinstance(underground, bool) or not isinstance(tower, bool):
            raise ValueError(f"{pokemon_id}: underground and tower must be booleans")
        pokemon.append(Pokemon(pokemon_id, name,
                               _types(record.get("types"), pokemon_id, max_types=2),
                               level_100_stats(record.get("base_stats")),
                               tuple(moves[move_id] for move_id in move_ids),
                               rarity, shiny_eligible, underground, tower))

    biomes: dict[str, tuple[str, ...]] = {}
    guards: dict[str, tuple[Pokemon, ...]] = {}
    by_id = {p.id: p for p in pokemon}
    for record in _records(directory / "biomes.json"):
        biome_id = _id(record, "biome")
        if biome_id in biomes:
            raise ValueError(f"Duplicate biome id: {biome_id}")
        biomes[biome_id] = _types(record.get("types"), biome_id)
        guard_ids = record.get("guards", [])
        if (not isinstance(guard_ids, list) or len(set(guard_ids)) != len(guard_ids)
                or any(g not in by_id for g in guard_ids)):
            raise ValueError(f"{biome_id}: guards must be distinct known pokemon ids")
        guards[biome_id] = tuple(by_id[g] for g in guard_ids)
    boss_info: dict[str, BossInfo] = {}
    for record in _records(directory / "bosses.json"):
        boss_id = _id(record, "boss")
        raid = record.get("raid", False)
        if (not isinstance(raid, bool) or boss_id not in by_id or boss_id in boss_info
                or by_id[boss_id].rarity != ("mega" if raid else "legendary")):
            raise ValueError(f"{boss_id}: bosses must be distinct legendary pokemon ids (raids: mega)")
        special = {}
        for key in ("counter", "burst"):
            move_id = record.get(key)
            if move_id is not None and (move_id not in moves or moves[move_id].category == "status"):
                raise ValueError(f"{boss_id}: {key} must be a known damaging move")
            special[key] = moves[move_id] if move_id else None
        boss_info[boss_id] = BossInfo(hp=_number(record.get("hp"), f"{boss_id}.hp"), raid=raid, **special)
    return GameData(tuple(pokemon), moves, biomes, guards, boss_info)
