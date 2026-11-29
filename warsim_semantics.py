"""Identify visible console prompts and game confirmed outcomes."""

import re


KINGDOM_YEAR = re.compile(r"^\s*Year\s+(\d+)\s*(?:\n\s*)?KINGDOM MENU\s*$", re.I | re.M)
NEW_YEAR_HEADING = "A NEW YEAR IS DAWNING"
ANNOUNCED_YEAR = re.compile(r"\byear\s+(\d+)\b", re.I)
STATUS = re.compile(r"^\s*Gold (-?[\d,]+) - Men ([\d,]+) - Lands ([\d,]+) - Public Opinion (-?[\d,]+)", re.M)
EXPLORATION_EXIT = re.compile(r"^0\s+to\s+exit(?=\s|enter\b|cannot\b|$)", re.I)
EXPLORE_HERE = re.compile(r"enter\s+1\s+to\s+explore,\s*(\d+)\s+chances to explore remaining", re.I)
TRAVEL = re.compile(r"\bor\s+(\d+)\s+to\s+((?:head|return)\s+.+?)(?=\s+or\s+\d+\s+to\s+|$)", re.I)
NO_EXPLORATION = "cannot explore anymore"
ANNUAL_HEADINGS = frozenset((
    "INCOME", "EXPENSES", "TROOP CHANGES", "STAFF TRAINING", "NOTABLE EVENTS", "SPY REPORTS",
    "BATTLE REPORTS", "PLAGUE REPORT", "TOTAL FINANCE", "TRIBUTES AND TAXES", "HARVEST", "CARAVANS",
    "INTEREST", "PILLAGING", "MINES", "PUBLIC OPINION", "WAGES", "ROBBED", "OTHER EXPENSES", "PRISON INCOME",
))
NAVIGATION = ("about ", "view ", "read ", "look ", "show ", "review ", "help ", "back", "return", "exit",
              "move ", "continue", "skip", "i'd like to know", "stop viewing", "no, i don't want to watch", "visit ",
              "interesting", "i still wish to move on", "launch no attacks", "explore here", "tell me about ",
              "who are you", "what do you", "where are you from", "how much money is trade with you worth")
SIGNED_RESOURCE = re.compile(r"[+-][\d,]+\s+(?:gold(?: coins)?|public opinion|troops?|lands?)\b", re.I)
ACTION_MESSAGES = tuple((re.compile(pattern, re.I | re.M), label) for pattern, label in (
    (r"^You deposited ([\d,]+) gold into the Royal Bank\.", r"Banked \1 gold"),
    (r"^You've bet ([\d,]+) gold!", r"Wagered \1 gold"),
    (r"^\[You win ([\d,]+) gold from your bet\]", r"Won \1 gold at the arena"),
    (r"^\[Peace request rejected\]", "Peace request rejected"),
    (r"^\[Your heavy defence palisades have been downgraded to defence palisades\]", "Heavy palisades damaged"),
    (r"^\[\+1 Soldier\]", "Enlisted a soldier"),
    (r"^You order one of your knights to join the foreign king\.[\s\S]+?^\[\+([\d,]+) gold coins\]", r"Sold a knight for \1 gold"),
    (r"^RECRUITMENT MENU[^\n]*\n[\s\S]+?^\[-([\d,]+) gold coins\]\s*\n\s*\[\+([\d,]+) (soldiers|peasants|knights|bandits|goblins)\]",
     r"Hired \2 \3 for \1 gold"),
    (r"^The invading force of ([^\n]+) has conquered\s+one of your lands", r"Lost land to \1"),
    (r"^The raiding force of [^\n]+ has broken\s+into your lands and raided some gold!\s+\[-([\d,]+) gold\]",
     r"Raid cost \1 gold"),
))


def annual_report_visible(text):
    return any(line.startswith("----") and line.endswith("----") and line.strip("- ") in ANNUAL_HEADINGS
               for line in (row.strip().upper() for row in text.splitlines()))


def screen_context(screen, prompt):
    if "context" in screen:
        return screen["context"]
    if "report" in screen or annual_report_visible(screen["text"]):
        family, stage = "report", "annual"
    elif "exploration" in prompt:
        family, stage = "exploration", prompt["exploration"]["area"]
    elif KINGDOM_YEAR.search(screen["text"]):
        family, stage = "kingdom", "menu"
    else:
        return {"family": "unknown"}
    return {"family": family, "stage": stage, "source": "screen"}


def menu_entry(line):
    key, sep, label = line.strip().partition(")")
    key = key.strip().casefold()
    label = label.strip()
    if not sep or not label or not (key == "x" or key.isascii() and key.isdecimal()):
        return None
    return {"key": key if key != "x" else None, "label": label, "available": key != "x"}


def exploration_footer(lines, width):
    """Read the shared exploration footer, including controls joined by the game's renderer."""
    for index, line in enumerate(lines):
        if not EXPLORATION_EXIT.match(line.strip()):
            continue
        footer = line
        for next_line in lines[index + 1:]:
            if width and len(line) == width:
                footer += next_line
            elif next_line.strip().casefold().startswith(("or ", "enter 1 to explore", NO_EXPLORATION)):
                footer += " " + next_line.strip()
            else:
                break
            line = next_line
        return " ".join(footer.split())
    return None


def exploration_prompt(screen, lines, options):
    counters = screen.get("exploration_counters", {})
    # The Lands Beyond uses its bonus pool first, then tries the ordinary realm pool.
    beyond = counters.get("beyond_bonus") or counters.get("realm")
    footer = exploration_footer(lines, screen.get("width"))
    if footer:
        offer = EXPLORE_HERE.search(footer)
        exhausted = NO_EXPLORATION in footer.casefold()
        shown = int(offer[1]) if offer else 0 if exhausted else None
        remaining = counters.get("realm", shown)
        route_line = re.split(r"enter\s+1\s+to\s+explore|cannot explore anymore", footer, maxsplit=1, flags=re.I)[0]
        routes = [(match[1], match[2].strip()) for match in TRAVEL.finditer(route_line.strip())]
        # Exit and exploration are cases 0 and 1 in the regional input handler.
        inline = [{"key": "0", "label": "Exit", "available": True}]
        if offer or exhausted:
            inline.append({"key": "1", "label": "Explore here", "available": bool(offer) and remaining > 0})
        inline.extend({"key": key, "label": label, "available": True} for key, label in routes)
        displayed = {option["key"] for option in options}
        result = {"kind": "choice", "source": "screen",
                  "options": options + [option for option in inline if option["key"] not in displayed]}
        if offer or exhausted or routes:
            result["exploration"] = {"area": "realm"}
            if remaining is not None:
                result["exploration"].update(remaining=remaining,
                                             source="memory" if "realm" in counters else "screen")
        return result

    first_line = next(line.strip() for line in lines if line.strip())
    if first_line == "The Lands Beyond" and any(
        option["label"].startswith(("Explore the Lands Beyond", "Pre-Scout the Lands Beyond")) for option in options
    ):
        meta = {"area": "lands_beyond"}
        if beyond is not None:
            meta.update(remaining=beyond, source="memory")
        return {"kind": "choice", "source": "screen", "options": options, "exploration": meta}

    labels = {option["label"].split(" (")[0] for option in options}
    if {"The Northern Lands", "The Eastern Grasslands", "The Southern Lands", "The Western Lands"} <= labels:
        meta = {"area": "region_select"}
        if "realm" in counters:
            meta.update(realm=counters["realm"], source="memory")
        if beyond is not None:
            meta.update(lands_beyond=beyond, source="memory")
        return {"kind": "choice", "source": "screen", "options": options, "exploration": meta}
    return None


def visible_prompt(screen):
    native = screen.get("context", {})
    if native.get("source") == "game_stack" and native["stage"] == "annual":
        # The three report renderers are blocked in system("pause") at these sites.
        return {"kind": "key", "source": "game_stack"}
    lines = screen["text"].splitlines()
    cursor = screen.get("cursor")
    if cursor and 0 <= cursor[1] < len(lines):
        lines = lines[:cursor[1] + 1]
    tail = [line.strip().casefold() for line in lines if line.strip()]
    if not tail:
        return {"kind": "unknown"}
    mode = screen.get("input_mode")
    if mode is not None and not mode & 2:  # ENABLE_LINE_INPUT
        if tail[-1].startswith("press any key"):
            return {"kind": "key", "source": "console_mode"}
        return {"kind": "unknown"}
    if tail[-1].startswith("press any key"):
        return {"kind": "key", "source": "screen"}

    options = [option for line in lines if (option := menu_entry(line))]
    if native.get("family") in (None, "exploration"):
        if exploration := exploration_prompt(screen, lines, options):
            return exploration
    if any(option["available"] for option in options):
        return {"kind": "choice", "source": "screen", "options": options}

    instruction = next((line for line in reversed(tail) if line not in ("-", ">", ":")
                        and not (line.startswith("[") and line.endswith("]"))), "")
    if (instruction.startswith(("how many", "how much", "enter an amount", "enter a number", "enter the number of"))
            or "enter 0 to buy none" in instruction):
        return {"kind": "number", "source": "screen"}
    if instruction.startswith(("enter ", "type ", "what is ", "what will ", "choose the name of your savefile")) and any(
        token in instruction.split() for token in ("name", "title", "text")
    ):
        return {"kind": "text", "source": "screen"}
    return {"kind": "unknown"}


def is_navigation(label):
    label = label.casefold().removeprefix("chose: ")
    return label.startswith(NAVIGATION) or label.startswith("ask ") and label.endswith(" to tell a joke")


def confirmed_choice(before, after, typed):
    """Retain decisions acknowledged by a result page or a changed menu option."""
    option = next((entry for entry in visible_prompt(before).get("options", ())
                   if entry["key"] == typed.strip()), None)
    if not option:
        return None
    label = option["label"]
    next_prompt = visible_prompt(after)
    if label.startswith("Bribe them to stop raiding you") and any(
        entry["label"] == "End the Truce" and entry["available"] for entry in next_prompt.get("options", ())
    ):
        cost = re.search(r"\(([\d,]+) gold\)", label, re.I)
        return f"Secured rebel truce · {int(cost[1].replace(',', '')):,} gold" if cost else "Secured rebel truce"
    if next_prompt["kind"] != "key" or is_navigation(label):
        return None
    return f"Chose: {label}"[:400]


def dated_screen(screen):
    """Assign observations when the game opens a year, after the previous year's report."""
    text = screen["text"]
    live = screen.get("game_year")
    if any(line.strip() == NEW_YEAR_HEADING for line in text.splitlines()[:4]):
        if live is not None:
            return live
        match = ANNOUNCED_YEAR.search(text)
        return int(match[1]) if match else None
    boundary = KINGDOM_YEAR.search(text)
    if boundary:
        shown = int(boundary[1])
        # A frame from the previous year can persist while the game advances its counter.
        return shown if live is None else live if live == shown else None
    return None


def resource_values(text):
    match = STATUS.search(text)
    return tuple(int(field.replace(",", "")) for field in match.groups()) if match else None


def outcome_receipt(text):
    """Capture the same signed outcome messages across menus and encounters."""
    for pattern, label in ACTION_MESSAGES:
        if match := pattern.search(text):
            return re.sub(r"\b\d{4,}\b", lambda amount: f"{int(amount[0]):,}", match.expand(label))
    receipts = []
    for line in text.splitlines():
        line = line.strip()
        if not (line.startswith("[") and line.endswith("]")):
            continue
        for match in SIGNED_RESOURCE.finditer(line):
            if line[match.end():].casefold().startswith(" for "):
                continue
            result = match[0].casefold().replace("gold coins", "gold").replace("public opinion", "opinion")
            if result not in receipts:
                receipts.append(result)
    return " · ".join(receipts)[:400]


def resource_changes(before, after):
    names = ("gold", "troops", "lands", "opinion")
    return " · ".join(f"{new - old:+,} {name}" for name, old, new in zip(names, before, after) if old != new)
