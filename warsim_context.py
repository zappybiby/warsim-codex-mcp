"""Identify a settled Warsim screen by unwinding the primary x64 game thread."""

import ctypes as C
from ctypes import wintypes as W
import struct


# Steam 1.3.5 only. The caller validates the executable hash before sampling.
# The kingdom dispatch at RVA 0x1C60B indexes the signed jump table at 0xE9E440.
KINGDOM_CASES = (
    (0x1C61D, "recruitment"), (0x4FF25, "mercenaries"), (0x68EC7, "staff"),
    (0x85FE9, "diplomacy"), (0x12A084, "laws"), (0x13DF14, "upgrades"),
    (0x18911F, "throne_room"), (0x2711E4, "arena"), (0x28EF95, "bank"),
    (0x2A302B, "buildings"), (0x2F0940, "report"), (0x2F374C, "exploration"),
    (0x6EA145, "settings"),
)

# Function extents from the executable's x64 unwind table.
ROUTINES = (
    (0x81438A, 0x898233, "battle", "simulation"),
    (0x898456, 0x8A4902, "battle", "damage"),
    (0x8A4902, 0x8A6D29, "battle", "preparation"),
    (0x8AA06D, 0x8BC89A, "battle", "battle"),
    (0x8BC89A, 0x8BDC68, "battle", "last_battle"),
    (0x8E8FAB, 0x8F7835, "battle", "event"),
    (0xA1946D, 0xA2F475, "battle", "orders"),
    (0xA2F4D8, 0xA3A0C2, "battle", "enemy_orders"),
    (0x7DC44E, 0x7E4978, "battle", "raid"),
    (0x7E4978, 0x806F74, "battle", "invasion"),
    (0x806F74, 0x80D37E, "battle", "skirmish"),
    (0x8BDC68, 0x8BE30B, "battle", "enemy_skirmish"),
    (0x90809D, 0x91AAF3, "exploration", "random_event"),
    (0xAC9695, 0xAD0D4B, "exploration", "city_event"),
    (0xBAD539, 0xBB9873, "report", "annual_report_handler"),
    (0xBDC3F8, 0xBE10FE, "report", "troop_count"),
    (0xB369E9, 0xB3BB40, "report", "faction_rankings"),
    (0x92C88A, 0xA0C7E3, "turn", "year_resolution"),
    (0x7B6FC0, 0x7C467B, "arena", "fight"),
    (0xCC4B91, 0xCC775C, "arena", "custom_fight"),
)

# Return addresses after the input call, including system("pause") on report pages.
INPUT_SITES = {
    0x1C5B9: ("kingdom", "menu"), 0x2F0DA1: ("report", "kingdom_reports"),
    0x13D59: ("report", "annual_report_menu"), 0x2F3B7B: ("exploration", "region_select"),
    0x2F40A7: ("exploration", "lands_beyond"), 0x8889BB: ("report", "battle_report_menu"),
    0x889130: ("report", "battle_summary"), 0x88978D: ("report", "battle_summary"),
    0x2F95B2: ("exploration", "near_north"),
    0xBAECEB: ("report", "annual"), 0xBB055A: ("report", "annual"),
    0xBB9858: ("report", "annual"), 0x81722B: ("battle", "troop_assignment"),
    0x8292F2: ("battle", "launch"),
}


def classify_frame(rva):
    if rva in INPUT_SITES:
        return INPUT_SITES[rva]
    for low, high, family, stage in ROUTINES:
        if low <= rva < high:
            return family, stage
    for index, (low, family) in enumerate(KINGDOM_CASES):
        high = KINGDOM_CASES[index + 1][0] if index + 1 < len(KINGDOM_CASES) else 0x6ECFD9
        if low <= rva < high:
            return family, "kingdom_branch"
    return None


class ThreadEntry(C.Structure):
    _fields_ = [
        ("exit_status", W.DWORD), ("teb", C.c_void_p), ("pid", W.DWORD), ("tid", W.DWORD),
        ("affinity", C.c_size_t), ("priority", C.c_int), ("base_priority", C.c_int),
        ("syscall_argument", C.c_void_p), ("syscall", W.WORD), ("times", W.FILETIME * 4),
        ("start", C.c_void_p), ("capture_time", W.FILETIME), ("flags", W.DWORD),
        ("suspend_count", W.WORD), ("context_size", W.WORD), ("context", C.c_void_p),
    ]


class Address(C.Structure):
    _fields_ = [("offset", C.c_uint64), ("segment", W.WORD), ("mode", W.DWORD)]


class StackFrame(C.Structure):
    # StackWalk64 owns the remainder of STACKFRAME64, including SDK-specific KDHELP64.
    _fields_ = [(key, Address) for key in ("pc", "ret", "frame", "stack", "backing")] + [
        ("unwind_data", C.c_byte * 512)]


def sample_context(process, base):
    """Run once for a settled reply in the single-threaded console worker."""
    from warsim import bind, close_handle, kernel

    ptr = C.c_void_p
    if C.sizeof(ptr) != 8:
        return None
    snapshot, marker = ptr(), ptr()
    capture = bind(kernel, "PssCaptureSnapshot", W.DWORD, ptr, W.DWORD, W.DWORD, C.POINTER(ptr))
    free = bind(kernel, "PssFreeSnapshot", W.DWORD, ptr, ptr)
    create_marker = bind(kernel, "PssWalkMarkerCreate", W.DWORD, ptr, C.POINTER(ptr))
    free_marker = bind(kernel, "PssWalkMarkerFree", W.DWORD, ptr)
    walk = bind(kernel, "PssWalkSnapshot", W.DWORD, ptr, W.DWORD, ptr, ptr, W.DWORD)
    open_thread = bind(kernel, "OpenThread", ptr, W.DWORD, W.BOOL, W.DWORD)
    dbg = C.WinDLL("dbghelp")
    initialize = bind(dbg, "SymInitializeW", W.BOOL, ptr, W.LPCWSTR, W.BOOL)
    cleanup = bind(dbg, "SymCleanup", W.BOOL, ptr)
    step = bind(dbg, "StackWalk64", W.BOOL, W.DWORD, *([ptr] * 8))

    # PSS_CAPTURE_THREADS | PSS_CAPTURE_THREAD_CONTEXT, AMD64 control and integer registers.
    if capture(process, 0x180, 0x100003, C.byref(snapshot)):
        return None
    try:
        if create_marker(None, C.byref(marker)):
            return None
        entry = ThreadEntry()
        while walk(snapshot, 3, marker, C.byref(entry), C.sizeof(entry)) == 0:
            if entry.start != base + 0x1125 or not entry.context or entry.context_size < 256:
                continue
            thread = open_thread(0x0800, False, entry.tid)
            if not thread:
                return None
            try:
                if not initialize(process, ".", True):
                    return None
                try:
                    # DbgHelp modifies its CONTEXT parameter. Keep the PSS record intact.
                    context = C.create_string_buffer(C.string_at(entry.context, entry.context_size))
                    pc, sp, fp = (struct.unpack_from("<Q", context, i)[0] for i in (248, 152, 160))
                    frame = StackFrame(pc=Address(pc, 0, 3), stack=Address(sp, 0, 3), frame=Address(fp, 0, 3))
                    for _ in range(64):
                        if not step(0x8664, process, thread, C.byref(frame), context, None,
                                    dbg.SymFunctionTableAccess64, dbg.SymGetModuleBase64, None):
                            break
                        rva = frame.pc.offset - base
                        if match := classify_frame(rva):
                            family, stage = match
                            return {"family": family, "stage": stage, "source": "game_stack", "rva": hex(rva)}
                finally:
                    cleanup(process)
            finally:
                close_handle(thread)
            break
    finally:
        if marker:
            free_marker(marker)
        free(ptr(-1), snapshot)
    return None
