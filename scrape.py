"""Build data/pokemon.json, moves.json and biomes.json from PokeCatch's public game bundle.

Only static CDN files are downloaded (no account, no game API). The bundle is PARSED, never
executed: data literals are read with a small JS-literal parser, and the game's rarity and
learnset rules are ported below from the bundle's Game module. Names are the game's French ones.

Run: uv run scrape.py [--bundle path/to/app.js]
"""

import json
import os
import re
import sys
import urllib.request
from pathlib import Path

from scorer import TYPE_CHART, effectiveness

BOOT_URL = "https://pokecatch-online.pages.dev/boot.js"
OUT = Path(__file__).parent / "data"


def warn(msg: str):  # A GitHub Actions annotation in CI, so it shows on the run's page.
    print(("::warning::" if os.environ.get("GITHUB_ACTIONS") else "warning: ") + msg, file=sys.stderr)


def regions_of(src: str) -> list[dict]:
    """a.STORY.REGIONS; announced regions have no key or dex range yet."""
    return [r for r in literal_after(src, "REGIONS:", src.index("REGIONS:[{key:")) if r.get("key") and r.get("dex")]


def fetch(url: str) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=60) as resp:
        return resp.read().decode("utf-8")


# --- Minimal JS literal parser (objects, arrays, strings, numbers, !0/!1, 1/0, spreads) ---

class Spread(list):
    """`...[tuples].map(...)` inside an array: the tuples, with the generator call skipped."""


class Ref(str):
    """`...expression` inside an array the caller resolves itself (Parser(refs=True)): its source."""


class Parser:
    def __init__(self, src: str, pos: int, refs: bool = False):
        self.s, self.i, self.refs = src, pos, refs

    def ws(self):
        while self.s[self.i] in " \n\t\r":
            self.i += 1

    def peek(self, text: str) -> bool:
        self.ws()
        return self.s.startswith(text, self.i)

    def eat(self, text: str):
        if not self.peek(text):
            raise ValueError(f"expected {text!r} at {self.i}: {self.s[self.i:self.i + 60]!r}")
        self.i += len(text)

    def value(self):
        self.ws()
        c = self.s[self.i]
        if c == "{":
            return self.obj()
        if c == "[":
            return self.arr()
        if c in "\"'`":
            return self.string()
        if c == "!":
            self.i += 1
            return not self.value()
        for word, val in (("true", True), ("false", False), ("null", None), ("void 0", None)):
            if self.s.startswith(word, self.i):
                self.i += len(word)
                return val
        m = re.compile(r"-?(\d+\.?\d*|\.\d+)(e[+-]?\d+)?(/(\d+))?").match(self.s, self.i)
        ident = re.compile(r"[A-Za-z_$][\w$]*(?:\.[\w$]+)*(?=\s*[,}\]])").match(self.s, self.i)
        if not m and ident:  # A variable reference (e.g. `cond:r`, `need:a.CONFIG.X`): its value is unknown.
            self.i = ident.end()
            return None
        if not m:
            raise ValueError(f"unsupported value at {self.i}: {self.s[self.i:self.i + 60]!r}")
        self.i = m.end()
        num = float(m.group(0).split("/")[0])
        if m.group(4) is not None:
            num = num / int(m.group(4)) if int(m.group(4)) else float("inf")
        return int(num) if num.is_integer() and "/" not in m.group(0) else num

    def string(self) -> str:
        q = self.s[self.i]
        j = self.i + 1
        out = []
        while self.s[j] != q:
            if self.s[j] == "\\":
                j += 1
                out.append({"n": "\n", "t": "\t"}.get(self.s[j], self.s[j]))
            else:
                if q == "`" and self.s.startswith("${", j):
                    raise ValueError(f"template interpolation at {j}")
                out.append(self.s[j])
            j += 1
        self.i = j + 1
        return "".join(out)

    def obj(self) -> dict:
        self.eat("{")
        out = {}
        while not self.peek("}"):
            if self.peek("..."):  # `...expr` inside an object: computed fields, skipped.
                self.skip_expr()
                if not self.peek("}"):
                    self.eat(",")
                continue
            if self.s[self.i] in "\"'":
                key = self.string()
            else:
                m = re.compile(r"[\w$]+").match(self.s, self.i)
                key = m.group(0)
                self.i = m.end()
            self.eat(":")
            out[key] = self.value()
            if not self.peek("}"):
                self.eat(",")
        self.eat("}")
        return out

    def arr(self) -> list:
        self.eat("[")
        out = []
        while not self.peek("]"):
            if self.peek("..."):
                self.i += 3
                if self.refs and not self.peek("["):
                    start = self.i
                    self.skip_expr()
                    out.append(Ref(self.s[start:self.i]))
                else:
                    out.append(Spread(self.arr()))
                    self.skip_call()
            else:
                out.append(self.value())
            if not self.peek("]"):
                self.eat(",")
        self.eat("]")
        return out

    def skip_expr(self):
        """Skip to the next `,` or closing bracket at this nesting level (strings respected)."""
        depth = 0
        while True:
            c = self.s[self.i]
            if c in "\"'`":
                q = c
                self.i += 1
                while self.s[self.i] != q:
                    self.i += 2 if self.s[self.i] == "\\" else 1
            elif c in "([{":
                depth += 1
            elif c in ")]}":
                if depth == 0:
                    return
                depth -= 1
            elif c == "," and depth == 0:
                return
            self.i += 1

    def skip_call(self):
        """Skip `.map(...)` / `.flatMap(...)` by bracket matching (strings respected)."""
        self.eat(".")
        while self.s[self.i] != "(":
            self.i += 1
        depth = 0
        while True:
            c = self.s[self.i]
            if c in "\"'`":
                q = c
                self.i += 1
                while self.s[self.i] != q:
                    self.i += 2 if self.s[self.i] == "\\" else 1
            elif c in "([{":
                depth += 1
            elif c in ")]}":
                depth -= 1
                if depth == 0:
                    self.i += 1
                    return
            self.i += 1


def literal_after(src: str, marker: str, start: int = 0):
    pos = src.index(marker, start) + len(marker)
    return Parser(src, pos).value()


def module_at(src: str, name: str) -> int:
    """Position of a.NAME's first literal: `a.NAME=function(){const <minified>=`."""
    return re.compile(rf"a\.{name}=function\(\)\{{const [\w$]+=").search(src).end()


# --- Forms (port of a.FORMS: four entries are generated by .map in the bundle) ---

def read_forms(src: str) -> tuple[dict, dict, list]:
    """a.FORMS's literals: moves some megas add, learnsets some forms replace, then the forms."""
    parser = Parser(src, module_at(src, "FORMS"), refs=True)
    out = []
    for kind in (dict, dict, list):
        if out:
            parser.i = re.compile(r",[\w$]+=").match(src, parser.i).end()
        out.append(parser.value())
        assert isinstance(out[-1], kind), "a.FORMS changed: update read_forms()"
    mega_learn, own_learn, raw = out
    return {int(k): v for k, v in mega_learn.items()}, {int(k): v for k, v in own_learn.items()}, raw


def mega_name(form: dict, base: str) -> str:
    if form["tag"] == "P":
        return f"Primo-{base}"
    return f"Méga-{base}" + (f" {form['tag'][1]}" if len(form["tag"]) > 1 else "")


def expand_forms(raw: list, types_fr: dict, kalos: dict) -> list[dict]:
    forms = []
    for item in raw:
        if isinstance(item, Ref):
            if "a.KALOS?.forms" in item:
                forms += kalos["forms"]
            elif "a.KALOS?.megas" in item:
                forms += [{**m, "mega": True} for m in kalos["megas"]]
            else:
                warn(f"unknown FORMS list {item[:60]!r}: its forms are skipped")
            continue
        if not isinstance(item, Spread):
            forms.append(item)
            continue
        first = item[0][0]
        if first == "heat":  # Rotom
            forms += [{"id": 47901 + i, "base": 479, "slug": f"rotom-{k}", "form": f"Forme {fr}",
                       "types": ["electric", t], "move": mv, "single": True,
                       "stats": {"hp": 50, "atk": 65, "def": 107, "spa": 105, "spd": 107, "spe": 86}}
                      for i, (k, fr, t, mv) in enumerate(item)]
        elif first == "fire":  # Arceus plates
            forms += [{"id": 49301 + i, "base": 493, "slug": f"arceus-{t}", "form": types_fr[t],
                       "types": [t], "plate": t, "single": True} for i, (t, _fr) in enumerate(item)]
        elif first == "summer":  # Deerling / Sawsbuck seasons
            for i, (k, fr) in enumerate(item):
                forms += [{"id": 58501 + i, "base": 585, "slug": f"deerling-{k}", "form": f"Forme {fr}",
                           "types": ["normal", "grass"], "evo": [{"to": 58601 + i, "level": 34}]},
                          {"id": 58601 + i, "base": 586, "slug": f"sawsbuck-{k}", "form": f"Forme {fr}",
                           "types": ["normal", "grass"]}]
        elif first == "douse":  # Genesect drives
            forms += [{"id": 64901 + i, "base": 649, "slug": f"genesect-{k}", "form": f"Module {fr}",
                       "types": ["bug", "steel"], "techno": t, "single": True} for i, (k, fr, t) in enumerate(item)]
        else:  # ponytail: a new region's generated forms are skipped until ported here.
            warn(f"unknown FORMS generator starting with {first!r}: its forms are skipped")
    return forms


def read_evolutions(src: str) -> dict[int, list]:
    """a.EVOLUTIONS, plus the entries appended later (`a.EVOLUTIONS[677]=[...a.EVOLUTIONS[677]||[],{to:..}]`)."""
    evolutions = {int(k): v for k, v in literal_after(src, "a.EVOLUTIONS=").items()}
    for m in re.finditer(r"a\.EVOLUTIONS\[(\d+)\]=\[\.\.\.a\.EVOLUTIONS\[\1\]\|\|\[\],", src):
        parser = Parser(src, m.end())
        added = [parser.value()]
        while not parser.peek("]"):
            parser.eat(",")
            added.append(parser.value())
        evolutions[int(m.group(1))] = evolutions.get(int(m.group(1)), []) + added
    return evolutions


def build(src: str):
    dex_list = literal_after(src, "a.POKEDEX=")
    evolutions = read_evolutions(src)
    moves = literal_after(src, "a.MOVES=")
    types_fr = {k: v["fr"] for k, v in literal_after(src, "a.TYPES=").items()}
    chart = literal_after(src, "a.TYPE_CHART=")
    cfg_at = src.index("a.CONFIG={")
    cfg = {key: literal_after(src, f",{key}:", cfg_at) for key in (
        "MOVE_POWER_OVERRIDES", "SIGNATURE_POWER", "MULTI_HIT", "MULTI_HIT_ODDS", "MOVE_LEVELS",
        "MOVE_FLOOR_FROM", "MOVE_RECHARGE", "MOVE_BLACKLIST", "ACC_CURVE", "TIER_MIN", "TIERS",
        "SHINY_STAT_BONUS", "UNDERGROUND", "LEGEND_ZONE", "STATUS_MOVE_CHANCE", "STATUS_FX",
        "BOSS_STATUS", "ENEMY_HP_PER_ALLY", "ELITE", "TOWER", "CANDY_RUN", "LEVEL_GAP")}
    regions = regions_of(src)
    sinnoh_lo, sinnoh_hi = next(r["dex"] for r in regions if r["key"] == "sinnoh")
    # Opponent pools end at the last region's id (all completed): underground pe(), tower z().
    underground_max = max(151, *(r["dex"][1] for r in regions if not r.get("follows")))
    tower_max = min(cfg["TOWER"]["MAX_DEX"], max(r["dex"][1] for r in regions if not r.get("wip")))

    # The scorer's chart must be the game's chart.
    for atk in TYPE_CHART:
        for dfn in TYPE_CHART:
            game = chart.get(atk.lower(), {}).get(dfn.lower(), 1)
            assert effectiveness(atk, (dfn,)) == game, f"type chart differs: {atk}->{dfn}"
    assert cfg["SHINY_STAT_BONUS"] == 0.1
    assert cfg["ELITE"]["CHROMA"]["ON"], "legendaries can no longer be caught shiny"
    assert (cfg["STATUS_MOVE_CHANCE"], cfg["STATUS_FX"]["DOT_TURNS"], cfg["BOSS_STATUS"]["HURT"],
            cfg["BOSS_STATUS"]["DOT_TURNS"], cfg["ENEMY_HP_PER_ALLY"]) == (0.3, 5, 60, 4, 0.7),         "status rules changed: update scorer.py"

    # a.STATUS: move -> [status, chance %]; type immunities; chance caps (effectOf/capOf).
    status_at = module_at(src, "STATUS")
    status_table = literal_after(src, "", status_at)
    # Minified names change between builds: anchor on the literals' first keys.
    immune_at = re.compile(r"[,\s][\w$]+=(?=\{burn:\[)").search(src, status_at).end()
    immune = literal_after(src, "", immune_at)
    assert immune == {"burn": ["fire"], "poison": ["poison", "steel"], "freeze": ["ice"],
                      "paralysis": ["electric"], "sleep": [], "confusion": []}, "status immunities changed"
    caps_at = re.compile(r"const [\w$]+=(?=\{status:\d+,damaging:)").search(src, status_at).end()
    caps = literal_after(src, "", caps_at)
    signature = set(literal_after(src, "new Set(", caps_at))

    # a.SPECIALS: event copies flagged unique (kept for family counts, never output).
    specials = literal_after(src, "", module_at(src, "SPECIALS"))
    by_id = {p["id"]: p for p in dex_list}
    for sp in specials:  # Some override types, stats and learnset; `label` replaces `name`.
        dex_list.append({**by_id[sp["base"]], "id": sp["id"], "num": sp["base"], "name": sp.get("label", sp.get("name")),
                         "legendary": False, "mythical": False, "unique": True,
                         **{k: sp[k] for k in ("types", "stats") if k in sp},
                         **({"learn": [e for e in sp["learn"] if e[1] in moves]} if "learn" in sp else {})})
    # a.FORMS
    mega_learn, own_learn, raw_forms = read_forms(src)
    kalos_at = src.index("a.KALOS={")
    kalos = {k: literal_after(src, f"{k}:", kalos_at) for k in ("megas", "forms")}
    forms = expand_forms(raw_forms, types_fr, kalos)
    for fm in forms:
        if "evo" in fm:
            evolutions[fm["id"]] = fm["evo"]
    for fm in forms:
        base = by_id[fm["base"]]
        rec = {**base, "id": fm["id"], "num": fm["base"], "types": fm["types"], "key": fm["slug"],
               "mega": bool(fm.get("mega")),
               "name": mega_name(fm, base["name"]) if fm.get("mega") else fm["form"] if fm.get("full")
               else f"{base['name']} ({fm['form']})"}
        if "stats" in fm:
            rec["stats"] = fm["stats"]
        learn = own_learn.get(fm["id"], base["learn"])
        for tag, move in (("plate", "judgment"), ("techno", "techno-blast")):
            if fm.get(tag) and move in moves:
                typed = f"{move}-{fm[tag]}"
                moves[typed] = {**moves[move], "type": fm[tag]}
                learn = [[lv, typed if m == move else m] for lv, m in learn]
        extra = [m for m in [fm.get("move"), *fm.get("moves", [])] if m and m in moves]
        rec["learn"] = [e for e in learn + [[50, m] for m in extra] + mega_learn.get(fm["id"], []) if e[1] in moves]
        dex_list.append(rec)

    dex = {p["id"]: p for p in dex_list}
    for k in literal_after(src, "ONE_ONLY:", cfg_at):  # Event Pokémon: the game flags them unique.
        dex[k]["unique"] = True
    # Team editor (keepOne): one form per group flagged single, base form included; TEAM_APART pairs;
    # one mega or primal, whatever its species (its base species is another Pokémon).
    assert '="mega",' in src and "Une seule Méga par équipe" in src, "mega team rule changed: update teams.py"
    rules = {"mega": [f["slug"] for f in forms if f.get("mega")],
             "single": sorted({by_id[f["base"]]["key"].split("-")[0] for f in forms if f.get("single")}),
             "apart": [[dex[a]["key"], [dex[b]["key"] for b in bs]]
                       for a, bs in literal_after(src, ",TEAM_APART:", cfg_at)],
             "regions": [[r["name"], r["dex"][1]] for r in regions if not r.get("follows")]}

    # Game module: family links replace two evolutions, some species' learnsets are patched.
    for literal in ('{137:[233],233:[474]}', '{360:[[1,"confusion"]],202:[[1,"confusion"],[40,"psychic"]],235:[[1,"tackle"],[30,"body-slam"]]}',
                    '!=="moonblast")', '[36,"giga-drain"],[54,"energy-ball"]', '{475:["feint","fury-cutter","false-swipe"]}', '=new Set([475])',
                    '{379:["iron-head"],480:["mystical-power"],481:["mystical-power"],482:["mystical-power"],475:["psycho-cut"]}'):
        assert literal in src, f"learnset patches changed: {literal}"
    family_links = {137: [233], 233: [474]}
    for k, kids in family_links.items():
        kept = [e for e in evolutions.get(k, []) if e["to"] not in kids]
        if kept:
            evolutions[k] = kept
        else:
            evolutions.pop(k, None)
    for k, extra in {360: [[1, "confusion"]], 202: [[1, "confusion"], [40, "psychic"]],
                     235: [[1, "tackle"], [30, "body-slam"]]}.items():
        dex[k]["learn"] = dex[k]["learn"] + [e for e in extra if e[1] in moves]
    base_of = {f["id"]: f["base"] for f in forms}
    megas = {f["id"] for f in forms if f.get("mega")}
    for p in dex_list:
        if base_of.get(p["id"], p["id"]) == 671:  # Florges
            p["learn"] = [e for e in p["learn"] if e[1] != "moonblast"]
        elif base_of.get(p["id"], p["id"]) == 669:  # Flabébé
            p["learn"] = p["learn"] + [[36, "giga-drain"], [54, "energy-ball"]]
    kept_moves = {379: {"iron-head"}, 480: {"mystical-power"}, 481: {"mystical-power"}, 482: {"mystical-power"},
                  475: {"psycho-cut"}}  # Never dropped as a weaker same-type move.
    removed_moves = {475: {"feint", "fury-cutter", "false-swipe"}}
    ARCEUS = 493
    GALLADE = 475  # Takes its pre-evolution's final learnset instead of merging it before the pruning.

    prevo = {}  # JS iterates integer keys ascending; first evolution into a species wins.
    for k in sorted(evolutions):
        for e in evolutions[k]:
            prevo.setdefault(e["to"], k)
    for k, kids in family_links.items():
        for kid in kids:
            prevo.setdefault(kid, k)

    def raw_power(m: str) -> float:
        power = moves.get(m, {}).get("power") or 0
        hits = cfg["MULTI_HIT"].get(m)
        if hits is None:
            return power
        if isinstance(hits, list):
            return sum(hits)
        if hits == "2-5":
            return power * sum(p * (i + 2) for i, p in enumerate(cfg["MULTI_HIT_ODDS"]))
        return power * hits

    def learn_power(m):  # d(): overrides, then power x hits; signature ignored when learning
        return cfg["MOVE_POWER_OVERRIDES"].get(m, raw_power(m))

    def battle_power(m):  # aa(move, mon): signature power applies in battle
        if m in cfg["SIGNATURE_POWER"]:
            return cfg["SIGNATURE_POWER"][m]
        return learn_power(m)

    def accuracy(m):  # Ue(): damaging moves use the game's power-based accuracy curve
        lo, hi, floor = cfg["ACC_CURVE"]
        power = battle_power(m)
        if power <= 0:
            return (moves[m].get("acc") or 100) / 100
        return (100 - (100 - floor) * min(1, max(0, power - lo) / (hi - lo))) / 100

    # --- Rarity: port of tierIndex() ---
    def non_baby_prevo(k):
        p = prevo.get(k)
        return p if p is not None and p in dex and not dex[p].get("baby") else None

    next_of: dict[int, list] = {}
    for k in prevo:
        if (p := non_baby_prevo(k)) is not None:
            next_of.setdefault(p, []).append(k)
    bst = lambda k: sum(dex[k]["stats"].values())
    legend = lambda k: bool(dex[k].get("legendary") or dex[k].get("mythical"))

    def family(k: int) -> list[int]:
        while (p := non_baby_prevo(k)) is not None:
            k = p
        out, todo = [], [k]
        while todo:
            out.append(x := todo.pop())
            todo += [n for n in next_of.get(x, []) if n in dex and not legend(n) and not dex[n].get("mega")]
        return out

    # Best share of the encounters (%) in any habitat, forms counted as their species.
    encounter: dict[int, float] = {}
    for hab in literal_after(src, "a.HABITATS=").values():
        common = hab.get("base", {})
        for pool in [common, *({**common, **v} for k, v in hab.items() if k not in ("base", "lv") and not k.startswith("quest:"))]:
            total = sum(pool.values())
            for d, w in pool.items():
                d = base_of.get(int(d), int(d))
                encounter[d] = max(encounter.get(d, 0), 100 * w / total if total > 0 else 0)
    mega_tier = lambda k: 2 if bst(k) >= 600 else 1
    can_mega: dict[int, int] = {}  # Species with a non-legendary mega: at least that mega's tier.
    for k in megas:
        if not legend(base_of[k]):
            can_mega[base_of[k]] = max(can_mega.get(base_of[k], 0), mega_tier(k))

    tiers: dict[int, int] = {}

    def tier(k: int) -> int:
        if k in tiers:
            return tiers[k]
        p, base = dex[k], base_of.get(k, k)
        if base != k and k not in megas:
            t = tier(base)
        elif p.get("unique"):
            t = 4
        elif k in megas:
            t = 5 if legend(base) else max(mega_tier(k), min(3, tier(base)))
        elif legend(k):
            t = 3
        else:
            t = 2 if p["captureRate"] <= 45 else 1 if p["captureRate"] <= 120 else 0
            if p.get("baby"):
                t = min([t, *(tier(e["to"]) for e in evolutions.get(k, []) if e["to"] in dex)])
            else:
                pre = x = non_baby_prevo(k)
                share = encounter.get(k, 0)
                while x is not None:
                    share, x = max(share, encounter.get(x, 0)), non_baby_prevo(x)
                strength = max(bst(k), max(map(bst, family(k))) - 100)
                points = (0 if share >= 15 else 1 if share >= 5 else 2) + (2 if strength >= 500 else 1 if strength >= 400 else 0)
                t = 2 if points >= 3 else 1 if points == 2 else 0
                if pre is not None:
                    t = max(t, 1, min(2, tier(pre)))
                t = max(t, cfg["TIER_MIN"].get(str(k), 0), can_mega.get(k, 0))
        tiers[k] = t
        return t

    # --- Level-100 moves: port of the learnAll builder (membership only; levels all <= 100) ---
    def root(k):
        while k in prevo and prevo[k] in dex:
            k = prevo[k]
        return k

    families: dict[str, set] = {}
    for p in dex_list:
        for _, m in p["learn"]:
            families.setdefault(m, set()).add(root(base_of.get(p["id"], p["id"])))

    def evo_level(k) -> int:  # Ye(): when a move learned on evolving (level 0) is learned.
        p = prevo.get(k) or (prevo.get(base_of[k]) if k in base_of and k not in megas else None)
        if p is None:
            return 0
        lv = next((e.get("level", 0) for x in (k, base_of.get(k, k)) for e in evolutions.get(p, []) if e["to"] == x), 0)
        return lv if lv > 1 else max(20, evo_level(p) + 10)

    def floor_level(m):
        power = learn_power(m)
        if power < cfg["MOVE_FLOOR_FROM"]:
            return 0
        return next(lv for cap, lv in cfg["MOVE_LEVELS"] if power <= cap)

    def strict_damaging(m):  # Z()
        return (learn_power(m) > 0 and m not in cfg["MOVE_POWER_OVERRIDES"]
                and m not in cfg["MOVE_BLACKLIST"])

    def level_100_moves(p) -> list[str]:
        def strength(m):  # ge(): uses the learner's base Atk/SpA
            return learn_power(m) * (p["stats"]["atk"] if moves[m]["cat"] == "phys" else p["stats"]["spa"])

        x = p["id"]
        entries = [[lv, m, x] for lv, m in p["learn"] if m not in removed_moves.get(x, ())]
        seen = {m for _, m in p["learn"]}
        if x in megas or x not in prevo and x not in own_learn:
            x = base_of.get(x, x)  # A mega or a form learns its species' pre-evolutions' moves too.
        while x in prevo and prevo[x] in dex and p["id"] != GALLADE:
            x = prevo[x]
            for lv, m in dex[x]["learn"]:
                if m not in seen:
                    seen.add(m)
                    entries.append([lv, m, x])
        entries = [e for e in entries if e[1] in moves and e[1] not in cfg["MOVE_RECHARGE"]]
        for e in entries:
            if e[0] > 0:
                e[0] = max(e[0], floor_level(e[1]))
        dropped = set()
        by_type: dict[str, list] = {}
        for e in entries:
            if strict_damaging(e[1]):
                by_type.setdefault(moves[e[1]]["type"], []).append(e)
        for group in by_type.values():
            best = 0
            for e in sorted((e for e in group if e[0] > 0), key=lambda e: (e[0], strength(e[1]))):
                if strength(e[1]) > best:
                    best = strength(e[1])
                elif len(families[e[1]]) > 1 and e[1] not in kept_moves.get(p["id"], ()):
                    dropped.add(e[1])  # weaker same-type move learned later: the game removes it
        damaging = [m for _, m, _ in entries if m not in dropped
                    and m not in cfg["MOVE_BLACKLIST"] and battle_power(m) > 0]
        # bs(): the AI's status move is the LAST listed one in learn order (stable level sort);
        # it ignores the blacklist, and banning moves in game lets the player pick another.
        status = [m for _, m, _ in sorted(entries, key=lambda e: e[0] or evo_level(e[2]))
                  if m in status_table and battle_power(m) <= 0]
        if p["id"] == GALLADE:
            more, st = level_100_moves(dex[prevo[GALLADE]])
            damaging += [m for m in more if m not in {e[1] for e in entries} - dropped]
            # ponytail: Gallade's and Kirlia's status moves aren't merged by level; fails if that matters.
            assert not status or not set(st) - set(status), "Gallade's status move order: port the levels"
            status = status or st
        assert not set(status) & set(cfg["MOVE_BLACKLIST"]), "blacklisted status move: order port"
        return damaging, status

    def pool_member(p, rarity, cap) -> bool:
        return (p["id"] <= cap and rarity != "legendary" and not p.get("baby")
                and not any(e["to"] <= cap and e["to"] in dex for e in evolutions.get(p["id"], [])))

    category = {"phys": "physical", "spec": "special"}
    # Sprite content box [x1, y1, x2, y2] in the 68x56 sprite, for cropping (web page only).
    bounds = literal_after(src, "a.SPRITE_BOUNDS=")
    out_pokemon, used = [], set()
    for p in dex_list:
        if p.get("unique"):
            continue
        t = tier(p["id"])
        mv, st = level_100_moves(p)
        if not mv:
            warn(f"{p['name']} has no damaging move at level 100; skipped")
            continue
        used.update(mv, st)
        rarity = cfg["TIERS"][t]["key"]
        out_pokemon.append({
            "id": p["key"], "name": p["name"], "dex": p["id"], "species": base_of.get(p["id"], p["id"]),
            "types": [x.capitalize() for x in p["types"]],
            "base_stats": {"hp": p["stats"]["hp"], "attack": p["stats"]["atk"],
                           "defense": p["stats"]["def"], "special_attack": p["stats"]["spa"],
                           "special_defense": p["stats"]["spd"], "speed": p["stats"]["spe"]},
            "rarity": rarity,
            "shiny_eligible": base_of.get(p["id"], p["id"]) != ARCEUS,  # World boss: no shiny catch.
            # Underground B(): ids within completed regions (so never forms), not
            # legendary/mythical/baby/unique, and fully evolved within them. The tower caps lower.
            "underground": pool_member(p, rarity, underground_max),
            "tower": pool_member(p, rarity, tower_max),
            "moves": mv + st,  # status moves last, in the game's learn order
            "sprite_bounds": bounds.get(f"assets/pokemon/{p['id']}.png"),
        })
    # Bosses: the elite tier-5 fight of every legendary zone, weekly mega raid and roaming legendary
    # (a.LegendZones ZONES / MEGA_ZONES / ROAM_ZONES). Elite fights are zone fights; eliteKnobs(): hp = ELITE.BASE.hp x the
    # form's (else the zone's) ELITE_ADJ x ELITE.HP, the zone's own hp being for the capture fight.
    lz, elite = cfg["LEGEND_ZONE"], cfg["ELITE"]
    assert (lz["COUNTER"], lz["RAGE"], lz["BURST"]) == (0.3, 8, 1), "boss rules changed: update scorer.py"
    assert (elite["HURT"]["5"], elite["RESIST"]["5"]) == (60, 0.6), "elite 5 rules changed: update scorer.py"
    export = re.search(r"a\.LegendZones=\{ZONES:([\w$]+),.*?MEGA_ZONES:([\w$]+),.*?ROAM_ZONES:([\w$]+)", src)
    adj_name = re.search(r"ELITE_ADJ:([\w$]+)", src[export.start():]).group(1)
    adj = literal_after(src, f"{adj_name}=", src.rindex(f"{adj_name}={{", 0, export.start()))
    out_bosses = []
    by_dex = {p["dex"]: p for p in out_pokemon}
    for var in export.groups():
        start = src.rindex(f"{var}=[{{", 0, export.start())
        zones = []
        for item in literal_after(src, f"{var}=", start):
            if not isinstance(item, Spread):
                zones.append(item)
            elif item[0][0] == "douse":  # Genesect drive zones: noElite
                continue
            elif isinstance(item[0][0], int):  # Therian forms: [species, name, ...]
                zones += [{"id": t[0] * 100 + 1} for t in item]
            else:  # ponytail: a new region's generated zones are skipped until ported here.
                warn(f"unknown zone generator starting with {item[0]!r}: its bosses are skipped")
        for zone in zones:
            assert not zone.get("elite"), "per-zone elite knobs: port eliteKnobs()"
            if zone.get("noElite"):
                continue
            # A zone with `forms` rotates its boss weekly.
            for form in zone.get("forms", [zone["id"]]):
                if form not in by_dex:
                    warn(f"boss {form} not in roster; skipped")
                    continue
                hp = elite["BASE"]["hp"] * (adj.get(str(form)) or adj.get(str(zone["id"])) or [[1, 1]] * 5)[4][0]
                boss = {"id": by_dex[form]["id"], "hp": round(hp * elite["HP"]["5"], 4)}
                if zone.get("mega"):
                    boss["raid"] = True
                for key in ("counter", "burst"):
                    if zone.get(key):
                        assert battle_power(zone[key]) > 0, f"{zone[key]} is not a damaging move"
                        used.add(zone[key])
                        boss[key] = zone[key]
                out_bosses.append(boss)

    ug = cfg["UNDERGROUND"]
    assert (ug["GUARD_EVERY"], ug["GUARD_MULT"]) == (10, 2), "guard rules changed: update scorer.py"
    assert (ug["CAMP"], ug["FOE_RANKS"], ug["EXTRA_FIGHTS"]) == (
        0.17, {"FROM": 100, "EVERY": 50, "AFTER": 0.01}, {"FROM": 250, "TO": 400, "MAX": 2}) and 150 in ug["START_FLOORS"], \
        "underground rules changed: update teams.py"
    candy = cfg["CANDY_RUN"]
    assert ([candy[k] for k in ("TEAM", "SIZE", "STEP", "CAMP", "CURVE", "RANK_FROM", "RANK_EVERY", "OVER_AFTER")]
            == [6, 6, 5, 5, [[1, 80], [56, 100]], 60, 5, 0.04] and cfg["LEVEL_GAP"] == 1.06), "Candy Factory rules changed: update teams.py"

    def guard_pool(types):  # $e(): top GUARD_POOL matching Sinnoh species by BST (stable sort)
        pool = sorted((p for p in out_pokemon if p["underground"] and sinnoh_lo <= p["dex"] <= sinnoh_hi
                       and set(p["types"]) & set(types)), key=lambda p: p["dex"])
        pool.sort(key=lambda p: -sum(p["base_stats"].values()))
        return [p["id"] for p in pool[:ug["GUARD_POOL"]]]

    out_biomes = []
    for t in ug["THEMES"]:
        types = [x.capitalize() for x in t["types"]]
        out_biomes.append({"id": t["key"], "name": t["name"], "types": types, "guards": guard_pool(types)})
    def move_record(m):
        rec = {"id": m, "name": moves[m]["name"], "type": moves[m]["type"].capitalize(),
               "category": category[moves[m]["cat"]] if battle_power(m) > 0 else "status",
               "power": battle_power(m), "accuracy": round(accuracy(m), 4)}
        if m in status_table:
            status, chance = status_table[m]
            cap = caps["signature" if m in signature else "damaging" if battle_power(m) > 0 else "status"]
            if battle_power(m) <= 0:  # bs(): the move's accuracy replaces the listed chance
                chance, rec["accuracy"] = moves[m].get("acc") or chance, 1.0
            rec["status"], rec["status_chance"] = status, min(chance, cap) / 100
        return rec

    out_moves = [move_record(m) for m in sorted(used)]
    return out_pokemon, out_moves, out_biomes, out_bosses, rules


def build_chapter(src: str, pokemon: list[dict]) -> dict:
    """The last Unova chapter (Route 11 -> Giant Chasm, then its leader): expected opponents per
    run between each two heals, everyone level 100. Ports the game's route nodes (wild and trainer counts), wild pools
    (a.HABITATS, base weights) and stage rolls (Te/Se: STAGE_ODDS; wild Pokémon favour the base
    stage and only evolve by level, trainers favour the last stage and evolve any way)."""
    dex_list = {p["id"]: p for p in literal_after(src, "a.POKEDEX=")}
    evolutions = read_evolutions(src)
    types = {d: p["types"] for d, p in dex_list.items()} | {p["dex"]: [t.lower() for t in p["types"]] for p in pokemon}  # With forms.
    habitats = literal_after(src, "a.HABITATS=")
    # CHAPTERS holds expressions the parser can't read: parse the last Unova chapter alone.
    unova = [m.start() for m in re.finditer(r'\{name:"[^"]*",reg:"unova"', src)]
    chapter = literal_after(src, "", unova[-1])
    class_types = literal_after(src, "CLASS_TYPES:", src.index("a.STORY="))
    cfg_at = src.index("a.CONFIG={")
    odds = literal_after(src, ",STAGE_ODDS:", cfg_at)
    assert literal_after(src, ",TRAINER_ITEM_EVO_LEVEL:", cfg_at) <= 100, "trainer evolution rule changed"
    steps = chapter["steps"]
    max_dex = next(r["dex"][1] for r in regions_of(src) if r["key"] == "unova")
    gym = next(s for s in steps if s["kind"] == "gym")

    def stages(d: int, trainer: bool) -> dict[int, float]:  # Te() then Se(): 3 stages max.
        chain = [d]
        while len(chain) < 3:
            e = next((e for e in evolutions.get(chain[-1], [])
                      if e["to"] <= max_dex and ("level" in e or trainer)), None)
            if not e:
                break
            chain.append(e["to"])
        w = odds[:len(chain)][::-1] if trainer else odds[:len(chain)]
        return {x: p / sum(w) for x, p in zip(chain, w)}

    def evolve(pool: dict[int, float], trainer: bool) -> dict[int, float]:  # Shares, summing to 1.
        out, total = {}, sum(pool.values())
        for d, w in pool.items():
            for x, p in stages(d, trainer).items():
                out[x] = out.get(x, 0) + w / total * p
        return out

    def pool_of(step) -> dict[int, float]:
        if step.get("species"):
            return {d: 1 for d in step["species"]}
        if not step.get("areas"):
            return {}
        return {int(d): w for d, w in habitats[f"{step['name']}|{'+'.join(step['areas'])}"]["base"].items()}

    routes = [s for s in steps if s["kind"] == "route"]
    # ponytail: a route without areas draws from all the chapter's encounters (Ia()); approximated
    # by the mean of its routes' habitat pools.
    chapter_pool: dict[int, float] = {}
    for s in routes:
        pool = pool_of(s)
        for d, w in pool.items():
            chapter_pool[d] = chapter_pool.get(d, 0) + w / sum(pool.values())
    # Trainer size: 1 + Q(0, min(2, floor(chapters into the region / 2) + 1)), or step tsize.
    size = (1 + 1 + min(2, (len(unova) - 1) // 2 + 1)) / 2
    segments: list[dict[int, float]] = []  # Opponents between two heals (HP carries over within one).
    for s in steps:
        if s["kind"] == "heal" or not segments:
            segments.append({})
        if s["kind"] != "route":
            continue
        fights = segments[-1]
        share = 0.5 if s.get("day") or s.get("night") else 1.0  # Day and night count half each.
        pool = pool_of(s) or chapter_pool
        add = lambda shares, n: [fights.__setitem__(d, fights.get(d, 0) + n * share * p) for d, p in shares.items()]
        if s.get("wild"):
            add(evolve(pool, False), s["wild"])
        if s.get("trainers"):  # trainerFor(): a class with matching Pokémon, then its filtered pool.
            picks = [sub for c in s["classes"] if (sub := {d: w for d, w in pool.items() if not class_types.get(c)
                     or set(types[d]) & set(class_types[c])})]
            n = sum(s["tsize"]) / 2 if s.get("tsize") else size
            for sub in picks:
                add(evolve(sub, True), s["trainers"] * n / len(picks))
    by_dex = {}
    for p in pokemon:
        by_dex.setdefault(p["dex"], p["id"])
    extra = [{"id": dex_list[d]["key"], "name": dex_list[d]["name"], "dex": d,
              "types": [t.capitalize() for t in dex_list[d]["types"]],
              "base_stats": {"hp": dex_list[d]["stats"]["hp"], "attack": dex_list[d]["stats"]["atk"],
                             "defense": dex_list[d]["stats"]["def"], "special_attack": dex_list[d]["stats"]["spa"],
                             "special_defense": dex_list[d]["stats"]["spd"], "speed": dex_list[d]["stats"]["spe"]}}
             for d in sorted({d for seg in segments for d in seg}) if d not in by_dex]  # No damaging move (Ditto): not in the roster.
    for e in extra:
        by_dex[e["dex"]] = e["id"]
    return {"name": gym["name"], "leader": gym["leader"], "first": routes[0]["name"], "power": gym.get("power", 1),
            "fights": [[[by_dex[d], round(n, 4)] for d, n in sorted(seg.items(), key=lambda kv: -kv[1])] for seg in segments],
            "team": [[by_dex[d], lv] for d, lv in gym["team"]], "extra": extra}


def build_league(src: str, pokemon: list[dict]) -> list[dict]:
    """The elite league (hs()): every league chapter's gym, in story order, its team at MAX_LEVEL
    and ranked up to the tier; power x ELITE.LEAGUE.POWER[5]. A heal precedes each one."""
    cfg_at = src.index("a.CONFIG={")
    elite = literal_after(src, ",ELITE:", cfg_at)
    assert (literal_after(src, ",GYM_HP_MULT:", cfg_at), literal_after(src, ",GYM_DAMAGE:", cfg_at),
            literal_after(src, ",GYM_TEAM_EXP:", cfg_at)) == (1.3, 1.3, 0.7), "gym rules changed: update scorer.py"
    regions = regions_of(src)
    by_dex = {}
    for p in pokemon:
        by_dex.setdefault(p["dex"], p["id"])
    out = []
    for m in re.finditer(r'\{name:"[^"]*",[^{}]*?league:!0,', src):  # CHAPTERS: parse each league chapter alone.
        try:
            chapter = literal_after(src, "", m.start())
        except ValueError as e:  # A new region's chapter the parser can't read: skip it, don't block the update.
            warn(f"league: skipped an unreadable chapter ({e})")
            continue
        reg = chapter.get("reg", regions[0]["key"])  # Kanto chapters have no reg.
        region = next((r["name"] for r in regions if r["key"] == reg), None)
        for gym in (s for s in chapter["steps"] if s["kind"] == "gym"):
            team = [by_dex.get(d) for d, _ in gym["team"]]
            if region is None or None in team or gym.get("double"):
                warn(f"league: skipped {gym['leader']} ({reg}): unknown region or species, or a double battle")
                continue
            out.append({"region": region, "leader": gym["leader"], "type": gym["type"].capitalize(),
                        "champion": bool(gym.get("champion")), "team": team,
                        "power": gym.get("power", 1) * elite["LEAGUE"]["POWER"]["5"]})
    return out


def english_names(pokemon: list[dict], moves: list[dict], biomes: list[dict], places: list[str]) -> dict[str, str]:
    """French -> English display names from the game's English pack (web page language toggle)."""
    src = fetch(re.search(r'en:\["(https://[^"]+/lang-en\.[0-9a-f]+\.js)"\]', fetch(BOOT_URL)).group(1))
    data = literal_after(src, "(window.I18N_DATA=window.I18N_DATA||{}).en=")
    ui = literal_after(src, "(window.I18N=window.I18N||{}).en=")  # French UI string -> English.
    names = {}
    french = {p["dex"]: p["name"] for p in pokemon}
    for p in pokemon:  # Forms: base name + translated label ("Giratina (Origin Forme)"), or a UI string.
        form = re.fullmatch(r"(.*) \((.*)\)", p["name"])
        mega = re.fullmatch(r"(Méga|Primo)-(.*?)( [XY])?", p["name"]) if p["dex"] != p["species"] else None
        base = data["pokemon"].get(str(p["species"]), [form and form.group(1) or french.get(p["species"], p["name"])])[0]
        label = form and (p["types"][0] if p["id"].startswith("arceus-") else ui.get(form.group(2), form.group(2)))  # Arceus: its type
        names[p["name"]] = (f"{base} ({label})" if form
                            else f"{'Mega' if mega.group(1) == 'Méga' else 'Primal'} {base}{mega.group(3) or ''}" if mega
                            else ui.get(p["name"], p["name"]) if p["dex"] != p["species"] else base)  # ("Roche" ≠ Boulder).
    for m in moves:  # Typed variants (judgment-fire) share the base move's name.
        names[m["name"]] = data["moves"].get(m["id"]) or data["moves"].get(m["id"].rsplit("-", 1)[0], m["name"])
    for b in biomes:
        names[b["name"]] = ui.get(b["name"], b["name"])
    for name in places:  # Chapter tab's route, area and leader names; regions.
        names[name] = ui.get(name, name)
    return {fr: en for fr, en in names.items() if fr != en}


def write(name: str, rows):
    with (OUT / f"{name}.json").open("w", encoding="utf-8") as f:
        json.dump(rows, f, ensure_ascii=False, indent=1)


def main():
    if "--bundle" in sys.argv:
        src = Path(sys.argv[sys.argv.index("--bundle") + 1]).read_text(encoding="utf-8")
    else:
        boot = fetch(BOOT_URL)
        url = re.search(r'js:"(https://[^"]+/bundle/app\.[0-9a-f]+\.js)"', boot).group(1)
        print(f"bundle: {url}")
        src = fetch(url)
    pokemon, moves, biomes, bosses, rules = build(src)
    ids = [p["id"] for p in pokemon]
    assert len(ids) == len(set(ids)), "duplicate pokemon ids"
    OUT.mkdir(exist_ok=True)
    for name, rows in (("pokemon", pokemon), ("moves", moves), ("biomes", biomes), ("bosses", bosses), ("rules", rules)):
        write(name, rows)
    chasm = build_chapter(src, pokemon)
    write("chasm", chasm)
    league = build_league(src, pokemon)
    write("league", league)
    write("names-en", english_names(pokemon, moves, biomes, [chasm["name"], chasm["leader"], chasm["first"],
                                                             *(g["leader"] for g in league),
                                                             *(name for name, _ in rules["regions"])]))
    counts = {r: sum(p["rarity"] == r for p in pokemon) for r in ("common", "uncommon", "rare", "legendary", "mega")}
    print(f"{len(pokemon)} pokemon {counts}, {len(moves)} moves, {len(biomes)} biomes, {len(bosses)} bosses ({sum(b.get("raid", False) for b in bosses)} mega raids) -> {OUT}")


if __name__ == "__main__":
    main()
