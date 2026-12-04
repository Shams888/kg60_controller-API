#!/usr/bin/env python3
"""What the KG60 boards actually saw and were told, decoded from a run log.

The run log carries every Modbus frame at DEBUG (`pymodbus ... Processing:`),
so the real level of every gantry answer and every vision box switch can be
rebuilt read by read, with the names run.yaml uses. That is what shows an
answer the software never believed: one seen on a single read, which
`input_debounce_s` drops without a log line. It is also the proof, when the
gantry says a request never came, that the board took the write and that
nothing took it back.

Each board keeps its own transaction-id sequence. A coil write names its board
by the coil (PLC: the gantry requests, vision box: air shower, cover, plate); a
read joins the sequence it continues. Dout5 is wired on both boards since the
2026-10-18 rewire, so a Dout5 write also joins the sequence it continues. The
two counters cross every ~11 hours, and where both continue equally the read
goes to the board whose last value it matches. A sequence that starts after a
reconnect joins its board at the first coil it writes.

Read-only.

    # table of every signal both ways for a window, with the sequence steps and
    # operator commands merged in; a run folder picks the log files itself
    python scripts/kg60_signal_timeline.py /data/logs/runs/20261028_161838_r2 \\
        --from "2026-10-29 02:14:00" --to "2026-10-29 02:28:00" --steps

    # gantry board only, saved for Excel
    python scripts/kg60_signal_timeline.py RUN_DIR --from ... --to ... --plc-only --csv out.csv

    # one log file, time of day only
    python scripts/kg60_signal_timeline.py LOG --from 00:41:40 --to 00:48:00 --steps

    # how many reads each gantry answer lasted, over a whole run
    python scripts/kg60_signal_timeline.py --scan /data/logs/runs/20261008_124044_r4
"""

from __future__ import annotations

import argparse
import csv
import glob
import json
import os
import re
import sys
from collections import Counter
from datetime import datetime, timedelta

FRAME = re.compile(r"^(\S+ \S+) .*Processing: ((?:0x[0-9a-f]+ ?)+)")

#: Input bit -> state name. Inputs are active-low on both boards.
PLC_INPUTS = {
    0: "gantry_ready",
    1: "gantry_input_product_completed",
    2: "gantry_remove_product_completed",
    3: "gantry_2nd_stage_arrived",
}
VISION_INPUTS = {
    0: "bottom_plate_is_lowered",
    1: "bottom_plate_is_raised",
    2: "top_cover_is_closed",
    3: "top_cover_is_opened",
    5: "product_is_cleared",  # `gantry_is_cleared` before 2026-10-06
}
#: The gantry answers whose length matters: each releases a held request.
ANSWERS = ("gantry_input_product_completed", "gantry_2nd_stage_arrived",
           "gantry_remove_product_completed")
PLC_COILS = {7: "gantry_input_product_request", 6: "gantry_vision_first_stage_completed",
             5: "gantry_product_remove_request", 2: "product_is_ng"}
#: Vision box coil -> (name when written False, name when written True).
VISION_COILS = {3: ("air_shower_off", "air_shower_on"),
                4: ("top_cover_opening", "top_cover_closing"),
                5: ("bottom_plate_raising", "bottom_plate_lowering")}
#: Before the 2026-10-18 rewire the cover was on Dout3 and the plate on Dout4.
VISION_COILS_BEFORE_REWIRE = {3: ("top_cover_opening", "top_cover_closing"),
                              4: ("bottom_plate_raising", "bottom_plate_lowering")}
REWIRED_ON = "2026-10-18"
SHARED_COILS = PLC_COILS.keys() & VISION_COILS.keys()

STEP_WORDS = ("Sequence start name=cycle", "Waiting for", "Still waiting", "released:",
              "Captured product", "Part verdict", "Cycle done", "Reconnected", "is down",
              "Issue new", "Issue resolved", "could not release")

#: Seconds read before --from, so the boards are told apart, the level of every
#: input is known by the time the window opens, and a request turned ON long
#: before it (a stall can last an hour) is still seen going ON.
LOOKBACK_S = 3600


class Stream:
    """One board's frames: a run of consecutive transaction ids."""

    def __init__(self, tid: int, board: str = "?") -> None:
        self.last = tid
        self.board = board
        self.value: int | None = None
        self.reads: list[tuple[str, int]] = []
        self.writes: list[tuple[str, int, bool]] = []


def _gap(stream: Stream, tid: int) -> int | None:
    gap = (tid - stream.last) % 65536
    return gap if 1 <= gap <= 400 else None


def _vision_coils(stamp: str) -> dict[int, tuple[str, str]]:
    return VISION_COILS if stamp[:10] >= REWIRED_ON else VISION_COILS_BEFORE_REWIRE


def _in_window(stamp: str, start: str | None, end: str | None) -> bool:
    key = stamp if start and " " in start else stamp[11:]
    return not ((start and key < start) or (end and key >= end))


def read_frames(paths: list[str], start: str | None, end: str | None) -> list[Stream]:
    boards: dict[str, Stream] = {}
    loose: list[Stream] = []           # started after a reconnect, board not known yet
    for path in paths:
        with open(path, errors="replace") as handle:
            for line in handle:
                if "Processing:" not in line:
                    continue
                match = FRAME.match(line)
                if not match:
                    continue
                stamp = match.group(1)
                if not _in_window(stamp, start, end):
                    continue
                data = [int(x, 16) for x in match.group(2).split()]
                if len(data) < 8:
                    continue
                tid, code = data[0] << 8 | data[1], data[7]
                if code == 5 and len(data) >= 12:
                    coil = data[8] << 8 | data[9]
                    if coil in SHARED_COILS and stamp[:10] >= REWIRED_ON:
                        # Dout5 is on both boards: the sequence it continues says which.
                        board = next((name for name, s in boards.items()
                                      if _gap(s, tid) is not None), None)
                        if board is None:
                            continue
                    elif coil in PLC_COILS:
                        board = "PLC"
                    elif coil in _vision_coils(stamp):
                        board = "VBOX"
                    else:
                        continue
                    stream = boards.setdefault(board, Stream(tid, board))
                    if _gap(stream, tid) is None:
                        # A reconnect: adopt the loose sequence this write continues.
                        for other in loose:
                            if _gap(other, tid) is not None:
                                stream.reads.extend(other.reads)
                                stream.value = other.value
                                loose.remove(other)
                                break
                    stream.last = tid
                    stream.writes.append((stamp, coil, (data[10] << 8 | data[11]) == 0xFF00))
                elif code == 4 and len(data) >= 11:
                    value = data[9] << 8 | data[10]
                    candidates = [(g, s.value != value, s) for s in [*boards.values(), *loose]
                                  if (g := _gap(s, tid)) is not None]
                    if candidates:
                        stream = min(candidates, key=lambda c: (c[0], c[1]))[2]
                    else:
                        stream = Stream(tid)
                        loose.append(stream)
                    stream.last, stream.value = tid, value
                    stream.reads.append((stamp, value))
    for stream in boards.values():
        stream.reads.sort()
    return [*boards.values(), *loose]


def episodes(stream: Stream, names: dict[int, str]):
    """(name, first read, reads ON, off at, edge-of-connection) per ON stretch."""
    out = []
    for bit, name in names.items():
        on_at, count = None, 0
        for index, (stamp, value) in enumerate(stream.reads):
            active = not (value >> bit) & 1
            if active:
                if on_at is None:
                    on_at, count, first_index = stamp, 0, index
                count += 1
            elif on_at is not None:
                out.append((name, on_at, count, stamp, first_index == 0))
                on_at = None
        if on_at is not None:
            out.append((name, on_at, count, None, True))
    return out


def _when(stamp: str) -> datetime:
    return datetime.strptime(stamp[:23], "%Y-%m-%d %H:%M:%S.%f")


def _shift(bound: str, seconds: int) -> str:
    """`bound` moved back by `seconds`, in the same form it was given."""
    if " " in bound:
        return (datetime.strptime(bound[:19], "%Y-%m-%d %H:%M:%S")
                - timedelta(seconds=seconds)).strftime("%Y-%m-%d %H:%M:%S")
    moved = datetime.strptime(bound[:8], "%H:%M:%S") - timedelta(seconds=seconds)
    return "00:00:00" if moved.day != 1 else moved.strftime("%H:%M:%S")


def _pick_logs(run_dir: str, start: str, end: str) -> list[str]:
    """The main*.log files of a run folder whose lines can fall in the window."""
    if " " not in start or " " not in end:
        raise SystemExit("a run folder needs dates: --from 'YYYY-MM-DD HH:MM:SS'")
    picked = []
    paths = sorted(glob.glob(os.path.join(run_dir, "main.20*.log")))
    paths += [p for p in [os.path.join(run_dir, "main.log")] if os.path.exists(p)]
    for path in paths:
        with open(path, errors="replace") as handle:
            first = handle.readline()[:19]
        last = datetime.fromtimestamp(os.path.getmtime(path)).strftime("%Y-%m-%d %H:%M:%S")
        if first <= end and last >= start:
            picked.append(path)
    return picked


def _signal_rows(stream: Stream, start: str | None) -> list[tuple]:
    """One row per change of every input, with how long the previous level lasted."""
    board = stream.board
    names = PLC_INPUTS if board == "PLC" else VISION_INPUTS if board == "VBOX" else {}
    who = "gantry -> vision" if board == "PLC" else "box sensor"
    rows = []
    first = stream.reads[0][0] if stream.reads else ""
    for bit, name in names.items():
        level = since = None
        reads = 0
        opened = changed = False
        for stamp, value in stream.reads:
            active = not (value >> bit) & 1
            if active != level:
                if level is not None and opened:
                    lasted = (_when(stamp) - _when(since)).total_seconds()
                    note = f"was {'ON' if level else 'OFF'} {lasted:.1f} s ({reads} reads)"
                    if level and name in ANSWERS and reads == 1:
                        note += "  <-- 1 read only: debounce drops it"
                    rows.append((stamp, board, who, name, "ON" if active else "OFF", note))
                changed = level is not None
                level, since, reads = active, stamp, 0
            reads += 1
            if not opened and _in_window(stamp, start, None):
                opened = True
                if changed:
                    held = f"since {since[11:]}"
                elif first < stamp:
                    held = f"unchanged since {first[11:]} or earlier"
                else:
                    held = ""
                rows.append((stamp, board, who, name, "ON" if active else "OFF",
                             f"level at window start {held}".strip()))
    return rows


def _full(bound: str, day: str) -> str:
    """A --from/--to bound as a full log stamp."""
    return f"{bound[:19]}.000" if " " in bound else f"{day} {bound[:8]}.000"


def _request_rows(stream: Stream, start: str | None, end: str | None,
                  opens: str | None, closes: str | None) -> tuple[list[tuple], list[tuple]]:
    """Our requests to the gantry as LEVELS: when each went ON, how long it stayed ON.

    A request is a held line (`pulse_s: none` in config/kg60_plc.yaml): one ON
    write, then nothing, until the gantry's answer brings it OFF. The board keeps
    a coil where it was last written, so the time between the two confirmed
    writes is the time the line was ON. An ON written again in between is
    counted, not hidden. Returns the table rows and one summary entry per ON.
    """
    who = "vision -> gantry"
    rows: list[tuple] = []
    held: list[tuple] = []
    on_since: dict[int, str] = {}
    rewrites: Counter = Counter()
    opened = False

    def window_opens() -> None:
        for coil, since in on_since.items():
            rows.append((opens, "PLC", who, PLC_COILS.get(coil, str(coil)), "ON",
                         f"Dout{coil} already ON at window start, held since {since[11:]}"))

    for stamp, coil, value in sorted(stream.writes):
        name = PLC_COILS.get(coil, str(coil))
        inside = _in_window(stamp, start, end)
        if inside and not opened:
            opened = True
            window_opens()
        since = on_since.get(coil)
        if value and since is None:
            on_since[coil] = stamp
            rewrites[coil] = 0
            note = f"Dout{coil} board confirmed; turned ON and HELD as a level, not a pulse"
        elif value:
            rewrites[coil] += 1
            note = f"Dout{coil} written ON again; already ON since {since[11:]}, never went OFF"
        elif since is not None:
            lasted = (_when(stamp) - _when(since)).total_seconds()
            note = f"Dout{coil} board confirmed; was ON {lasted:.1f} s without a break since {since[11:]}"
            if inside:
                held.append((name, coil, since, stamp, lasted, _between(rewrites[coil])))
            del on_since[coil]
        else:
            note = f"Dout{coil} board confirmed; no ON write for it in the logs read"
        if inside:
            rows.append((stamp, "PLC", who, name, "ON" if value else "OFF", note))
    if not opened and opens:
        window_opens()
    if closes:
        for coil, since in on_since.items():
            lasted = (_when(closes) - _when(since)).total_seconds()
            name = PLC_COILS.get(coil, str(coil))
            rows.append((closes, "PLC", who, name, "ON",
                         f"Dout{coil} still ON at window end, held {lasted:.1f} s so far"))
            held.append((name, coil, since, None, lasted, _between(rewrites[coil])))
    return rows, held


def _between(rewrites: int) -> str:
    return "none: one ON, one OFF" if not rewrites else f"{rewrites} more ON write(s), no OFF"


def _command_rows(run_dir: str, start: str | None, end: str | None, day: str | None) -> list[tuple]:
    """Operator commands from control_commands.jsonl; the GUI's state reads are left out."""
    path = os.path.join(run_dir, "control_commands.jsonl")
    if not os.path.exists(path):
        return []
    rows = []
    with open(path, errors="replace") as handle:
        for line in handle:
            if '"action": "read"' in line:
                continue
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            stamp = str(entry.get("at", "")).replace("T", " ")
            if len(stamp) < 19 or (day and stamp[:10] != day) or not _in_window(stamp, start, end):
                continue
            user = (entry.get("payload") or {}).get("user", "-")
            rows.append((stamp, "-", "operator", str(entry.get("command")),
                         "ok" if entry.get("accepted") else "refused",
                         f"user={user} {entry.get('state_before')} -> {entry.get('state_after')}"))
    return rows


def timeline(args: argparse.Namespace) -> None:
    early = _shift(args.start, LOOKBACK_S) if args.start else None
    logs: list[str] = []
    for path in args.log:
        logs += _pick_logs(path, early, args.end) if os.path.isdir(path) else [path]
    if not logs:
        raise SystemExit("no log file covers that window")
    streams = read_frames(logs, early, args.end)
    day = next((s.reads[0][0][:10] for s in streams if s.reads), "")
    opens = _full(args.start, day) if args.start else None
    closes = _full(args.end, day) if args.end else max(
        (s.reads[-1][0] for s in streams if s.reads), default=None)
    rows: list[tuple] = []
    held_summary: list[tuple] = []
    for stream in streams:
        board = stream.board
        if args.plc_only and board != "PLC":
            continue
        rows += _signal_rows(stream, args.start)
        if board == "PLC":
            found_rows, found_held = _request_rows(stream, args.start, args.end, opens, closes)
            rows += found_rows
            held_summary += found_held
        for stamp, coil, value in stream.writes:
            if board != "VBOX" or not _in_window(stamp, args.start, args.end):
                continue
            name = _vision_coils(stamp).get(coil, (str(coil), str(coil)))[value]
            rows.append((stamp, board, "vision -> box", name,
                         "ON" if value else "OFF", f"Dout{coil}, board confirmed"))
    if args.steps:
        for log in logs:
            with open(log, errors="replace") as handle:
                for line in handle:
                    if "| DEBUG" in line or not any(word in line for word in STEP_WORDS):
                        continue
                    stamp = line[:23]
                    if not _in_window(stamp, args.start, args.end):
                        continue
                    text = line.rsplit(" | ", 1)[-1].strip()
                    rows.append((stamp, "-", "log", text[:150], "", ""))
        only_day = None if args.start and " " in args.start else day
        rows += _command_rows(os.path.dirname(os.path.abspath(logs[0])),
                              args.start, args.end, only_day)
    rows.sort(key=lambda row: row[0])
    header = ("time", "board", "from", "signal", "value", "note")
    if args.csv:
        with open(args.csv, "w", newline="") as handle:
            writer = csv.writer(handle)
            writer.writerow(header)
            writer.writerows(rows)
        print(f"{len(rows)} rows -> {args.csv}")
        return
    print(f"{'TIME':<12}  {'BOARD':<5}  {'FROM':<16}  {'SIGNAL':<36}  {'VALUE':<5}  NOTE")
    print("-" * 110)
    for stamp, board, who, signal, value, note in rows:
        if who == "log":
            print(f"{stamp[11:]:<12}  {'':<5}  {'log':<16}  {signal}")
        else:
            print(f"{stamp[11:]:<12}  {board:<5}  {who:<16}  {signal:<36}  {value:<5}  {note}")
    if held_summary:
        print()
        print("REQUESTS WE SENT TO THE GANTRY: each is one continuous level, not a pulse")
        print(f"{'SIGNAL':<38}  {'PIN':<5}  {'ON AT':<12}  {'OFF AT':<12}  {'HELD ON':>9}  WRITES IN BETWEEN")
        print("-" * 110)
        for signal, coil, on_at, off_at, held, between in sorted(held_summary, key=lambda h: h[2]):
            off_text = off_at[11:] if off_at else "still ON"
            print(f"{signal:<38}  Dout{coil:<1}  {on_at[11:]:<12}  {off_text:<12}"
                  f"  {held:>7.1f} s  {between}")


def scan(args: argparse.Namespace) -> None:
    paths = sorted(glob.glob(os.path.join(args.scan, "main.20*.log")))
    paths += [p for p in [os.path.join(args.scan, "main.log")] if os.path.exists(p)]
    streams = read_frames(paths, None, None)
    found = []
    counts = {name: Counter() for name in ANSWERS}
    for stream in streams:
        if stream.board != "PLC":
            continue
        for name, on_at, count, off_at, edge in episodes(stream, PLC_INPUTS):
            if name in ANSWERS and not edge:
                counts[name][min(count, 6)] += 1
                if count == 1:
                    found.append((on_at, name))
    for name, counter in counts.items():
        print(f"{name}: reads ON -> answers {dict(sorted(counter.items()))}  (6 = 6 or more)")
    print("answers seen on 1 read only:" if found else "no answer was seen on 1 read only")
    for on_at, name in sorted(found):
        print(f"  {on_at}  {name}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("log", nargs="*", help="main*.log files, or a run folder (needs dates)")
    parser.add_argument("--from", dest="start", help="HH:MM:SS or 'YYYY-MM-DD HH:MM:SS'")
    parser.add_argument("--to", dest="end", help="HH:MM:SS or 'YYYY-MM-DD HH:MM:SS'")
    parser.add_argument("--steps", action="store_true",
                        help="merge the sequence log lines and operator commands in")
    parser.add_argument("--plc-only", action="store_true", help="gantry board only, no vision box")
    parser.add_argument("--csv", metavar="FILE", help="write the table as CSV instead of printing it")
    parser.add_argument("--scan", metavar="RUN_DIR", help="count answer lengths over a whole run")
    args = parser.parse_args()
    if args.scan:
        scan(args)
    elif args.log:
        timeline(args)
    else:
        parser.error("give a LOG or run folder with --from/--to, or --scan RUN_DIR")
    return 0


if __name__ == "__main__":
    sys.exit(main())
