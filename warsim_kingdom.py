"""Kingdom menu reference and read-only snapshots for Steam Warsim 1.3.5."""

from functools import cache
import json
from pathlib import Path
import re

from warsim import GAME_BUILD_SHA256, GameMemory, close_handle, game_pid, open_game_memory

ROOT = Path(__file__).resolve().parent


@cache
def catalog():
    data = json.loads((ROOT / "kingdom_catalog.json").read_text(encoding="utf-8"))
    if data["sha256"] != GAME_BUILD_SHA256:
        raise ValueError("The kingdom catalog and the memory reader target different builds.")
    return data


@cache
def field_groups():
    return json.loads((ROOT / "kingdom_fields.json").read_text(encoding="utf-8"))


# These rows use a generated faction or officer name instead of a numbered literal.
SLOTS = {
    "2": (range(1, 6), "Mercenary company", "2/company"),
    "3": (range(6, 11), "Champion", "3/champion"),
    "4/5": (range(1, 6), "Independent kingdom", "4/5/kingdom"),
    "4/7": (range(2, 7), "Local bandit gang", "4/7/gang"),
}
# The number changes with room, arena or campaign state. Keep the named menu
# alongside the numeric route so a player can distinguish the alternatives.
CONDITIONAL = {
    "2/company": {"targets":"attack a faction"},
    "4/2": {"peace":"Offer Peace"},
    "4/5/kingdom": {"trade":"Trade and Diplomacy"},
    "7": {"council":"meeting of the Council", "visitor-rules":"rules for who", "mirror":"Demon Overlord",
          "demonic-advisor":"demonic advisor", "tutorial":"learn about managing"},
    "8": {"rules":"Set Arena Rules", "champion":"Grand Champion", "tournaments":"Tournaments",
          "upgrades":"Arena Upgrades", "hall-of-fame":"Hall of Fame"},
    "5": {"demonic":"Demonic Laws", "evil":"Evil Policies"},
}


def read_menu(path=""):
    if not isinstance(path, str):
        raise ValueError("Use a kingdom path such as 6/3.")
    path = path.strip().strip("/")
    menus = catalog()["menus"]
    if len(path) > 128:
        raise ValueError("Use a returned submenu path.")
    if path not in menus:
        parent, _, key = path.rpartition("/")
        if parent not in menus:
            alias = resolve_slot(parent)
            if alias:
                return read_menu(alias + "/" + key)
            raise ValueError("Unknown menu path. Read the parent menu for its options.")
        entry = next((row for row in read_menu(parent)["options"] if row["key"] == key), None)
        if not entry:
            raise ValueError("Unknown option for this menu.")
        targets = entry["submenus"]
        if len(targets) == 1 and len(entry["labels"]) == 1:
            return read_menu(targets[0])
        return {"path":path, **entry, "detail":"Possible destinations for this selection."}

    labels = dict(menus[path])
    slots, title, target = SLOTS.get(path, ((), "", ""))
    for key in slots:
        labels[str(key)] = [f"{title} slot {key - slots.start + 1}"]
    if path == "4/8":
        return {"path":path, "scope":"The game builds this list from adventurer records.",
                "options":[{"key":"<group number>", "labels":["Adventurer group"], "submenus":["4/8/group"]}]}
    if path == "4":
        labels.update({"6":["Kingdom militia"], "9":["Goblin slaver"]})
    options = []
    for key, variants in sorted(labels.items(), key=lambda item:int(item[0])):
        child = f"{path}/{key}" if path else key
        targets = [child] if child in menus else []
        if int(key) in slots:
            targets.append(target)
        for name, fragment in CONDITIONAL.get(path, {}).items():
            if any(fragment.lower() in label.lower() for label in variants):
                targets.append(f"{path}/{name}")
        options.append({"key":key, "labels":variants, "submenus":targets})
    result = {"path":path or "/", "scope":"Possible choices in 1.3.5. Labels sharing a key depend on game state. "
            "Text fragments omit values inserted by the game. An empty submenu list means no deeper menu is cataloged.", "options":options}
    variants = {"1/7":("new","active","paused"), "2/company":("available","hired")}
    if path in variants:
        result["state_variants"] = [f"{path}/{state}" for state in variants[path]]
    return result


def resolve_slot(path):
    parent, _, key = path.rpartition("/")
    slots = SLOTS.get(parent)
    if slots and key.isdigit() and int(key) in slots[0]:
        return slots[2]
    return None


SLOT_FIELDS = {
    "MN":"name", "MLEN":"leader", "MM":"troops", "ML":"lands", "MH":"hired",
    "MT":"type_code", "HCOST":"base_hire_gold", "MercAssim":"assimilated", "MMN":"unit",
    "MMS":"unit_strength", "MLES":"leader_strength", "MIC":"invasion_fee_code",
    "MA":"attacks_remaining", "MMA":"attacks_per_year", "IW":"war_code", "IV":"vassal_code", "IA":"alliance_code",
    "ACN":"name", "ACS":"strength", "INA":"kingdom", "IRACE":"people",
    "IL":"lands", "IG":"gold", "IP":"peasants", "IS":"soldiers", "IK":"knights",
}
LABELS = {"ADemon":"Demons", "Aslave":"Slaves", "ASsoldier":"SlaveSoldiers",
          "TotalArenaFights":"FightsRemaining", "EXG":"ExplorersGuild", "OOK":"HallOfOrder",
          "GAH":"ArtifactHall", "PAL":"DefencePalisades", "RebTruce":"RebelTruce"}


def read_state(menu=None, pid=None):
    if menu is not None and (type(menu) is not int or not 1 <= menu <= 11):
        raise ValueError("Choose a kingdom menu from 1 through 11.")
    if pid is not None and (type(pid) is not int or not 1 <= pid <= 0xffffffff):
        raise ValueError("PID must be a positive Windows process ID.")
    fields = catalog()["fields"]
    groups = field_groups()
    pid = game_pid(pid)
    process, base = open_game_memory(pid)
    if not process:
        raise OSError("Reading kingdom memory requires access to the supported Steam Warsim 1.3.5 executable.")
    try:
        memory = GameMemory(process, base)
        def identity():
            return (memory.game_integer(fields["Year"][0]), memory.game_integer(fields["GameStartYear"][0]),
                    memory.game_string(fields["YourKingdomName"][0]), memory.game_string(fields["YourName"][0]))

        before = identity()
        if not all(before) or before[0] <= 0 or before[1] <= 0:
            return {"status":"waiting", "pid":pid, "message":"Start or load a kingdom first."}
        result, values, unreadable = {}, {}, []
        for group, names in groups.items():
            section = group.partition("/")[0]
            if section != "realm" and menu is not None and section != str(menu):
                continue
            if group == "11/annual_text" and menu is None:
                continue
            row = {}
            for name in names.split():
                if name not in values:
                    offset, kind = fields[name]
                    if kind == "int":
                        value = memory.game_integer(offset)
                    else:
                        report = group == "11/annual_text"
                        value = memory.game_string(offset, limit=131072 if report else 512, multiline=report)
                    values[name] = value
                    if value is None:
                        unreadable.append(name)
                label = SLOT_FIELDS.get(re.sub(r"\d+$","",name), LABELS.get(name,name))
                row[label] = values[name]
            if "base_hire_gold" in row and row["base_hire_gold"] is not None:
                row["base_annual_gold"] = row["base_hire_gold"] // 2
            result[group] = row
        if before != identity():
            return {"status":"changed", "pid":pid, "message":"The active realm or year changed. Read again."}
        return {"status":"current", "pid":pid, "year":before[0], "groups":result, "unreadable":unreadable}
    finally:
        close_handle(process)
