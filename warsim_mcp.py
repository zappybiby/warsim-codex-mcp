"""Expose Warsim and its companion as local MCP tools over standard input and output."""

import argparse
import json
from pathlib import Path
import sqlite3
import subprocess
import sys

from warsim_kingdom import read_menu, read_state
from warsim import INTERACTION_TIMEOUT
from warsim_chronicle import Chronicle, DEFAULT_DATA, ROOT, console_command
from warsim_semantics import screen_context, visible_prompt


INSTRUCTIONS = (
    "Use read_kingdom_state for current figures and menu 11 for annual report text. "
    "Use kingdom_menu to look up possible paths, then confirm choices on the live screen. "
    "Read the screen and use its revision to send input. Context identifies the active game handler when available. The prompt field describes the input. "
    "Choose from the current text and available options. Exploration shows routes and remaining chances. Send handles animations. "
    "If busy or unchanged, read again before deciding. Recent actions are captured automatically. "
    "Write court commentary in the ruler's first-person voice, as the Queen or King shown in the game. "
    "On reaching the first kingdom menu after starting a new game, read the opening in read_chronicle. "
    "Use publish_dispatch with ruler_intro to introduce the ruler, their personality and what they plan to do. "
    "Base facts about the ruler's rise and the state of the realm on the opening text. Carry the same voice forward. "
    "Comment on each throne room petitioner or notable exchange. React to arena bouts and court mishaps "
    "with royal humor in one or two short sentences. "
    "For a consequential choice, give the ruler's thoughts while its options are still on screen. "
    "Publish with decision=true and cite the latest observation before sending your choice. "
    "If the ruler is deciding, leave the offer open for them. Keep routine navigation moving. "
    "Use ordinary commentary for reactions to an interesting exchange or actual outcome. "
    "After every annual report, publish short in-character commentary anchored to the report before moving on. "
    "At every kingdom-menu turn, read the chronicle and check summary_schedule. When due, refresh the notable events and goals "
    "with publish_dispatch before continuing. Preserve older facts and active goals in latest_summary. Never go more than five turns between reviews. "
    "Keep names and facts grounded in the game. Open the companion to show the desktop panels."
)
PROTOCOLS = {"2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25"}


def integer(description, minimum=1, maximum=None):
    field = {"type": "integer", "description": description, "minimum": minimum}
    if maximum is not None:
        field["maximum"] = maximum
    return field


def string(description, maximum):
    return {"type": "string", "description": description, "maxLength": maximum}


class WarsimTools:
    def __init__(self, chronicle):
        self.chronicle = chronicle

    def screen(self, operation="read", *options, pid=None):
        if pid is not None and (type(pid) is not int or not 1 <= pid <= 0xffffffff):
            raise ValueError("PID must be a positive Windows process ID.")
        proc = subprocess.run(console_command(operation, "--guard", "--context", *options, pid=pid), capture_output=True,
                              encoding="utf-8", errors="replace", timeout=INTERACTION_TIMEOUT + 6,
                              creationflags=subprocess.DETACHED_PROCESS)
        if proc.returncode not in (0, 2) or not proc.stdout.strip():
            raise OSError(proc.stderr.strip() or "Warsim console command failed.")
        screen = json.loads(proc.stdout)
        if screen["status"] in ("current", "changed", "stale", "unchanged"):
            self.chronicle.observe(screen)
        return screen

    @staticmethod
    def response(screen):
        result = {key: screen[key] for key in ("status", "pid", "revision", "text", "width", "height", "cursor")}
        if screen["status"] in ("busy", "unchanged"):
            result["revision"] = None
        result["prompt"] = visible_prompt(screen) if result["revision"] else {"kind": "unknown"}
        result["context"] = screen_context(screen, result["prompt"]) if result["revision"] else {"family": "unknown"}
        if "game_year" in screen and not ("Start a New Game" in screen["text"] and "Load a Savegame" in screen["text"]):
            result.update(game_year=screen["game_year"], year_source="memory")
        if "input_sent" in screen:
            result["input_sent"] = screen["input_sent"]
        if "report" in screen:
            result["report"] = screen["report"]
        return result

    kingdom_menu = staticmethod(read_menu)
    read_kingdom_state = staticmethod(read_state)

    def read_screen(self, pid=None):
        return self.response(self.screen(pid=pid))

    def send_input(self, revision, text="", enter=True, pid=None):
        if not isinstance(revision, str) or len(revision) != 16:
            raise ValueError("Pass the revision from the latest Warsim screen.")
        if not isinstance(text, str) or len(text) > 512 or (text and not text.isprintable()):
            raise ValueError("Use up to 512 printable characters, or an empty string for Enter.")
        if type(enter) is not bool or not (text or enter):
            raise ValueError("Send text, Enter, or both.")
        args = ["--after", revision, "--timeout", str(INTERACTION_TIMEOUT)]
        if not enter:
            args.append("--no-enter")
        return self.response(self.screen("send", *args, "--", text, pid=pid))

    def read_chronicle(self, pid=None, year=None, limit=6):
        if type(limit) is not int or not 1 <= limit <= 15:
            raise ValueError("Return between 1 and 15 observations.")
        if year is not None and (type(year) is not int or year < 1):
            raise ValueError("A campaign year must be a positive integer.")
        screen = self.screen(pid=pid)
        view = self.chronicle.view(screen["pid"], screen["process_started"], limit, year)
        if view and "game_year" in screen:
            view.update(game_year=screen["game_year"], year_source="memory")
        if view:
            return view
        opening = self.chronicle.opening(screen["pid"], screen["process_started"])
        return {"status": "opening", "opening": opening} if opening else {
            "status": "waiting", "message": "Start or load a campaign and reach the kingdom menu."}

    def publish_dispatch(self, campaign, year, through, recent=None, year_summary=None, commentary=None,
                         commentary_at=None, decision=False, ruler_intro=None):
        if any(type(field) is not int or field < 1 for field in (campaign, year, through)):
            raise ValueError("Use the campaign ID, selected year, and observation ID from the chronicle.")
        self.chronicle.publish(campaign, year, through, recent, year_summary, commentary, commentary_at,
                               decision=decision, ruler_intro=ruler_intro)
        return {"status": "published", "campaign": campaign, "year": year, "through": through}

    def open_companion(self, pid=None):
        target = self.screen(pid=pid)["pid"] if pid is not None else None
        options = ["--pid", str(target)] if target else []
        process = subprocess.Popen([sys.executable, "-B", str(ROOT / "warsim_companion.py"),
                                    "--data", str(self.chronicle.path), *options], cwd=ROOT,
                                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                   stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW)
        return {"status": "launch_requested", "pid": process.pid}


def tool_catalog():
    pid = integer("Optional Warsim process ID if more than one instance is running.", 1, 0xffffffff)
    revision = string("Revision returned by the previous screen tool.", 16)
    tools = [
        ("kingdom_menu", "Browse possible kingdom menu paths without using the game console.",
         {"path": string("Omit for the root or pass a returned submenu path such as 1/1/1.", 128)}, [], True),
        ("read_kingdom_state", "Read kingdom data directly from memory. Omit menu for all groups except long report text.",
         {"pid": pid, "menu": integer("Choose a section from 1 to 11. Menu 11 includes stored report text.", 1, 11)}, [], True),
        ("read_screen", "Read the settled Warsim console, with visible prompt hints, live year and annual report text when available.", {"pid": pid}, [], True),
        ("send_input", "Send a choice or text and get the next settled screen and prompt hints. A stale revision sends no input.",
         {"pid": pid, "revision": revision,
          "text": string("Text to type. Leave it empty to press Enter by itself.", 512),
          "enter": {"type": "boolean", "description": "Append Enter. Defaults to true."}}, ["revision"], False),
        ("read_chronicle", "Read the campaign's opening, playtime, completed turns, recent outcomes, observations, and summary update schedule for a year.",
         {"pid": pid, "year": integer("Defaults to the current campaign year."),
          "limit": integer("Maximum observations to return. Defaults to 6.", 1, 15)}, [], True),
        ("publish_dispatch", "Introduce a new ruler, refresh notable events when summary_schedule is due, or post court commentary about a specific observation.",
         {"campaign": integer("Campaign ID from read_chronicle."), "year": integer("Year being summarized."),
          "through": integer("Newest observation this dispatch covers."),
          "year_summary": string("Keep notable events and current goals for the whole year. Preserve earlier facts.", 1600),
          "ruler_intro": string("In a new campaign's first year, introduce the ruler, how they rose, their personality and their plans in their own voice.", 600),
          "commentary": string("A short first-person remark as the reigning Queen or King about the cited choice, exchange, or outcome.", 1000),
          "commentary_at": integer("Observation ID showing the choice, exchange, or development. Required with commentary."),
          "decision": {"type": "boolean", "description": "Give priority to advice for the pending choice. Use the current observation for both IDs."}},
         ["campaign", "year", "through"], False),
        ("open_companion", "Open the desktop panels that follow the Warsim console window.", {"pid": pid}, [], False),
    ]
    return {name: {"name": name, "description": description,
                   "inputSchema": {"type": "object", "properties": properties,
                                   "required": required, "additionalProperties": False},
                   "annotations": {"readOnlyHint": read_only, "openWorldHint": False}}
            for name, description, properties, required, read_only in tools}


class RpcError(Exception):
    def __init__(self, code, message):
        self.code, self.message = code, message


def handle(method, params, tools, catalog):
    if method == "initialize":
        version = params.get("protocolVersion")
        return {"protocolVersion": version if isinstance(version, str) and version in PROTOCOLS else "2025-11-25",
                "serverInfo": {"name": "warsim", "version": "1.3.0"},
                "capabilities": {"tools": {}}, "instructions": INSTRUCTIONS}
    if method == "ping":
        return {}
    if method == "tools/list":
        return {"tools": list(catalog.values())}
    if method == "tools/call":
        name = params.get("name")
        if not isinstance(name, str) or name not in catalog:
            raise RpcError(-32602, "Unknown Warsim tool.")
        arguments = params.get("arguments", {})
        if not isinstance(arguments, dict):
            raise RpcError(-32602, "Tool arguments must be an object.")
        try:
            result = getattr(tools, name)(**arguments)
        except (TypeError, ValueError, OSError, subprocess.SubprocessError, sqlite3.Error) as error:
            return {"isError": True, "content": [{"type": "text", "text": str(error)}]}
        return {"structuredContent": result, "content": [{"type": "text", "text": json.dumps(result, ensure_ascii=False)}]}
    raise RpcError(-32601, "Method not found.")


def serve(tools):
    catalog = tool_catalog()
    sys.stdin.reconfigure(encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8", newline="\n")
    for line in sys.stdin:
        request_id = None
        try:
            request = json.loads(line)
            if not isinstance(request, dict) or request.get("jsonrpc") != "2.0":
                raise RpcError(-32600, "Invalid JSON-RPC request.")
            if "id" not in request:
                continue  # MCP notifications have no response.
            request_id = request["id"]
            method = request.get("method")
            params = request.get("params", {})
            if not isinstance(params, dict):
                raise RpcError(-32602, "Request params must be an object.")
            payload = {"result": handle(method, params, tools, catalog)}
        except json.JSONDecodeError:
            payload = {"error": {"code": -32700, "message": "Invalid JSON."}}
        except RpcError as error:
            payload = {"error": {"code": error.code, "message": error.message}}
        print(json.dumps({"jsonrpc": "2.0", "id": request_id, **payload}, ensure_ascii=False), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, default=DEFAULT_DATA, help="companion database path")
    args = parser.parse_args()
    serve(WarsimTools(Chronicle(args.data.resolve())))


if __name__ == "__main__":
    main()
