"""Keep the companion and the MCP server on the same campaign timeline."""

from contextlib import contextmanager, closing
from pathlib import Path
import re
import sqlite3
import sys
import time

from warsim_semantics import NEW_YEAR_HEADING, REPORT_SECTIONS, dated_screen, is_navigation, outcome_receipt, resource_changes, resource_values


ROOT = Path(__file__).resolve().parent
DEFAULT_DATA = ROOT / ".warsim-chronicle.sqlite3"
OPTION = re.compile(r"^(?:\d+|x)\)\s", re.I)


def console_command(operation, *args, pid=None):
    target = ["--pid", str(pid)] if pid is not None else []
    return [sys.executable, "-B", str(ROOT / "warsim.py"), "--worker", "--json",
            *target, operation, *args]


def screen_excerpt(text):
    """Keep dialogue and outcomes, dropping menu options and console prompts."""
    lines = [line.strip() for line in text.splitlines()]
    useful = [line for line in lines if line and not OPTION.match(line)
              and not line.startswith(("Year ", "Gold ", "Press any key", "LOADTIP:"))
              and not line.isupper() and any(char.isalpha() for char in line)]
    return "\n".join(useful[:8])[:680]


def opening_stage(text):
    """Recognize the story and starting conditions shown before the first kingdom menu."""
    text = text.casefold()
    cues = (("realm", "you are ruler of the kingdom of"), ("peoples", "there are many peoples in this world"),
            ("origin", "due to your origin"), ("coronation", "long may you reign!"),
            ("army", "wish to know the state of the realm"), ("finances", "for the realm's finances"))
    return next((stage for stage, cue in cues if cue in text), None)


class Chronicle:
    def __init__(self, path=DEFAULT_DATA):
        self.path = path
        with self.connection() as db:
            db.execute("PRAGMA journal_mode = WAL")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS campaigns (
                    id INTEGER PRIMARY KEY, pid INTEGER NOT NULL, process_started INTEGER NOT NULL,
                    year INTEGER NOT NULL, turns INTEGER NOT NULL DEFAULT 0,
                    started REAL NOT NULL, observed INTEGER NOT NULL, ended REAL,
                    ruler_intro TEXT NOT NULL DEFAULT ''
                );
                CREATE TABLE IF NOT EXISTS observations (
                    id INTEGER PRIMARY KEY, campaign INTEGER NOT NULL, year INTEGER NOT NULL,
                    text TEXT NOT NULL, excerpt TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS observations_by_campaign
                    ON observations(campaign, year, id);
                CREATE TABLE IF NOT EXISTS action_outcomes (
                    observation INTEGER PRIMARY KEY, campaign INTEGER NOT NULL, year INTEGER NOT NULL,
                    text TEXT NOT NULL, source TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS actions_by_campaign ON action_outcomes(campaign, observation);
                CREATE TABLE IF NOT EXISTS dispatches (
                    campaign INTEGER NOT NULL, year INTEGER NOT NULL, through INTEGER NOT NULL,
                    recent TEXT NOT NULL, year_summary TEXT NOT NULL, commentary TEXT NOT NULL,
                    commentary_at INTEGER,
                    PRIMARY KEY (campaign, year)
                );
                CREATE TABLE IF NOT EXISTS commentary_history (
                    observation INTEGER PRIMARY KEY, campaign INTEGER NOT NULL,
                    year INTEGER NOT NULL, text TEXT NOT NULL, decision INTEGER NOT NULL DEFAULT 0
                );
                CREATE INDEX IF NOT EXISTS commentary_by_campaign ON commentary_history(campaign, year, observation);
                CREATE TABLE IF NOT EXISTS opening_frames (
                    pid INTEGER NOT NULL, process_started INTEGER NOT NULL, campaign INTEGER NOT NULL,
                    stage TEXT NOT NULL, captured INTEGER NOT NULL, text TEXT NOT NULL,
                    PRIMARY KEY (pid, process_started, campaign, stage)
                );
            """)
            db.execute("BEGIN IMMEDIATE")
            if "commentary_at" not in {column["name"] for column in db.execute("PRAGMA table_info(dispatches)")}:
                db.execute("ALTER TABLE dispatches ADD COLUMN commentary_at INTEGER")
            if "decision" not in {column["name"] for column in db.execute("PRAGMA table_info(commentary_history)")}:
                db.execute("ALTER TABLE commentary_history ADD COLUMN decision INTEGER NOT NULL DEFAULT 0")
            if "ruler_intro" not in {column["name"] for column in db.execute("PRAGMA table_info(campaigns)")}:
                db.execute("ALTER TABLE campaigns ADD COLUMN ruler_intro TEXT NOT NULL DEFAULT ''")
            if db.execute("PRAGMA user_version").fetchone()[0] < 5:
                for row in db.execute("SELECT id, campaign, year, text FROM observations"):
                    receipt = self.action_receipt(row["text"])
                    if receipt:
                        db.execute("""
                            INSERT INTO action_outcomes VALUES (?, ?, ?, ?, 'receipt')
                            ON CONFLICT(observation) DO UPDATE SET text = excluded.text, source = excluded.source
                        """, (row["id"], row["campaign"], row["year"], receipt))
                db.execute("""
                    INSERT OR IGNORE INTO commentary_history (observation, campaign, year, text)
                    SELECT commentary_at, campaign, year, commentary FROM dispatches
                    WHERE commentary_at IS NOT NULL AND commentary <> ''
                """)
                db.execute("PRAGMA user_version = 5")

    @contextmanager
    def connection(self):
        with closing(sqlite3.connect(self.path, timeout=4)) as db, db:
            db.row_factory = sqlite3.Row
            yield db

    @staticmethod
    def active(db, pid, process_started):
        return db.execute("""
            SELECT * FROM campaigns WHERE pid = ? AND process_started = ? AND ended IS NULL
            ORDER BY id DESC LIMIT 1
        """, (pid, process_started)).fetchone()

    @staticmethod
    def action_receipt(text):
        if NEW_YEAR_HEADING in text or any(section in text.upper() for section in REPORT_SECTIONS):
            return ""
        return outcome_receipt(text)

    def record_action(self, db, observation, campaign, year, text, choice=None):
        result = self.action_receipt(text)
        source = "receipt"
        if not result and choice and screen_excerpt(text) and NEW_YEAR_HEADING not in text:
            result, source = choice, "decision"
        if not result and (now := resource_values(text)) is not None:
            previous = db.execute("""
                SELECT id, text FROM observations WHERE campaign = ? AND year = ? AND id < ?
                AND instr(text, ' - Public Opinion ') ORDER BY id DESC LIMIT 1
            """, (campaign, year, observation)).fetchone()
            if previous and (before := resource_values(previous["text"])) is not None and before != now:
                action_since = db.execute("""
                    SELECT 1 FROM action_outcomes WHERE campaign = ? AND observation > ?
                    AND source IN ('receipt', 'decision')
                    LIMIT 1
                """, (campaign, previous["id"])).fetchone()
                if not action_since:
                    result, source = resource_changes(before, now), "status"
        if result:
            db.execute("""
                INSERT INTO action_outcomes VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(observation) DO UPDATE SET text = excluded.text, source = excluded.source
                WHERE action_outcomes.source = 'status' AND excluded.source <> 'status'
            """, (observation, campaign, year, result, source))

    def observe(self, screen):
        text = screen.get("report", {}).get("text", screen["text"])[:12000]
        if not text.strip():
            return None
        pid, process_started = screen["pid"], screen["process_started"]
        captured = screen["captured_at"]
        stamp = captured / 1_000_000_000
        choice = screen.get("confirmed_choice")
        title_menu = "Start a New Game" in text and "Load a Savegame" in text
        shown_year = dated_screen(screen)

        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            campaign = self.active(db, pid, process_started)
            if campaign and captured <= campaign["observed"]:
                if choice:
                    self.add_choice_to_latest(db, campaign["id"], text, choice)
                return campaign["id"]
            if campaign and (title_menu or shown_year is not None and shown_year < campaign["year"]):
                db.execute("UPDATE campaigns SET ended = ? WHERE id = ?", (stamp, campaign["id"]))
                campaign = None
            if title_menu:
                db.execute("DELETE FROM opening_frames WHERE pid = ? AND process_started = ? AND campaign = 0",
                           (pid, process_started))
                return None
            if campaign is None and shown_year is None:
                origin = screen.get("opening_origin")
                stage = "origin" if origin else opening_stage(text)
                if stage:
                    story = f"{origin}\n\n{text}" if origin else text
                    db.execute("""
                        INSERT INTO opening_frames VALUES (?, ?, 0, ?, ?, ?)
                        ON CONFLICT(pid, process_started, campaign, stage) DO UPDATE
                            SET text = excluded.text, captured = excluded.captured
                        WHERE excluded.captured >= opening_frames.captured
                    """, (pid, process_started, stage, captured, story))
                return None
            if campaign is None:
                campaign_id = db.execute("""
                    INSERT INTO campaigns (pid, process_started, year, started, observed) VALUES (?, ?, ?, ?, ?)
                """, (pid, process_started, shown_year, stamp, captured)).lastrowid
                db.execute("UPDATE opening_frames SET campaign = ? WHERE pid = ? AND process_started = ? AND campaign = 0",
                           (campaign_id, pid, process_started))
                year = shown_year
            else:
                campaign_id = campaign["id"]
                year = campaign["year"]
                db.execute("UPDATE campaigns SET observed = ? WHERE id = ?", (captured, campaign_id))
                if shown_year is not None and shown_year > year:
                    db.execute("UPDATE campaigns SET year = ?, turns = turns + ? WHERE id = ?",
                               (shown_year, shown_year - year, campaign_id))
                    year = shown_year
            previous = db.execute("""
                SELECT id, year, text FROM observations WHERE campaign = ? ORDER BY id DESC LIMIT 1
            """, (campaign_id,)).fetchone()
            if previous is None or previous["text"] != text:
                observation = db.execute("""
                    INSERT INTO observations (campaign, year, text, excerpt) VALUES (?, ?, ?, ?)
                """, (campaign_id, year, text, screen_excerpt(text))).lastrowid
                self.record_action(db, observation, campaign_id, year, text, choice)
            elif previous["year"] != year and shown_year == year:
                db.execute("UPDATE observations SET year = ? WHERE id = ?", (year, previous["id"]))
                db.execute("UPDATE action_outcomes SET year = ? WHERE observation = ?", (year, previous["id"]))
            elif choice:
                self.record_action(db, previous["id"], campaign_id, year, text, choice)
            return campaign_id

    def add_choice_to_latest(self, db, campaign, text, choice):
        latest = db.execute("SELECT id, year, text FROM observations WHERE campaign = ? ORDER BY id DESC LIMIT 1",
                            (campaign,)).fetchone()
        if latest and latest["text"] == text:
            self.record_action(db, latest["id"], campaign, latest["year"], latest["text"], choice)

    @staticmethod
    def opening_frames(db, pid, process_started, campaign):
        return [dict(frame) for frame in db.execute("""
            SELECT stage, text FROM opening_frames WHERE pid = ? AND process_started = ? AND campaign = ?
            ORDER BY captured
        """, (pid, process_started, campaign))]

    def opening(self, pid, process_started):
        with self.connection() as db:
            return self.opening_frames(db, pid, process_started, 0)

    def view(self, pid, process_started, limit=6, year=None, *, panels=False):
        with self.connection() as db:
            campaign = self.active(db, pid, process_started)
            if campaign is None:
                return None
            campaign = dict(campaign)
            year = campaign["year"] if year is None else year
            identity = (campaign["id"], year)
            frames = db.execute("""
                SELECT id, text, excerpt FROM observations WHERE campaign = ? AND year = ?
                ORDER BY id DESC LIMIT ?
            """, (*identity, limit)).fetchall()
            note = db.execute("SELECT * FROM dispatches WHERE campaign = ? AND year = ?", identity).fetchone()
            prior_note = db.execute("""
                SELECT year, year_summary FROM dispatches
                WHERE campaign = ? AND year = ? - 1 AND year_summary <> ''
            """, identity).fetchone()
            latest_summary = db.execute("""
                SELECT year, year_summary FROM dispatches
                WHERE campaign = ? AND year <= ? AND year_summary <> ''
                ORDER BY year DESC LIMIT 1
            """, identity).fetchone()
            comments = db.execute("""
                SELECT year, text, observation, decision FROM commentary_history
                WHERE campaign = ? AND year BETWEEN ? AND ? ORDER BY observation DESC LIMIT 3
            """, (campaign["id"], year - 1, year)).fetchall()
            actions = []
            for action in db.execute("""
                SELECT a.observation, a.year, a.text, a.source, o.excerpt AS context
                FROM action_outcomes a JOIN observations o ON o.id = a.observation
                WHERE a.campaign = ? AND a.year <= ? ORDER BY a.observation DESC
            """, identity):
                if is_navigation(action["text"]):
                    continue
                actions.append(dict(action))
                if len(actions) == 3:
                    break
            campaign.update(looking_at_year=year, elapsed_seconds=max(0, int(time.time() - campaign["started"])),
                            observations=[dict(frame) for frame in reversed(frames)],
                            recent_actions=actions,
                            dispatch=dict(note) if note else None,
                            previous_summary=dict(prior_note) if prior_note else None,
                            latest_summary=dict(latest_summary) if latest_summary else None,
                            summary_schedule={
                                "last_summary_year": latest_summary["year"] if latest_summary else None,
                                "turns_since_summary": max(0, year - latest_summary["year"]) if latest_summary
                                else max(0, campaign["turns"] - campaign["year"] + year),
                                "due": (max(0, year - latest_summary["year"]) if latest_summary
                                        else max(0, campaign["turns"] - campaign["year"] + year)) >= 5,
                            },
                            commentary_history=[dict(comment) for comment in comments])
            if not panels and year == campaign["year"] - campaign["turns"]:
                campaign["opening"] = self.opening_frames(db, pid, process_started, campaign["id"])
            if panels:
                summaries = db.execute("""
                    SELECT year, year_summary FROM dispatches WHERE campaign = ? AND year <= ? AND year_summary <> ''
                    ORDER BY year DESC LIMIT 12
                """, identity).fetchall()
                feed = db.execute("""
                    SELECT year, text, observation, decision FROM commentary_history
                    WHERE campaign = ? AND year <= ? ORDER BY observation DESC LIMIT 16
                """, identity).fetchall()
                campaign.update(summary_history=[dict(note) for note in reversed(summaries)],
                                court_feed=[dict(note) for note in reversed(feed)])
            return campaign

    def publish(self, campaign, year, through, recent=None, year_summary=None, commentary=None, commentary_at=None,
                decision=False, ruler_intro=None):
        fields = ((recent, 700), (year_summary, 1600), (commentary, 1000), (ruler_intro, 600))
        if any(value is not None and (not isinstance(value, str) or len(value) > cap) for value, cap in fields):
            raise ValueError("Use up to 1600 characters for a year summary, 1000 for a court comment, and 600 for a ruler introduction.")
        if year_summary is None and commentary is None and not ruler_intro:
            raise ValueError("Provide a year summary, a court comment, or a ruler introduction.")
        if commentary and commentary_at is None:
            raise ValueError("Include the observation ID for the exchange or development in commentary_at.")
        if commentary_at is not None and (not commentary or type(commentary_at) is not int or not 1 <= commentary_at <= through):
            raise ValueError("Commentary must refer to an observation covered by this dispatch.")
        if type(decision) is not bool or decision and (not commentary or commentary_at != through):
            raise ValueError("Decision commentary needs the current observation for both commentary_at and through.")
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            current = db.execute("""
                SELECT c.year, c.turns FROM observations o JOIN campaigns c ON o.campaign = c.id
                WHERE o.id = ? AND o.campaign = ? AND o.year = ? AND c.ended IS NULL
            """, (through, campaign, year)).fetchone()
            if current is None:
                raise ValueError("Read the chronicle again. That observation does not belong to the active campaign year.")
            if ruler_intro:
                if year != current["year"] or current["turns"]:
                    raise ValueError("Publish the ruler introduction in the opening year of the campaign.")
                db.execute("UPDATE campaigns SET ruler_intro = ? WHERE id = ?", (ruler_intro, campaign))
            if decision and db.execute("SELECT max(id) FROM observations WHERE campaign = ?", (campaign,)).fetchone()[0] != through:
                raise ValueError("The decision screen has changed. Read the chronicle again before giving advice.")
            if commentary_at is not None and not db.execute("""
                SELECT 1 FROM observations WHERE id = ? AND campaign = ? AND year = ? AND excerpt <> ''
            """, (commentary_at, campaign, year)).fetchone():
                raise ValueError("Use the observation showing the actual exchange or development in this year.")
            update = db.execute("""
                INSERT INTO dispatches (campaign, year, through, recent, year_summary, commentary, commentary_at)
                    VALUES (?, ?, ?, coalesce(?, ''), coalesce(?, ''), coalesce(?, ''), ?)
                ON CONFLICT(campaign, year) DO UPDATE SET through = excluded.through,
                    year_summary = coalesce(?, dispatches.year_summary),
                    commentary = coalesce(?, dispatches.commentary),
                    commentary_at = CASE WHEN ? IS NULL THEN dispatches.commentary_at ELSE excluded.commentary_at END
                WHERE excluded.through >= dispatches.through
            """, (campaign, year, through, recent, year_summary, commentary, commentary_at,
                  year_summary, commentary, commentary))
            if not update.rowcount:
                raise ValueError("A dispatch already covers newer events. Read the chronicle again.")
            if commentary:
                db.execute("""
                    INSERT INTO commentary_history (observation, campaign, year, text, decision) VALUES (?, ?, ?, ?, ?)
                    ON CONFLICT(observation) DO UPDATE SET text = excluded.text, decision = excluded.decision
                """, (commentary_at, campaign, year, commentary, decision))
