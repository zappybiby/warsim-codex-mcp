"""Read and control a running Warsim console on Windows."""

import argparse
import ctypes as C
from ctypes import wintypes as W
import hashlib
import json
import math
import os
import re
import struct
import subprocess
import sys
import time

from warsim_overview import read_overview
from warsim_semantics import annual_report_visible, confirmed_choice, visible_prompt


class Coord(C.Structure):
    _fields_ = [("x", W.SHORT), ("y", W.SHORT)]


class Rect(C.Structure):
    _fields_ = [(edge, W.SHORT) for edge in ("left", "top", "right", "bottom")]


class BufferInfo(C.Structure):
    _fields_ = [
        ("size", Coord), ("cursor", Coord), ("attributes", W.WORD),
        ("window", Rect), ("maximum_window_size", Coord),
    ]


class FontInfo(C.Structure):
    _fields_ = [("size", W.ULONG), ("index", W.DWORD), ("cell", Coord),
                ("family", W.UINT), ("weight", W.UINT), ("face", W.WCHAR * 32)]


class Cell(C.Structure):
    _fields_ = [("character", W.WORD), ("attributes", W.WORD)]


class KeyEvent(C.Structure):
    _fields_ = [
        ("down", W.BOOL), ("repeat", W.WORD), ("virtual_key", W.WORD),
        ("scan_code", W.WORD), ("character", W.WORD), ("modifiers", W.DWORD),
    ]


class InputRecord(C.Structure):
    # The key event is the largest member of the native INPUT_RECORD union.
    _fields_ = [("type", W.WORD), ("key", KeyEvent)]


class ProcessEntry(C.Structure):
    _fields_ = [
        ("size", W.DWORD), ("usage", W.DWORD), ("pid", W.DWORD),
        ("heap_id", C.c_size_t), ("module_id", W.DWORD), ("threads", W.DWORD),
        ("parent_pid", W.DWORD), ("priority", W.LONG), ("flags", W.DWORD),
        ("name", W.WCHAR * 260),
    ]


if os.name == "nt":
    kernel = C.WinDLL("kernel32", use_last_error=True)
    user = C.WinDLL("user32", use_last_error=True)


def bind(library, name, result, *arguments):
    function = getattr(library, name)
    function.restype = result
    function.argtypes = arguments
    return function


if os.name == "nt":
    attach_console = bind(kernel, "AttachConsole", W.BOOL, W.DWORD)
    free_console = bind(kernel, "FreeConsole", W.BOOL)
    get_console_window = bind(kernel, "GetConsoleWindow", W.HWND)
    get_console_mode = bind(kernel, "GetConsoleMode", W.BOOL, W.HANDLE, C.POINTER(W.DWORD))
    create_file = bind(kernel, "CreateFileW", W.HANDLE, W.LPCWSTR, W.DWORD,
                       W.DWORD, C.c_void_p, W.DWORD, W.DWORD, W.HANDLE)
    close_handle = bind(kernel, "CloseHandle", W.BOOL, W.HANDLE)
    get_buffer_info = bind(kernel, "GetConsoleScreenBufferInfo", W.BOOL,
                           W.HANDLE, C.POINTER(BufferInfo))
    get_console_font = bind(kernel, "GetCurrentConsoleFontEx", W.BOOL,
                            W.HANDLE, W.BOOL, C.POINTER(FontInfo))
    read_output = bind(kernel, "ReadConsoleOutputW", W.BOOL, W.HANDLE,
                       C.POINTER(Cell), Coord, Coord, C.POINTER(Rect))
    write_input = bind(kernel, "WriteConsoleInputW", W.BOOL, W.HANDLE,
                       C.POINTER(InputRecord), W.DWORD, C.POINTER(W.DWORD))
    snapshot_processes = bind(kernel, "CreateToolhelp32Snapshot", W.HANDLE,
                              W.DWORD, W.DWORD)
    first_process = bind(kernel, "Process32FirstW", W.BOOL, W.HANDLE,
                         C.POINTER(ProcessEntry))
    next_process = bind(kernel, "Process32NextW", W.BOOL, W.HANDLE,
                        C.POINTER(ProcessEntry))
    open_process = bind(kernel, "OpenProcess", W.HANDLE, W.DWORD, W.BOOL, W.DWORD)
    list_modules = bind(kernel, "K32EnumProcessModules", W.BOOL, W.HANDLE,
                        C.POINTER(W.HMODULE), W.DWORD, C.POINTER(W.DWORD))
    module_filename = bind(kernel, "K32GetModuleFileNameExW", W.DWORD, W.HANDLE,
                           W.HMODULE, W.LPWSTR, W.DWORD)
    read_process_memory = bind(kernel, "ReadProcessMemory", W.BOOL, W.HANDLE,
                               C.c_void_p, C.c_void_p, C.c_size_t, C.POINTER(C.c_size_t))
    get_process_times = bind(kernel, "GetProcessTimes", W.BOOL, W.HANDLE,
                             *([C.POINTER(W.FILETIME)] * 4))
    wait_for_object = bind(kernel, "WaitForSingleObject", W.DWORD, W.HANDLE, W.DWORD)
    find_virtual_key = bind(user, "VkKeyScanW", W.SHORT, W.WCHAR)
    find_scan_code = bind(user, "MapVirtualKeyW", W.UINT, W.UINT, W.UINT)


INVALID_HANDLE = C.c_void_p(-1).value
WAIT_TIMEOUT = 258
FILE_READ = 0x80000000
FILE_WRITE = 0x40000000
INTERACTION_TIMEOUT = 25
# These 32-bit globals are from the verified Steam Warsim 1.3.5 executable.
GAME_BUILD_SHA256 = "93d159754192876538b175b1a50a515e256806dce9f03e2d7f50a32880686e5f"
GAME_YEAR_RVA = 0xCD50F4
EXPLORATION_RVAS = {"realm": 0xCD5124, "beyond_bonus": 0xFFCF20}  # Locs, LandBeyondExploreChances
PROMPT_LINE = re.compile(r"^(?:\d+|[a-z])\)\s+\S|^press\s+.+\s+to\s+|\([yn]/[yn]\)\s*[?:]?$", re.I)
WORKING_LINE = re.compile(r"^\s*(?:loadtip:|(?:please wait|loading(?: (?:the|your) (?:game|save))?|"
                          r"processing (?:the )?(?:year|turn))\s*[.!…]*\s*$)", re.I | re.M)


def require(success, operation):
    if not success:
        error = C.WinError(C.get_last_error())
        raise OSError(f"{operation}: {error}")


def game_pid(requested):
    handle = snapshot_processes(2, 0)  # TH32CS_SNAPPROCESS
    require(handle != INVALID_HANDLE, "List Windows processes")
    try:
        entry = ProcessEntry(size=C.sizeof(ProcessEntry))
        require(first_process(handle, C.byref(entry)), "Read Windows process list")
        matches = []
        while True:
            if entry.name.casefold() == "warsim.exe" and requested in (None, entry.pid):
                matches.append(entry.pid)
            if not next_process(handle, C.byref(entry)):
                require(C.get_last_error() == 18, "Read Windows process list")
                break
    finally:
        close_handle(handle)
    if not matches:
        raise OSError(f"PID {requested} is not Warsim.exe" if requested else "Open Warsim first.")
    if len(matches) > 1:
        raise OSError(f"Multiple Warsim instances are running. Select --pid from {matches}.")
    return matches[0]


def open_game_memory(pid):
    process = open_process(0x0410, False, pid)  # QUERY_INFORMATION | VM_READ
    if not process:
        return None, None
    address = None
    try:
        module, required = W.HMODULE(), W.DWORD()
        if list_modules(process, C.byref(module), C.sizeof(module), C.byref(required)) and module.value:
            name = C.create_unicode_buffer(32768)
            length = module_filename(process, module, name, len(name))
            if 0 < length < len(name):
                with open(name.value, "rb") as executable:
                    digest = hashlib.file_digest(executable, "sha256").hexdigest()
                if digest == GAME_BUILD_SHA256:
                    address = module.value
    except OSError:
        pass
    finally:
        if address is None:
            close_handle(process)
    return (process, address) if address is not None else (None, None)


class GameMemory:
    def __init__(self, process, base):
        self.memory_process = process
        self.image_base = base

    def game_bytes(self, address, size):
        buffer, copied = C.create_string_buffer(size), C.c_size_t()
        if read_process_memory(self.memory_process, address, buffer, size, C.byref(copied)) and copied.value == size:
            return buffer.raw
        return None

    def game_integer(self, offset):
        data = self.game_bytes(self.image_base + offset, 4)
        return int.from_bytes(data, "little", signed=True) if data is not None else None

    def game_string(self, offset, limit=512, multiline=False):
        # The 64-bit libstdc++ string begins with a data pointer and byte count.
        header = self.game_bytes(self.image_base + offset, 16)
        if header is None:
            return None
        pointer, length = struct.unpack("<QQ", header)
        if length == 0:
            return ""
        if not pointer or length > limit:
            return None
        raw = self.game_bytes(pointer, length)
        if raw is None:
            return None
        value = raw.decode("cp437")
        return value if multiline else " ".join(value.split())


class Console(GameMemory):
    def __init__(self, pid, overview=False):
        self.pid = pid
        self.process = None
        self.output = None
        self.input = None
        super().__init__(None, None)
        self.attached = False
        self.overview_enabled = overview
        self.overview = None
        self.last_overview = 0.0

    def __enter__(self):
        self.process = open_process(0x00101000, False, self.pid)  # SYNCHRONIZE | QUERY_LIMITED_INFORMATION
        require(self.process, f"Open Warsim process {self.pid}")
        try:
            require(attach_console(self.pid), f"Attach to Warsim console {self.pid}")
            self.attached = True
            self.output = self.open_device("CONOUT$", FILE_READ)
            self.hwnd = get_console_window()
            created, exited, system, user_time = [W.FILETIME() for _ in range(4)]
            require(get_process_times(self.process, C.byref(created), C.byref(exited),
                                      C.byref(system), C.byref(user_time)), "Identify Warsim process")
            self.process_started = (created.dwHighDateTime << 32) | created.dwLowDateTime
            try:
                self.input = self.open_device("CONIN$", FILE_READ)
            except OSError:
                pass
            self.memory_process, self.image_base = open_game_memory(self.pid)
        except BaseException:
            self.__exit__(None, None, None)
            raise
        return self

    def __exit__(self, *_):
        if self.output:
            close_handle(self.output)
        if self.input:
            close_handle(self.input)
        if self.memory_process:
            close_handle(self.memory_process)
        if self.attached:
            free_console()
        close_handle(self.process)

    @staticmethod
    def open_device(name, access):
        handle = create_file(name, access, 3, None, 3, 0, None)
        require(handle != INVALID_HANDLE, f"Open console device {name}")
        return handle

    def check_running(self):
        status = wait_for_object(self.process, 0)
        if status == 0:
            raise OSError("Warsim closed.")
        require(status == WAIT_TIMEOUT, "Check Warsim process")

    def add_context(self, screen):
        if not self.memory_process:
            return
        from warsim_context import sample_context
        try:
            context = sample_context(self.memory_process, self.image_base)
        except (OSError, AttributeError):
            return
        if context:
            fresh = self.read(annual_report=context["stage"] == "annual")
            if fresh["revision"] == screen["revision"]:
                screen["context"] = context
                screen.pop("report", None)
                if "report" in fresh:
                    screen["report"] = fresh["report"]

    def read(self, annual_report=None):
        self.check_running()
        info = BufferInfo()
        # The console can be resized between querying the viewport and reading it.
        for _ in range(3):
            require(get_buffer_info(self.output, C.byref(info)), "Read console dimensions")
            region = info.window
            width = region.right - region.left + 1
            height = region.bottom - region.top + 1
            cells = (Cell * (width * height))()
            bounds = bytes(region)
            require(read_output(self.output, cells, Coord(width, height), Coord(),
                                C.byref(region)), "Read console text")
            if bytes(region) == bounds:
                break
        else:
            raise OSError("The console viewport is changing size. Try again.")

        rows = self.decode_rows(cells, width)
        screen = {
            "pid": self.pid,
            "width": width,
            "height": height,
            "cursor": [info.cursor.x - region.left, info.cursor.y - region.top],
            "text": "\n".join(rows).rstrip("\n"),
        }
        font = FontInfo(size=C.sizeof(FontInfo))
        if get_console_font(self.output, False, C.byref(font)) and font.cell.y > 0:
            screen["font"] = dict(face=font.face, width=font.cell.x, height=font.cell.y, weight=font.weight)
        mode = W.DWORD()
        if self.input and get_console_mode(self.input, C.byref(mode)):
            screen["input_mode"] = mode.value
        screen["revision"] = hashlib.sha256(json.dumps(screen).encode("ascii")).hexdigest()[:16]
        if annual_report or (annual_report is None and annual_report_visible(screen["text"])):
            # Annual reports clear the buffer and can scroll above the visible console.
            top = max(0, region.top - 64)
            count = region.top - top
            earlier = None
            if count:
                bounds = Rect(region.left, top, region.right, region.top - 1)
                expected = bytes(bounds)
                history = (Cell * (width * count))()
                if read_output(self.output, history, Coord(width, count), Coord(), C.byref(bounds)) and bytes(bounds) == expected:
                    earlier = self.decode_rows(history, width)
            if not count or earlier is not None:
                prefix = "\n".join(earlier or []).lstrip("\n")
                screen["report"] = {"text": prefix + "\n" + screen["text"] if prefix else screen["text"],
                                    "restored_lines": len(prefix.split("\n")) if prefix else 0,
                                    "truncated": top > 0}
        if self.memory_process:
            year = self.game_integer(GAME_YEAR_RVA)
            if year is not None and year > 0:
                screen["game_year"] = year
            screen["exploration_counters"] = {name: value for name, offset in EXPLORATION_RVAS.items()
                                              if (value := self.game_integer(offset)) is not None and value >= 0}
            now = time.monotonic()
            if self.overview_enabled and now - self.last_overview >= 0.35:
                self.last_overview = now
                self.overview = read_overview(self.game_integer, self.game_string, screen.get("game_year"),
                                              screen["exploration_counters"])
            if self.overview_enabled and self.overview:
                screen["kingdom_overview"] = self.overview
        screen.update(hwnd=self.hwnd, process_started=self.process_started, captured_at=time.time_ns())
        return screen

    @staticmethod
    def decode_rows(cells, width):
        # Decode UTF-16 by row so surrogate pairs remain intact.
        rows = []
        for offset in range(0, len(cells), width):
            row = cells[offset:offset + width]
            units = (W.WORD * width)(*(cell.character or 32 for cell in row))
            rows.append(bytes(units).decode("utf-16-le", errors="replace").rstrip(" "))
        return rows

    def send(self, text, enter):
        self.check_running()
        events = []
        for character in text + ("\r" if enter else ""):
            units = character.encode("utf-16-le")
            mapping = find_virtual_key(character) if len(units) == 2 else -1
            if character == "\r":
                virtual_key, modifiers = 0x0D, 0
            elif mapping != -1 and mapping >> 8 in (0, 1):
                virtual_key, modifiers = mapping & 0xFF, 0x10 if mapping >> 8 else 0
            else:
                virtual_key, modifiers = 0, 0
            scan_code = find_scan_code(virtual_key, 0) if virtual_key else 0
            for offset in range(0, len(units), 2):
                unit = int.from_bytes(units[offset:offset + 2], "little")
                for down in (True, False):
                    events.append(InputRecord(1, KeyEvent(down, 1, virtual_key,
                                                          scan_code, unit, modifiers)))
        handle = self.open_device("CONIN$", FILE_WRITE)
        try:
            written = W.DWORD()
            require(write_input(handle, (InputRecord * len(events))(*events), len(events),
                                C.byref(written)), "Send keys to Warsim")
            if written.value != len(events):
                raise OSError(f"Warsim accepted {written.value} of {len(events)} key events.")
        finally:
            close_handle(handle)


def wait_for_update(console, after, timeout, settle):
    deadline = time.monotonic() + timeout
    candidate = None
    while True:
        screen = console.read()
        now = time.monotonic()
        revision = screen["revision"]
        if revision != candidate:
            candidate = revision
            stable_since = now
        if revision != after and now - stable_since >= settle:
            return "changed", screen
        if now >= deadline:
            return "timeout", screen
        time.sleep(min(0.075, deadline - now))


def interaction_delay(screen):
    """Use a short quiet period at recognizable prompts and give other text time to finish."""
    text = screen["text"].strip()
    if not text or WORKING_LINE.search(text):
        return None
    tail = text.splitlines()[-1].strip()
    if visible_prompt(screen)["kind"] != "unknown" or PROMPT_LINE.search(tail) or tail.endswith(("?", ":")):
        return 0.14
    return 0.65


def echo_text(screen, typed):
    """Predict a briefly echoed choice at the old prompt, before the game redraws."""
    x, y = screen["cursor"]
    if not typed or not (0 <= x < screen["width"] and 0 <= y < screen["height"]):
        return None
    rows = screen["text"].split("\n")
    rows.extend([""] * max(0, y + 1 - len(rows)))
    line = rows[y].ljust(x)
    rows[y] = line[:x] + typed + line[x + len(typed):]
    return "\n".join(rows).strip()


def settled_interaction(console, screen, timeout, *, after_input=False, typed=""):
    """Read through redraws and loading screens before handing control back to the caller."""
    original = screen["text"].strip() if after_input else None
    echo = echo_text(screen, typed) if after_input else None
    start = time.monotonic()
    stable_since, revision = start, screen["revision"]
    saw_new_frame = False
    while True:
        now = time.monotonic()
        if screen["revision"] != revision:
            stable_since, revision = now, screen["revision"]

        delay = interaction_delay(screen)
        text = screen["text"].strip()
        is_echo = after_input and text != original and text == echo
        is_original = after_input and text == original
        if after_input and not (is_echo or is_original):
            saw_new_frame = True
        if delay is not None and not is_echo and now - stable_since >= delay:
            if not is_original:
                return ("changed" if after_input else "current"), screen
            if saw_new_frame or now - start >= 1.0:
                return "unchanged", screen
        if now - start >= timeout:
            return "busy", screen
        time.sleep(min(0.035, max(0, start + timeout - now)))
        screen = console.read()


def guarded_input(console, args, screen):
    if args.after != screen["revision"] or interaction_delay(screen) is None:
        status, screen = settled_interaction(console, screen, args.timeout)
        return ("stale" if status == "current" else status), {**screen, "input_sent": False}
    console.send(args.text, not args.no_enter)
    typed = args.text if not args.no_enter else ""
    status, response = settled_interaction(console, screen, args.timeout, after_input=True, typed=typed)
    if status == "changed" and typed and (choice := confirmed_choice(screen, response, typed)):
        response["confirmed_choice"] = choice
        if "The annals of history remember well your rise to the throne." in screen["text"]:
            response["opening_origin"] = choice.removeprefix("Chose: ")
    return status, {**response, "input_sent": True}


def emit(status, screen, as_json):
    if as_json:
        print(json.dumps({"status": status, **screen}, ensure_ascii=False), flush=True)
    else:
        print(f"{status} | PID {screen['pid']} | revision {screen['revision']}")
        print(screen["text"], flush=True)


def duration(value):
    seconds = float(value)
    if not math.isfinite(seconds) or seconds < 0:
        raise argparse.ArgumentTypeError("expected a finite duration of zero or more seconds")
    return seconds


def parse_args(raw_args):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pid", type=int, help="select a PID if several Warsim instances are open")
    parser.add_argument("--json", action="store_true", help="print structured screen data")
    commands = parser.add_subparsers(dest="command", required=True)
    read = commands.add_parser("read", help="read the current console screen")
    wait = commands.add_parser("wait", help="wait for a new screen")
    send = commands.add_parser("send", help="send a menu choice or text and wait for a response")
    watch = commands.add_parser("watch", help="stream screen changes as JSON lines until stopped")
    for command in (read, watch):
        command.add_argument("--overview", action="store_true", help="include live kingdom state when supported")
    for command in (read, send):
        command.add_argument("--guard", action="store_true", help=argparse.SUPPRESS)
        command.add_argument("--context", action="store_true", help="identify the active game handler")
    for command in (wait, watch):
        command.add_argument("--after", metavar="REVISION", help="wait for a screen with a different revision")
    send.add_argument("--after", metavar="REVISION", help="send only if the current revision matches")
    for command in (wait, send, watch):
        command.add_argument("--settle", type=duration, default=0.3,
                             help="seconds of stable text before reporting a change (default 0.3)")
    for command in (wait, send):
        command.add_argument("--timeout", type=duration, default=15,
                             help="maximum seconds to wait (default 15)")
    send.add_argument("text", nargs="?", default="", help="omit to send Enter by itself")
    send.add_argument("--no-enter", action="store_true", help="send the text without Enter")
    send.add_argument("--no-wait", action="store_true", help="return immediately after sending")
    args = parser.parse_args(raw_args)
    if args.command == "send" and args.guard and not args.after:
        parser.error("a guarded send requires a screen revision")
    if args.command == "send" and (
        (args.no_enter and not args.text) or len(args.text) > 512
        or (args.text and not args.text.isprintable())
    ):
        parser.error("send takes up to 512 printable characters, or an empty line with Enter")
    return args


def run(args):
    with Console(game_pid(args.pid), overview=getattr(args, "overview", False)) as console:
        screen = console.read()
        if args.command == "read":
            status = "current"
            if args.guard:
                status, screen = settled_interaction(console, screen, INTERACTION_TIMEOUT)
            if args.context and status == "current":
                console.add_context(screen)
            emit(status, screen, args.json)
            return 0
        if args.command == "send":
            if args.guard:
                status, screen = guarded_input(console, args, screen)
                if args.context and status in ("changed", "stale"):
                    console.add_context(screen)
                emit(status, screen, args.json)
                return 2 if status == "stale" else 0
            if args.after and args.after != screen["revision"]:
                if args.context:
                    console.add_context(screen)
                emit("stale", screen, args.json)
                return 2
            console.send(args.text, not args.no_enter)
            if args.no_wait:
                emit("sent", console.read(), args.json)
                return 0
        after = args.after or screen["revision"]
        if args.command == "watch":
            overview = screen.get("kingdom_overview")
            if not args.after:
                emit("current", screen, True)
            while True:
                status, screen = wait_for_update(console, after, 1 if args.overview else 60, args.settle)
                changed_overview = overview != screen.get("kingdom_overview")
                if status == "changed" or (changed_overview and screen["revision"] == after):
                    overview = screen.get("kingdom_overview")
                    emit("state" if status == "timeout" else status, screen, True)
                    after = screen["revision"]
        status, screen = wait_for_update(console, after, args.timeout, args.settle)
        if args.command == "send" and args.context and status == "changed":
            console.add_context(screen)
        emit(status, screen, args.json)
        return 0


def main():
    worker = len(sys.argv) > 1 and sys.argv[1] == "--worker"
    args = parse_args(sys.argv[2:] if worker else sys.argv[1:])
    if os.name != "nt":
        sys.exit("The Warsim console bridge requires Windows.")
    if worker:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        try:
            return run(args)
        except OSError as error:
            sys.exit(str(error))

    # Keep this process in the caller's console. Only the piped worker attaches to Warsim.
    with subprocess.Popen([sys.executable, __file__, "--worker", *sys.argv[1:]],
                          stdout=subprocess.PIPE, creationflags=subprocess.DETACHED_PROCESS) as process:
        try:
            for line in process.stdout:
                sys.stdout.buffer.write(line)
                sys.stdout.buffer.flush()
            return process.wait()
        except KeyboardInterrupt:
            return 130
        finally:
            if process.poll() is None:
                process.terminate()


if __name__ == "__main__":
    sys.exit(main())
