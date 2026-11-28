"""Dock the Warsim chronicle beside the native game window."""

import argparse
import ctypes as C
from ctypes import wintypes as W
import hashlib
import json
from pathlib import Path
from os.path import commonprefix
from queue import Empty, SimpleQueue
import re
import sqlite3
import subprocess
from threading import Event, Lock, Thread
import time
import tkinter as tk
from tkinter import font as tkfont

from warsim import bind, close_handle, kernel, user
from warsim_chronicle import Chronicle, DEFAULT_DATA, console_command
from warsim_overview import overview_rows


class MonitorInfo(C.Structure):
    _fields_ = [("size", W.DWORD), ("monitor", W.RECT), ("work", W.RECT), ("flags", W.DWORD)]


is_window = bind(user, "IsWindow", W.BOOL, W.HWND)
is_visible = bind(user, "IsWindowVisible", W.BOOL, W.HWND)
is_minimized = bind(user, "IsIconic", W.BOOL, W.HWND)
is_maximized = bind(user, "IsZoomed", W.BOOL, W.HWND)
get_rect = bind(user, "GetWindowRect", W.BOOL, W.HWND, C.POINTER(W.RECT))
dwm = C.WinDLL("dwmapi")
get_frame = bind(dwm, "DwmGetWindowAttribute", W.LONG, W.HWND, W.DWORD, C.c_void_p, W.DWORD)
nearest_monitor = bind(user, "MonitorFromWindow", W.HMONITOR, W.HWND, W.DWORD)
monitor_info = bind(user, "GetMonitorInfoW", W.BOOL, W.HMONITOR, C.POINTER(MonitorInfo))
window_dpi = bind(user, "GetDpiForWindow", W.UINT, W.HWND)
enable_dpi = bind(user, "SetProcessDpiAwarenessContext", W.BOOL, C.c_void_p)
get_foreground = bind(user, "GetForegroundWindow", W.HWND)
get_ancestor = bind(user, "GetAncestor", W.HWND, W.HWND, W.UINT)
get_style = bind(user, "GetWindowLongPtrW", C.c_ssize_t, W.HWND, C.c_int)
set_style = bind(user, "SetWindowLongPtrW", C.c_ssize_t, W.HWND, C.c_int, C.c_ssize_t)
position = bind(user, "SetWindowPos", W.BOOL, W.HWND, W.HWND, *([C.c_int] * 4), W.UINT)
create_mutex = bind(kernel, "CreateMutexW", W.HANDLE, C.c_void_p, W.BOOL, W.LPCWSTR)

BG = "#0c0c0c"
RULE = "#3f3f3f"
TEXT = "#f2f2f2"
ACCENT = "#61d6d6"
MUTED = "#b9b9b9"
TYPE_INTERVAL_MS = 20
FEED_SPEED = 95  # pixels per second


def fit_text(value, width, measure):
    if measure(value) <= width:
        return value
    while value and measure(value + "…") > width:
        value = value[:-1]
    return value.rstrip() + "…" if value else ""


class Watcher:
    def __init__(self, chronicle, pid):
        self.chronicle = chronicle
        self.pid = pid
        self.stop = Event()
        self.lock = Lock()
        self.worker = None
        self.events = SimpleQueue()
        self.thread = Thread(target=self.run, daemon=True)
        self.thread.start()

    def run(self):
        while not self.stop.is_set():
            try:
                with subprocess.Popen(console_command("watch", "--overview", pid=self.pid), stdout=subprocess.PIPE,
                                      stderr=subprocess.DEVNULL, encoding="utf-8",
                                      creationflags=subprocess.DETACHED_PROCESS) as worker:
                    with self.lock:
                        self.worker = worker
                        if self.stop.is_set():
                            worker.terminate()
                    try:
                        for line in worker.stdout:
                            screen = json.loads(line)
                            self.chronicle.observe(screen)
                            self.events.put(screen)
                    finally:
                        if worker.poll() is None:
                            worker.terminate()
            except (OSError, ValueError, sqlite3.Error):
                pass
            finally:
                with self.lock:
                    self.worker = None
                self.events.put(None)
            self.stop.wait(1)

    def close(self):
        self.stop.set()
        with self.lock:
            if self.worker is not None and self.worker.poll() is None:
                self.worker.terminate()


def dock_boxes(game, work, dpi, line_height=0):
    """Fit the window and its companion into the monitor's work area."""
    x, y, width, height = game
    left, top, right, bottom = work
    scale = dpi / 96
    bar = max(round(58 * scale), 2 * line_height + round(14 * scale))
    width_available = right - left
    preferred = min(round(300 * scale), width_available // 5)
    minimum = min(round(235 * scale), width_available // 6)
    rail = min(preferred, max(minimum, (width_available - width) // 3))
    min_x, min_y = left + rail * 2, top + bar
    width = min(width, width_available - rail * 3)
    height = min(height, bottom - min_y)
    x = max(min_x, min(x, right - width - rail))
    y = max(min_y, min(y, bottom - height))
    fit = (x, y, width, height)
    strip = (x, y - bar, width, bar)
    events = (x - rail * 2, y, rail, height)
    commentary = (x - rail, y, rail, height)
    overview = (x + width, y, rail, height)
    return fit, (strip, events, commentary, overview)


class ActionLine:
    def __init__(self, parent, font):
        self.text = tk.Text(parent, height=1, width=1, wrap="none", borderwidth=0,
                            highlightthickness=0, state="disabled", bg=BG, fg=TEXT,
                            font=font, padx=0, pady=0)
        self.text.pack(fill="x", expand=True)
        self.value = None
        self.written = ""
        self.tail = ""
        self.pending = None

    def show(self, value, animate=False, tail=""):
        if (value, tail) == (self.value, self.tail):
            return
        if self.pending is not None:
            self.text.after_cancel(self.pending)
            self.pending = None
        self.value, self.tail = value, tail
        prefix = commonprefix((self.written, value)) if animate else value
        self.text.configure(state="normal")
        self.text.replace("1.0", "end", prefix + tail)
        self.text.configure(state="disabled")
        self.written = prefix
        if self.written != self.value:
            self.type_character()

    def type_character(self):
        character = self.value[len(self.written)]
        self.text.configure(state="normal")
        self.text.insert(f"1.0 + {len(self.written.encode('utf-16-le')) // 2} chars", character)
        self.text.configure(state="disabled")
        self.written += character
        self.pending = (self.text.after(TYPE_INTERVAL_MS, self.type_character)
                        if self.written != self.value else None)


class ChronicleFeed:
    def __init__(self, parent, title, font):
        tk.Label(parent, text=title, bg=BG, fg=ACCENT, anchor="w", font=font).pack(fill="x", padx=10, pady=(7, 5))
        self.canvas = tk.Canvas(parent, bg=BG, borderwidth=0, highlightthickness=0, takefocus=False)
        self.canvas.pack(fill="both", expand=True)
        self.font = font
        self.campaign = None
        self.entries = ()
        self.empty = ""
        self.offset = 0.0
        self.positions = {}
        self.started = 0.0
        self.last_frame = 0.0
        self.prefix = 0
        self.written = ""
        self.pending = None
        self.initial = True
        self.canvas.bind("<Configure>", self.draw)

    def show(self, campaign, entries, empty):
        entries = tuple(entries)
        if (campaign, entries, empty) == (self.campaign, self.entries, self.empty):
            return
        if campaign != self.campaign:
            self.offset = 0.0
            self.positions.clear()
            self.initial = True
        latest = entries[-1] if entries else None
        same_entry = latest and self.entries and latest[0] == self.entries[-1][0]
        self.prefix = len(commonprefix((self.written, latest[2]))) if same_entry else 0
        self.campaign, self.entries, self.empty = campaign, entries, empty
        self.started = time.monotonic()
        self.draw()

    def draw(self, event=None):
        if self.pending is not None:
            self.canvas.after_cancel(self.pending)
            self.pending = None
        width, height = self.canvas.winfo_width(), self.canvas.winfo_height()
        if width < 24 or height < self.font.metrics("linespace"):
            return
        now = time.monotonic()
        seconds = now - self.started
        latest = self.entries[-1][2] if self.entries else ""
        count = len(latest) if self.initial else self.prefix + int(seconds * 1000 / TYPE_INTERVAL_MS)
        self.written = latest[:max(0, count)]
        self.canvas.delete("all")
        positions = {}
        y = 3
        line = self.font.metrics("linespace")
        if not self.entries and self.empty:
            self.canvas.create_text(10, y, width=width - 20, text=self.empty, anchor="nw", font=self.font, fill=MUTED)
        for index, (key, heading, body) in enumerate(self.entries):
            positions[key] = y
            newest = index == len(self.entries) - 1
            drift = max(0, round(16 * (1 - seconds / 0.7))) if newest and not self.initial else 0
            title_y = y + drift
            if heading:
                self.canvas.create_text(10, title_y, anchor="nw", text=heading, font=self.font, fill=MUTED, tags="entry")
            item = self.canvas.create_text(10, title_y + (line if heading else 0), width=width - 20,
                                           text=self.written if newest else body, anchor="nw", font=self.font,
                                           fill=TEXT, tags="entry")
            y = self.canvas.bbox(item)[3] - drift + line // 2
        if self.positions and next(iter(positions), None) != next(iter(self.positions)):
            for key, position in positions.items():
                if key in self.positions:
                    self.offset += position - self.positions[key]
                    break
        self.positions = positions
        target = max(0, y + 5 - height)
        if self.initial:
            self.offset = target
            self.prefix = len(latest)
            self.started = now - 0.7
            seconds = 0.7
            self.initial = False
        else:
            step = FEED_SPEED * min(0.1, max(0.016, now - self.last_frame))
            self.offset += max(-step, min(step, target - self.offset))
        self.last_frame = now
        self.canvas.move("entry", 0, -round(self.offset))
        if self.entries and (count < len(latest) or seconds < 0.7 or abs(target - self.offset) > 0.5):
            self.pending = self.canvas.after(TYPE_INTERVAL_MS, self.draw)


class KingdomOverview:
    def __init__(self, parent, font):
        self.canvas = tk.Canvas(parent, bg=BG, borderwidth=0, highlightthickness=0)
        self.canvas.pack(fill="both", expand=True)
        self.font = font
        self.state = None
        self.message = ""
        self.rendered = None
        self.canvas.bind("<Configure>", self.draw)

    def show(self, state, message):
        self.state, self.message = state, message
        self.draw()

    def fit(self, value, width):
        return fit_text(value, width, self.font.measure)

    def draw(self, event=None):
        width, height = self.canvas.winfo_width() - 20, self.canvas.winfo_height() - 14
        line_height = self.font.metrics("linespace")
        if width <= 0 or height < line_height:
            return
        rows = overview_rows(self.state, height // line_height) if self.state else [(self.message, "", False)]
        key = (width, height, tuple(self.font.actual().items()), rows)
        if key == self.rendered:
            return
        self.rendered = key
        self.canvas.delete("all")
        # Leave room for names that need another line before spacing the sections.
        spare = height - len(rows) * line_height
        extra_names = min(spare // line_height, sum(
            bool(left and self.font.measure(left + (" " + right if right else "")) > width)
            for left, right, _ in rows))
        gaps = sum(heading for _, _, heading in rows[1:])
        gap = min(10, (spare - extra_names * line_height) // max(1, gaps))
        y = 7
        for index, (left, right, heading) in enumerate(rows):
            if heading and index:
                y += gap
            if right and left and extra_names and self.font.measure(left + " " + right) > width:
                self.canvas.create_text(10, y, text=self.fit(left, width), anchor="nw", font=self.font, fill=MUTED)
                left, y, extra_names = "", y + line_height, extra_names - 1
            if right:
                limit = width - self.font.measure(left + " ") if left else width
                value = self.fit(right, limit)
                self.canvas.create_text(10 + width, y, text=value, anchor="ne", font=self.font, fill=TEXT)
            else:
                value = ""
            if left:
                limit = width - self.font.measure(" " + value) if value else width
                color = ACCENT if heading else MUTED if right else TEXT
                if extra_names and not right and self.font.measure(left) > limit:
                    item = self.canvas.create_text(10, y, width=limit, text=left, anchor="nw", font=self.font, fill=color)
                    extra = max(0, (self.canvas.bbox(item)[3] - y - 1) // line_height)
                    if extra <= extra_names:
                        extra_names -= extra
                        y += extra * line_height
                    else:
                        self.canvas.itemconfigure(item, width=0, text=self.fit(left, limit))
                else:
                    self.canvas.create_text(10, y, text=self.fit(left, limit), anchor="nw", font=self.font, fill=color)
            y += line_height


class Companion:
    def __init__(self, root, chronicle, pid):
        self.root = root
        self.chronicle = chronicle
        self.watch = Watcher(chronicle, pid)
        self.screen = None
        self.view = None
        self.last_refresh = 0
        self.geometry = None
        self.moved_at = 0
        self.fit_attempt = None
        self.shown = False
        self.placed = None
        self.font_info = None
        self.font = tkfont.Font(root=root, family="Consolas", size=-16)
        self.line_height = self.font.metrics("linespace")

        self.strip = self.window("Warsim · Playtime and turns")
        self.events_window = self.window("Warsim · Notable events")
        self.commentary_window = self.window("Warsim · Court commentary")
        self.overview_window = self.window("Warsim · Kingdom overview")
        self.windows = (self.strip, self.events_window, self.commentary_window, self.overview_window)
        self.overview_page = KingdomOverview(self.overview_window, self.font)
        self.events_feed = ChronicleFeed(self.events_window, "Notable events", self.font)
        self.commentary_feed = ChronicleFeed(self.commentary_window, "Court commentary", self.font)
        self.build_strip()
        self.root.after(0, self.tick)

    def window(self, title):
        window = tk.Toplevel(self.root, bg=BG, highlightbackground=RULE, highlightthickness=1)
        window.title(title)
        window.withdraw()
        window.overrideredirect(True)
        window.protocol("WM_DELETE_WINDOW", self.close)
        return window

    def build_strip(self):
        close = tk.Button(self.strip, text="×", command=self.close, bg=BG, fg=TEXT,
                          activebackground=BG, activeforeground=TEXT, borderwidth=0,
                          highlightthickness=0, takefocus=False, font=self.font)
        close.pack(side="left", padx=(10, 4))
        values = tk.Frame(self.strip, bg=BG)
        values.pack(side="right", padx=20, pady=4)
        self.counters = []
        for label in ("Playtime", "Turns"):
            cell = tk.Frame(values, bg=BG)
            cell.pack(side="left", padx=(17, 0))
            tk.Label(cell, text=label, bg=BG, fg=ACCENT, font=self.font, pady=0).pack(anchor="e")
            count = tk.Label(cell, text="—", bg=BG, fg=TEXT, font=self.font, pady=0)
            count.pack(anchor="e")
            self.counters.append(count)
        actions = tk.Frame(self.strip, bg=BG)
        actions.pack(side="left", fill="x", expand=True, padx=(8, 20))
        tk.Label(actions, text="Recent actions", bg=BG, fg=ACCENT, font=self.font, padx=0).pack(side="left", padx=(0, 12))
        self.recent_page = ActionLine(actions, self.font)

    def match_font(self, settings):
        if not settings or settings == self.font_info:
            return
        self.font_info = settings
        height = settings["height"]
        width = settings["width"]
        self.font.configure(family=settings["face"] or "Consolas",
                            weight="bold" if settings["weight"] >= 700 else "normal")
        best = None
        for pixels in range(max(1, height - 10), height + 3):
            self.font.configure(size=-pixels)
            metric = abs(self.font.metrics("linespace") - height)
            if width > 0:
                metric += 2 * abs(self.font.measure("M") - width)
            candidate = (metric, abs(pixels - height), pixels)
            if best is None or candidate < best:
                best = candidate
        self.font.configure(size=-best[2])
        self.line_height = self.font.metrics("linespace")

    def refresh_text(self):
        view = self.view
        elapsed = view["elapsed_seconds"] if view else 0
        hour, remainder = divmod(elapsed, 3600)
        minute, second = divmod(remainder, 60)
        self.counters[0].configure(text=f"{hour:02}:{minute:02}:{second:02}")
        self.counters[1].configure(text=str(view["turns"] if view else 0))
        actions = view["recent_actions"] if view else []
        labels = [" ".join(action["text"].split()).removeprefix("Chose: ") for action in actions]
        labels = [re.sub(r"(\d) gold\b", r"\1g", label, flags=re.I) for label in labels]
        space = self.recent_page.text.winfo_width()
        if labels and space > 1:
            measure = self.font.measure
            separator = "  |  "
            budget = max(0, space - (len(labels) - 1) * measure(separator))
            remaining = len(labels)
            for index in sorted(range(len(labels)), key=lambda i: measure(labels[i])):
                labels[index] = fit_text(labels[index], budget // remaining, measure)
                budget -= measure(labels[index])
                remaining -= 1
            labels = [label for label in labels if label]
            if labels:
                self.recent_page.show(labels[0], animate=True, tail="".join(separator + label for label in labels[1:]))
        elif not labels:
            self.recent_page.show("Waiting for the next action.")
        campaign = view["id"] if view else None
        summaries = [(note["year"], f"Year {note['year']}", note["year_summary"])
                     for note in view["summary_history"]] if view else []
        comments = []
        if view and view["ruler_intro"] and not view["turns"]:
            comments.append(("intro", "At the coronation", view["ruler_intro"]))
        last_year = None
        for note in view["court_feed"] if view else ():
            year = note["year"]
            heading = f"Year {year}" if year != last_year else ""
            if note["decision"]:
                heading = f"{heading} · Decision" if heading else "Decision"
            comments.append((note["observation"], heading, note["text"]))
            last_year = year
        self.events_feed.show(campaign, summaries, "Notable events will appear here.")
        self.commentary_feed.show(campaign, comments, "The ruler's remarks will appear here.")
        text = self.screen["text"] if self.screen else ""
        title_menu = "Start a New Game" in text and "Load a Savegame" in text
        state = self.screen.get("kingdom_overview") if self.screen and not title_menu else None
        self.overview_page.show(state, "Waiting for kingdom state." if view else "Start or load a campaign.")

    def show(self, boxes, game):
        if not self.shown:
            for window in self.windows:
                window.deiconify()
                window.update_idletasks()
                hwnd = get_ancestor(window.winfo_id(), 2)
                # Tool windows stay off the taskbar and can display without stealing focus.
                set_style(hwnd, -20, get_style(hwnd, -20) | 0x08000080)
            self.shown = True
        handles = [get_ancestor(window.winfo_id(), 2) for window in self.windows]
        if not all(handles):
            return
        foreground = get_foreground()
        top = foreground == game or foreground in handles
        placement = (boxes, top)
        if self.placed == placement:
            return
        for hwnd, bounds in zip(handles, boxes):
            position(hwnd, -1 if top else -2, *bounds, 0x0010 | 0x0040)  # NOACTIVATE | SHOWWINDOW
        self.placed = placement

    def hide(self):
        if self.shown:
            for window in self.windows:
                window.withdraw()
            self.shown = False
            self.placed = None

    def layout(self):
        hwnd = self.screen["hwnd"] if self.screen else None
        if not hwnd or not is_window(hwnd) or not is_visible(hwnd) or is_minimized(hwnd) or is_maximized(hwnd):
            self.hide()
            return
        rect = W.RECT()
        monitor = MonitorInfo(size=C.sizeof(MonitorInfo))
        if not get_rect(hwnd, C.byref(rect)) or not monitor_info(nearest_monitor(hwnd, 2), C.byref(monitor)):
            self.hide()
            return
        # Windows includes invisible resize borders in GetWindowRect.
        visible = W.RECT()
        if get_frame(hwnd, 9, C.byref(visible), C.sizeof(visible)) != 0:
            visible = rect
        raw_box = (rect.left, rect.top, rect.right - rect.left, rect.bottom - rect.top)
        game = (visible.left, visible.top, visible.right - visible.left, visible.bottom - visible.top)
        work = (monitor.work.left, monitor.work.top, monitor.work.right, monitor.work.bottom)
        geometry = (hwnd, game, work)
        now = time.monotonic()
        if geometry != self.geometry:
            self.geometry, self.moved_at = geometry, now
        fit, boxes = dock_boxes(game, work, window_dpi(hwnd) or 96, self.line_height)
        if fit != game:
            self.hide()
            if now - self.moved_at >= 0.4 and self.fit_attempt != geometry:
                self.fit_attempt = geometry
                # Fit at the end of a move so the user can drag freely between monitors.
                target = tuple(raw + wanted - actual for raw, wanted, actual in zip(raw_box, fit, game))
                position(hwnd, None, *target, 0x0010 | 0x0004)  # NOACTIVATE | NOZORDER
            return
        self.fit_attempt = None
        self.show(boxes, hwnd)

    def tick(self):
        try:
            while True:
                screen = self.watch.events.get_nowait()
                self.screen = screen
        except Empty:
            pass
        if self.screen:
            self.match_font(self.screen.get("font"))
        now = time.monotonic()
        if now - self.last_refresh > 0.5:
            self.last_refresh = now
            self.view = (self.chronicle.view(self.screen["pid"], self.screen["process_started"], panels=True)
                         if self.screen else None)
            self.refresh_text()
        self.layout()
        self.root.after(50, self.tick)

    def close(self):
        self.watch.close()
        self.root.destroy()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pid", type=int, help="select a Warsim process")
    parser.add_argument("--data", type=Path, default=DEFAULT_DATA, help="companion database path")
    args = parser.parse_args()
    # Include the database path so a separate test instance can run independently.
    suffix = hashlib.sha256(str(args.data.resolve()).casefold().encode()).hexdigest()[:20]
    mutex = create_mutex(None, False, "Local\\WarsimCompanion-" + suffix)
    if not mutex or C.get_last_error() == 183:
        if mutex:
            close_handle(mutex)
        return
    try:
        enable_dpi(C.c_void_p(-4))  # PER_MONITOR_AWARE_V2
        root = tk.Tk()
        root.withdraw()
        app = Companion(root, Chronicle(args.data), args.pid)
        try:
            root.mainloop()
        finally:
            app.watch.close()
    finally:
        close_handle(mutex)


if __name__ == "__main__":
    main()
