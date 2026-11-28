"""Fields verified against the Steam Warsim 1.3.5 kingdom and court screens."""


IDENTITY = {"kingdom": 0xFFBB60, "ruler": 0xFFAE20, "title": 0xFFBA80}
METRICS = {
    "Treasury": 0xCD50E0,        # YourGold
    "Royal bank": 0xFF60E4,      # BankGold
    "Lands": 0xCD504C,           # YourLand
    "Troops": 0xFF6124,          # YourMen, the kingdom status bar total
    "Public opinion": 0xCD5014,  # PublicOpinion
    "Visitors waiting": 0xCD5190,  # ThroneVisitors
}
WORLD_PEOPLES = (0xFF8B80, 0xFF8BA0, 0xFF8BC0, 0xFF8BE0, 0xFF8C00)  # IRACE1–IRACE5


def read_overview(read_int, read_string, year, exploration):
    start_year = read_int(0xFFB614)  # GameStartYear
    if start_year is None or start_year <= 0:
        return None
    identity = {key: read_string(offset) for key, offset in IDENTITY.items()}
    if not identity["kingdom"] or not identity["ruler"]:
        return None
    metrics = {label: value for label, offset in METRICS.items() if (value := read_int(offset)) is not None}
    end_year = read_int(0xFFAD4C)  # GameTime
    if year is not None and end_year is not None and end_year > 0:
        metrics["Years remaining"] = max(0, end_year - year)
    if "realm" in exploration:
        metrics["Exploration"] = exploration["realm"]
    if (beyond := exploration.get("beyond_bonus")):
        metrics["Beyond bonus"] = beyond
    peoples = [name for offset in WORLD_PEOPLES if (name := read_string(offset))]

    relations = {}
    if (bandit_land := read_int(0xCD5054)) is not None and bandit_land > 0:
        if (truce := read_int(0xFF610C)) is not None:
            relations["Bandit Horde"] = "Truce" if truce else "No truce"
    if read_int(0xFFB3A0) == 0 and (rebel_land := read_int(0xCD5050)) is not None and rebel_land > 0:
        if (truce := read_int(0xFF7984)) is not None:
            relations["Rebels"] = "Truce" if truce else "At war"
    return {**identity, "year": year, "metrics": metrics,
            "relations": relations, "peoples": peoples}


def overview_rows(state, height):
    """Compose a dashboard with at most the number of console lines available."""
    metrics = state["metrics"]

    def figures(labels):
        return [(label, f"{metrics[key]:,}", False) for label, key in labels if key in metrics]

    def section(label, rows):
        return [(label, "", True), *rows] if rows else []

    ruler = " ".join(part for part in (state["title"], state["ruler"]) if part)
    remaining = metrics.get("Years remaining")
    rows = [(state["kingdom"], "", True), (ruler, "", False),
            (f"Year {state['year']}" if state["year"] is not None else "",
             f"{remaining:,} years left" if remaining is not None else "", False)]
    rows.extend(section("Coffers", figures((("Treasury", "Treasury"), ("Royal bank", "Royal bank")))))
    rows.extend(section("Realm", figures((("Lands", "Lands"), ("Troops", "Troops"),
                ("Public opinion", "Public opinion"), ("Visitors", "Visitors waiting"),
                ("Explore chances", "Exploration"), ("Beyond bonus", "Beyond bonus")))))
    borders = section("Borders", [(name, status, False) for name, status in state["relations"].items()])
    peoples = state["peoples"]
    available = height - len(rows) - len(borders)
    world = []
    if peoples and available > 0:
        world = section(f"World peoples ({len(peoples)})", [(name, "", False) for name in peoples[:available - 1]])
        if not world:
            world = [(f"World peoples ({len(peoples)})", "", True)]
    return (rows + borders + world)[:height]
