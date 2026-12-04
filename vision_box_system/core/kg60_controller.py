"""The KG60 digital I/O boards: the only machine link this system has.

The KISAN KG60 [6050] is a Modbus/TCP remote I/O block — 8 digital outputs, 6
digital inputs. This cell has two of them, on two different subnets, and between
them they are the whole machine interface:

    kg60_vision_box   the box the block is photographed in: the top cover valve,
                      the bottom plate cylinder, and the four limit switches
                      that confirm them.       config/kg60_vision_box.yaml
    kg60_plc          the handshake with the gantry PLC: four request lines out,
                      four acknowledge lines in. No registers, no protocol — one
                      wire per statement.      config/kg60_plc.yaml

Both are this same class, differing only in their config file. `role:` in that
file says which board it is, and every name the run.yaml step lists use is
derived from it, so the two never collide:

    role: kg60_vision_box_controller
      -> init_kg60_vision_box_controller / exit_kg60_vision_box_controller
      -> kg60_vision_box_controller_ready

A service owns BOTH halves of its steps: it runs the `command:` and it answers
the `wait_for:` that follows, from the switch or the acknowledge line that
actually closed. Same arrangement as `core/light_controller.py`, and the reason
there is no PLC client anywhere in this repo any more — there is nothing left
for one to do.

WHAT IS CONFIG AND WHAT IS CODE

Nothing about the rig is in this file. The config says which Dout drives which
mechanism, which Din confirms which state, which command writes what, and — the
part that decides whether two independent controllers actually understand each
other — HOW LONG each signal is asserted and how long an input must hold before
it is believed:

    timing:
      pulse_s: 0.4          # a request line is held this long, then released
      command_gap_s: 0.2    # quiet time before the same output may change again
      settle_s: 0.05        # pause after a write before the step returns
      poll_interval_s: 0.05 # how often the inputs are read
      input_debounce_s: 0.1 # an input must read the same for this long
      travel_s: 2.0         # fallback for a state no input confirms
      ack_timeout_s: 30     # how long a wait_for on this board may take

Every one of those is overridable per command and per input. They are in the
config and not in the code because they are a property of the OTHER side: the
gantry PLC scans on its own cycle, and a pulse shorter than that scan is a
request it never sees.

MODES

`kg60_vision_box:` and `kg60_plc:` in the run.yaml mode block pick the
implementation, per board:

    off     not attached. The board's commands and states have no owner, so any
            step list that uses them fails by name at startup rather than in the
            middle of a part. Only useful for a rig where that board is absent.
    fake    the same commands and the same latched states, no Modbus link:
            motions "arrive" after `travel_s`, acknowledges after `ack_after_s`.
    real    the board at `ip:` in the config.

A state confirmed by a mapped Din is ALWAYS read from the hardware in real
mode — the poll thread mirrors the inputs into the signal bus, so a cover that
stopped half way never latches "is opened" because a timer expired. Only a
state with no input mapped falls back to the `travel_s` timer, and that fallback
is logged as assumed, because "we think it got there" and "the switch says it
got there" are not the same claim. In `fake` mode every state takes the timer
path, mapped or not: there is no switch to read.

READING THE CURRENT STATE

`state()` is the whole picture — link, outputs, inputs, latched signals, error
counts — and is what the dashboard and any operator screen should ask for.
`read_inputs()` / `read_outputs()` go to the hardware for a fresh answer.
"""

from __future__ import annotations

import importlib
import importlib.util
import inspect
import sys
import math
import threading
import time
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Sequence

import yaml

from core.config import enum_values
from core.logging import get_logger
from core.sequence import step_clears
from core.signals import SignalBus

logger = get_logger(component="kg60")

#: The driver: `kg60_controller/kg60_controller.py`, the same class the
#: standalone control panel in that folder uses. Imported by name, with a
#: file-path fallback for a checkout where the folder has been renamed (it has
#: been once already — "kb60" for a KG60).
DRIVER_MODULE = "kg60_controller.kg60_controller"
DRIVER_CLASS = "KG60Controller"
DEFAULT_DRIVER_PATH = "kg60_controller/kg60_controller.py"

#: The board's fixed geometry. The driver carries the same numbers; these are
#: the fallback so `fake` mode can validate a config with no pymodbus present.
NUM_DIN = 6
NUM_DOUT = 8

#: What a config that does not name a role is. One board, the common case.
DEFAULT_ROLE = "kg60_controller"

#: `off` is not the default any more. There is no PLC to fall back to, so a
#: board switched off is a board whose steps have no owner — which is a real
#: choice for a rig that lacks one, and never an accident.
MODE_OFF = "off"
MODE_FAKE = "fake"
MODE_REAL = "real"
OFF_MODES = frozenset({MODE_OFF, "none", "disabled", "", "no", "false"})

#: Accepted top-level keys in the config.
COMMAND_KEYS = ("commands", "kg60_commands", "actions")
OUTPUT_KEYS = ("outputs", "dout", "douts")
INPUT_KEYS = ("inputs", "din", "dins")

#: Defaults for every `timing:` key. Chosen for air cylinders and a PLC on a
#: 10-50 ms scan; the config is where a slower counterpart is accommodated.
DEFAULT_TIMING: dict[str, float] = {
    #: How long an output is held before a pulsed command releases it. Three
    #: shapes, and the far side decides which one it needs:
    #:
    #:   0        a LEVEL write that stays where it was put. Right for a valve,
    #:            wrong for a request line the far side edge-detects.
    #:   > 0      MOMENTARY: drive, hold this long, release. Right for a PLC
    #:            that edge-detects and clears the request itself.
    #:   `hold`   HELD UNTIL ANSWERED: drive, and keep driving until the
    #:            acknowledge this command `clears:` comes back, then release.
    #:            Right for a far side that samples a level rather than an edge,
    #:            or one whose scan is too slow or too irregular to be sure a
    #:            fixed pulse lands. Spelled `hold` / `none` / `null` / `~` in
    #:            the yaml, and held here as infinity - literally "no fixed
    #:            length". `ack_timeout_s` is the backstop: a line is never left
    #:            asserted forever if the answer never comes.
    "pulse_s": 0.0,
    #: Minimum quiet time between two writes to the SAME output. Without it,
    #: "release then re-assert" inside one PLC scan is a pulse the far side
    #: never sees. Applied by waiting, before the write.
    "command_gap_s": 0.0,
    #: Pause after a command's write before the step returns.
    "settle_s": 0.0,
    #: How often the inputs are read in real mode. Every `wait_for` on a state
    #: this board confirms resolves within one of these.
    "poll_interval_s": 0.05,
    #: How long an input must read the same value before the bus believes it.
    #: Contact bounce and a PLC mid-scan both look like a 1-poll blip.
    "input_debounce_s": 0.0,
    #: Fallback for a state that NO input confirms: how long the mechanism
    #: takes, after which the state is latched as assumed.
    "travel_s": 2.0,
    #: How long a `wait_for` on one of this board's states may take, and how
    #: long a request held with `pulse_s: hold` may stay asserted before it is
    #: dropped for being late. Advisory: `SequenceRunner` uses it as the default
    #: step timeout for these signals, and a `timeout_s:` on the step itself
    #: still wins. May be written `none` - see `UNBOUNDED_KEYS` - for a far side
    #: that is allowed to be slow, which is what `config/kg60_plc.yaml` does.
    "ack_timeout_s": 30.0,
    #: After a command clears its own states, how long their inputs are IGNORED
    #: before they may latch again. This is what makes a handshake honest: the
    #: gantry is still holding last cycle's acknowledge high when the next
    #: request goes out, and without a blanking window the poll re-latches it
    #: within one interval and the `wait_for` after the request passes on the
    #: PREVIOUS part. Set it to a little longer than the far side takes to drop
    #: its line. 0 means believe the input immediately, which is right for a
    #: limit switch (a cover that is still open really is still open).
    "clear_hold_s": 0.0,
    #: `fake` mode only: how long an acknowledge input takes to come back after
    #: the request that asks for it. Nothing reads it in real mode.
    "ack_after_s": 0.5,
    #: Real mode: the oldest input reading a `wait_for` may be answered from.
    #: While the board is not answering, a state keeps the value it had when
    #: the link went quiet, and a wait must not pass on THAT — the switch may
    #: have changed in the dark. Older than this, the wait holds until the poll
    #: has read the board again and decides on the fresh value. Above one poll
    #: (plus its retries) so a lost frame is not a pause; a wait whose value is
    #: false is unaffected either way.
    "input_fresh_s": 1.0,
}

#: `pulse_s` when the request is HELD UNTIL ANSWERED rather than pulsed. Not a
#: duration, so it is the one value that is not a number of seconds: infinity
#: reads as "no fixed length" everywhere it is compared, and `math.isinf` is the
#: one test for it.
HOLD_UNTIL_ACK = math.inf

#: What a config may write instead of a number to ask for that. `None` unquoted
#: in yaml parses as the STRING "None" rather than null, which is why the plain
#: word is here beside the real null.
HOLD_WORDS = frozenset(
    {"hold", "none", "null", "~", "until_ack", "until_clear", "inf", "forever", "never"}
)

#: The timing keys that may be written as one of those words instead of a
#: number of seconds. Both mean infinity and infinity means "NO FIXED LENGTH",
#: which reads differently in each:
#:
#:   pulse_s        the line is held until the acknowledge comes back
#:   ack_timeout_s  the acknowledge is waited for however long it takes, and a
#:                  held line is never dropped for being late
#:
#: An unbounded `ack_timeout_s` is what a far side that can stall for minutes
#: asks for: nothing in this module then decides on its own that the other
#: machine has failed. An emergency stop, an operator stop and a board fault all
#: still end the wait - see `SequenceRunner._wait_for` - so "no timeout" is not
#: "no way out".
UNBOUNDED_KEYS = frozenset({"pulse_s", "ack_timeout_s"})

#: Tries ONE input poll gets before it gives up and waits for the next one.
#:
#: Not 1, and not the command budget either. A failed transaction closes the
#: socket, and the retry is what reconnects and reads again — which is how a
#: single lost frame used to recover without anything reaching the operator.
#: Taking that away made every blip surface as a fault. Putting the whole
#: command budget there is the other mistake: seven attempts is 13.5s with
#: every limit switch unreadable. Three costs 1.7s worst case on the shipped
#: timings, bridges the reconnect, and stays well inside the grace before an
#: outage is reported.
DEFAULT_POLL_RETRIES = 3


def _is_hold(value: Any) -> bool:
    """True when a timing key asks for no fixed length rather than a number."""
    if value is None:
        return True
    if isinstance(value, str):
        return value.strip().lower() in HOLD_WORDS
    return isinstance(value, float) and math.isinf(value)


#: Timing keys a single command may override.
COMMAND_TIMING_KEYS = (
    "pulse_s", "command_gap_s", "settle_s", "travel_s", "ack_timeout_s", "clear_hold_s",
)


class KG60Error(RuntimeError):
    """A KG60 command could not be carried out."""


# --------------------------------------------------------------------------- #
# What the config describes
# --------------------------------------------------------------------------- #


@dataclass
class Point:
    """One physical terminal on the board.

    `signal` is the name a `wait_for:` step uses. For an input it is normally
    the entry's own key (`top_cover_is_opened: 0`), because on this machine the
    state IS the switch; outputs have no signal unless the config gives them one.
    """

    name: str
    address: int
    kind: str = "input"
    signal: str = ""
    #: True when the terminal reads LOW while active. Applied ON TOP of the
    #: driver's own `input_active_low`, which is the board-wide wiring
    #: convention; this is one terminal that disagrees with it (an NC switch
    #: among NO ones).
    invert: bool = False
    #: How long this input must hold a value before the bus believes it.
    #: Overrides `timing.input_debounce_s` for this terminal alone.
    debounce_s: float = 0.0
    description: str = ""

    def value(self, raw: bool) -> bool:
        return (not raw) if self.invert else raw


@dataclass
class Command:
    """One run.yaml `command:` this board executes."""

    name: str
    #: Dout address -> level to write. More than one entry is a command that
    #: moves two valves at once, which is why this is a mapping and not a pair.
    writes: dict[int, bool] = field(default_factory=dict)
    #: States this command eventually reaches, and the ones it invalidates the
    #: moment it starts. `clears` is what stops a `wait_for` from returning
    #: instantly on last cycle's latch — see the staleness note in
    #: `core/signals.py`.
    sets: tuple[str, ...] = ()
    clears: tuple[str, ...] = ()
    #: States that must already be true before this command may be sent. Empty
    #: by default: an interlock that nobody configured must never invent one.
    requires: tuple[str, ...] = ()
    #: Other commands of this board whose HELD request this one takes back
    #: down, without waiting for their answer. A command with `releases:`
    #: writes nothing of its own; it is how a run.yaml step (a `watchdog:`'s
    #: `commands:`) stops asking for something. See `KG60Service.release`.
    releases: tuple[str, ...] = ()
    #: Per-command timing, filled in from the file's `timing:` block for
    #: anything this command does not set itself. See `DEFAULT_TIMING`.
    timing: dict[str, float] = field(default_factory=dict)
    description: str = ""

    @property
    def pulse_s(self) -> float:
        return float(self.timing.get("pulse_s", 0.0))

    @property
    def holds_until_ack(self) -> bool:
        """True when this request is driven until answered, not for a fixed time.

        The line goes up and STAYS up; `KG60Service._release_held` drops it once
        every state in `clears` has come back, and `ack_timeout_s` drops it
        anyway if the far side never answers.
        """
        return math.isinf(self.pulse_s)

    @property
    def release_writes(self) -> list[tuple[int, bool]]:
        """The lines to drive when this command comes back down, in order.

        `writes` inverted and REVERSED. A command that drives two lines drives
        them in the order its config file lists them and releases them in the
        opposite one, so a flag written above a request in the file is up
        before that request and still up after it. The far side therefore never
        reads half of a two-line statement — which for the NG discharge is the
        difference between a bad block routed as bad and one routed as good.
        """
        return [(address, not value) for address, value in reversed(list(self.writes.items()))]

    @property
    def travel_s(self) -> float:
        return float(self.timing.get("travel_s", 0.0))

    @property
    def settle_s(self) -> float:
        return float(self.timing.get("settle_s", 0.0))

    @property
    def command_gap_s(self) -> float:
        return float(self.timing.get("command_gap_s", 0.0))

    @property
    def ack_timeout_s(self) -> float:
        return float(self.timing.get("ack_timeout_s", DEFAULT_TIMING["ack_timeout_s"]))

    @property
    def clear_hold_s(self) -> float:
        return float(self.timing.get("clear_hold_s", 0.0))


def _as_bool(value: Any, default: bool = True) -> bool:
    if isinstance(value, str):
        return value.strip().lower() not in ("0", "false", "no", "off", "")
    return bool(default if value is None else value)


def _as_tuple(value: Any) -> tuple[str, ...]:
    if value is None:
        return ()
    if isinstance(value, (str, bytes)):
        return (str(value),)
    return tuple(str(item) for item in value)


def _first_key(config: Mapping[str, Any], keys: Sequence[str]) -> Any:
    for key in keys:
        if config.get(key):
            return config[key]
    return None


def timing_from_config(config: Mapping[str, Any] | None) -> dict[str, float]:
    """The file's `timing:` block, every key filled in from `DEFAULT_TIMING`.

    Also accepts the keys written flat at the top level, which is where
    `poll_interval_s` and `settle_s` used to live, so an older file still reads.
    """
    config = dict(config or {})
    section = dict(config.get("timing") or {})
    timing: dict[str, float] = {}
    for key, fallback in DEFAULT_TIMING.items():
        value = section.get(key, config.get(key, fallback))
        if key in UNBOUNDED_KEYS and _is_hold(value):
            # "no fixed length" - see `UNBOUNDED_KEYS`. `None` unquoted in yaml
            # is the STRING "None", not null, so both spellings arrive here and
            # both mean the same thing.
            timing[key] = HOLD_UNTIL_ACK
            continue
        try:
            timing[key] = max(0.0, float(value))
        except (TypeError, ValueError):
            raise KG60Error(
                f"timing.{key} must be a number of seconds, got {value!r}"
            ) from None
    unknown = sorted(set(section) - set(DEFAULT_TIMING))
    if unknown:
        # Never silently: a misspelled `pulse_sec:` would leave the request line
        # asserted for 0 s and the gantry would simply never move.
        logger.warning(
            "kg60 timing: has keys nothing reads: {}. Known keys: {}",
            unknown, sorted(DEFAULT_TIMING),
        )
    return timing


def points_from_config(
    config: Mapping[str, Any] | None,
    kind: str,
    default_debounce_s: float = 0.0,
) -> dict[str, Point]:
    """Read the `outputs:` or `inputs:` section into `Point`s, in file order.

    Two spellings, because one is short and the other is complete:

        inputs:
          top_cover_is_opened: 0                 # name is the signal

        inputs:
          - name: top_cover_open_switch
            address: 0
            signal: top_cover_is_opened
            invert: false
            debounce_s: 0.15
    """
    config = dict(config or {})
    section = _first_key(config, OUTPUT_KEYS if kind == "output" else INPUT_KEYS)
    points: dict[str, Point] = {}

    if isinstance(section, Mapping):
        for name, value in section.items():
            if isinstance(value, Mapping):
                entry = dict(value)
                entry.setdefault("name", name)
                point = _point_from_entry(entry, kind, default_debounce_s)
            else:
                point = Point(
                    name=str(name),
                    address=int(value),
                    kind=kind,
                    signal=str(name) if kind == "input" else "",
                    debounce_s=default_debounce_s if kind == "input" else 0.0,
                )
            points[point.name] = point
    else:
        for entry in section or ():
            point = _point_from_entry(dict(entry or {}), kind, default_debounce_s)
            points[point.name] = point
    return points


def _point_from_entry(
    entry: Mapping[str, Any], kind: str, default_debounce_s: float = 0.0
) -> Point:
    name = str(entry.get("name", entry.get("signal", "")) or "")
    if not name:
        raise KG60Error(f"kg60 {kind} entry has no name: {dict(entry)}")
    address = entry.get("address", entry.get("channel", entry.get("din", entry.get("dout"))))
    if address is None:
        raise KG60Error(f"kg60 {kind} {name!r} has no address")
    return Point(
        name=name,
        address=int(address),
        kind=kind,
        signal=str(entry.get("signal", name if kind == "input" else "") or ""),
        invert=_as_bool(entry.get("invert"), default=False),
        debounce_s=float(entry.get("debounce_s", default_debounce_s) or 0.0)
        if kind == "input" else 0.0,
        description=str(entry.get("description", "") or ""),
    )


def commands_from_config(
    config: Mapping[str, Any] | None,
    outputs: Mapping[str, Point],
    timing: Mapping[str, float] | None = None,
) -> dict[str, Command]:
    """Read the `commands:` section, resolving output names and timing."""
    config = dict(config or {})
    section = _first_key(config, COMMAND_KEYS) or {}
    defaults = dict(timing or DEFAULT_TIMING)
    commands: dict[str, Command] = {}

    entries: Iterable[tuple[str, Mapping[str, Any]]]
    if isinstance(section, Mapping):
        entries = [(str(name), dict(entry or {})) for name, entry in section.items()]
    else:
        entries = [
            (str(dict(entry or {}).get("name", "")), dict(entry or {}))
            for entry in section
        ]

    for name, entry in entries:
        if not name:
            raise KG60Error(f"kg60 command entry has no name: {entry}")
        # Per-command timing: whatever this entry says, else the file's
        # `timing:` block, else the built-in default.
        per_command: dict[str, float] = {}
        for key in COMMAND_TIMING_KEYS:
            value = entry.get(key, defaults.get(key, DEFAULT_TIMING.get(key, 0.0)))
            if key in UNBOUNDED_KEYS and _is_hold(value):
                # One command may ask for no fixed length even where the board
                # states a number, and the other way round: a discharge that
                # may take minutes next to a load that must not.
                per_command[key] = HOLD_UNTIL_ACK
                continue
            try:
                per_command[key] = max(0.0, float(value))
            except (TypeError, ValueError):
                raise KG60Error(
                    f"kg60 command {name!r}: {key} must be a number of seconds, got {value!r}"
                ) from None
        releases = _as_tuple(entry.get("releases"))
        if releases and any(key in entry for key in ("output", "dout", "outputs")):
            raise KG60Error(
                f"kg60 command {name!r} both writes lines and releases {list(releases)}: "
                "a release command writes nothing of its own. Make it two commands."
            )
        commands[name] = Command(
            name=name,
            writes={} if releases else _writes_from_entry(name, entry, outputs),
            sets=_as_tuple(entry.get("sets")),
            clears=_as_tuple(entry.get("clears")),
            requires=_as_tuple(entry.get("requires")),
            releases=releases,
            timing=per_command,
            description=str(entry.get("description", "") or ""),
        )
    for command in commands.values():
        unknown = [target for target in command.releases if target not in commands]
        if unknown:
            raise KG60Error(
                f"kg60 command {command.name!r} releases {unknown}, which this board "
                f"does not have. Its commands: {sorted(commands)}"
            )
    return commands


def _writes_from_entry(
    name: str,
    entry: Mapping[str, Any],
    outputs: Mapping[str, Point],
) -> dict[int, bool]:
    """`output:`/`value:`, or an `outputs:` mapping for a multi-valve command."""

    def resolve(target: Any) -> int:
        key = str(target)
        if key in outputs:
            return outputs[key].address
        try:
            return int(target)
        except (TypeError, ValueError):
            raise KG60Error(
                f"kg60 command {name!r} writes {target!r}, which is neither a Dout "
                f"address nor one of the mapped outputs {sorted(outputs)}"
            ) from None

    writes: dict[int, bool] = {}
    group = entry.get("outputs")
    if isinstance(group, Mapping):
        for target, value in group.items():
            writes[resolve(target)] = _as_bool(value)
    elif group:
        for item in group:
            item = dict(item or {})
            writes[resolve(item.get("output", item.get("name")))] = _as_bool(item.get("value"))

    target = entry.get("output", entry.get("dout"))
    if target is not None:
        writes[resolve(target)] = _as_bool(entry.get("value"), default=True)

    if not writes:
        raise KG60Error(
            f"kg60 command {name!r} writes nothing: give it `output:` and `value:`, "
            "or an `outputs:` mapping"
        )
    return writes


# --------------------------------------------------------------------------- #
# The service
# --------------------------------------------------------------------------- #


class _LinkDown(Exception):
    """The socket is down and the supervisor is reconnecting: skip this read.

    Not an error in itself — see `_poll_once`. It exists so the read can be
    skipped while the same duration check still runs underneath, because a
    link that never comes back must still raise the input fault.
    """


class KG60Service:
    """Executes one board's commands in run.yaml and latches its states.

    A `core.signals.SignalSource` on the reading side — `wait_for` and
    `read_signal` — so `SequenceRunner.register_signals` can point the
    `wait_for` steps here without the runner learning what a limit switch is.
    """

    #: Seconds between "the inputs are not answering" reports while a board is
    #: down. In seconds rather than in failures so the rate an operator sees
    #: does not change when `poll_interval_s` or the retry budget does.
    POLL_ERROR_REPORT_INTERVAL_S = 10.0

    #: The grace, as a fraction of `ack_timeout_s`, before unreadable inputs
    #: are announced. Derived rather than fixed, because the question is not
    #: "how many reads failed" but "is a step about to time out waiting on a
    #: switch". A third of the step's patience warns the operator while there
    #: is still time to act, and stays quiet for the reconnect blips that make
    #: up almost all of them — measured on the rig: 232 outages in 2.8h, median
    #: 0.60s, longest 4.78s, against a 15s `ack_timeout_s`.
    POLL_OUTAGE_GRACE_FRACTION = 1.0 / 3.0

    #: How long the driver holds a silent socket before dropping it. MIRRORS
    #: `kg60_controller.connection_manager.CLOSE_AFTER_SILENCE_S`, which is not
    #: imported here because that module pulls in pymodbus and this one is
    #: meant to load without it. `test_kg60_controller` asserts the two agree
    #: whenever the driver can be imported.
    DRIVER_CLOSE_AFTER_SILENCE_S = 6.0

    #: Slack on top of that for the reconnect the drop then costs: the first
    #: reconnect delay (1s) plus a margin, added to the board's own connect
    #: timeout below.
    #:
    #: 3.0 and not 2.0 for the margin the old code had by accident. Before any
    #: of this, one input read retried on the wire for up to 11s (3 attempts,
    #: 3s timeout, 1s gap), so a silence of up to 4.8s finished inside the read
    #: and the poll never failed — and the log agrees: 251 reconnects in the
    #: 12h before the change, and not one `input_read_failed` on the front end.
    #: That hid the fault at the cost of feeding `wait_for` input state up to
    #: 11s stale. The grace does the same job without blocking the poll, so it
    #: should keep a comparable cushion rather than the 0.8s it had at 2.0.
    #: Raised to 5.0 on 2026-09-22 after the socket-hold revealed how long the
    #: board is really deaf. The earlier figure of 1.2-4.4s was measured while
    #: the driver still closed the socket after three misses, which truncated
    #: every run, and a successful TCP reconnect was being read as the board
    #: recovering — it is not, the board can accept a connection and still
    #: answer nothing. Held through, the silences measure median 6.40s, max
    #: 6.84s, so the grace needs to sit well clear of seven seconds.
    RECONNECT_ALLOWANCE_S = 5.0

    #: Absolute floor for the grace. The real floor is per-board and is worked
    #: out in `_healthy_recovery_window_s`; this is only what is used before
    #: `__init__` has settings to derive from.
    POLL_OUTAGE_GRACE_MIN_S = 5.0

    #: Grace for a silence with NO output write behind it.
    #:
    #: The long grace exists for one measured fault: driving a coil makes this
    #: board stop answering for 1.2-4.4s, starting about 0.48s after the write,
    #: and it always comes back on its own. Waiting that out is right for THAT
    #: silence and wrong for every other one — a pulled cable or a dead board
    #: has no coil behind it and should be said quickly, which is what this is.
    #:
    #: Measured over 320h: 6,129 failures on the board driving solenoid coils,
    #: 39 on the identical board driving only signal lines, and a write to the
    #: coils failing 19.73% of the time against 0.00% for the signal lines.
    POLL_OUTAGE_GRACE_FAST_S = 5.0

    #: How long after a coil is driven a silence still counts as that coil's.
    #: The disturbance starts at 0.48s (median AND p90 — it is a fixed offset,
    #: not a spread), so 2.0s is ample and still far short of a cycle.
    COIL_DISTURBANCE_WINDOW_S = 2.0

    def _healthy_recovery_window_s(self) -> float:
        """The longest blind window a HEALTHY recovery takes, in seconds.

        This has to be derived, not fixed. It was fixed at 5.0s, and the driver
        was separately taught to hold a silent socket for 6.0s before dropping
        it — so the floor sat BELOW the outage the driver is designed to ride
        out, and the front end got a critical `input_read_failed` for a board
        that was recovering exactly as intended. Observed on the rig: the board
        went quiet for 1.2s, and the reported blind window was 5.8s, all of the
        difference being the drop, the supervisor's backoff and one connect
        that expired.

        So the floor is the whole worst-case healthy window — hold the socket,
        drop it, lose one connect attempt, wait, connect — and the fault means
        what it says: the inputs are not coming back on their own.
        """
        return (
            self.DRIVER_CLOSE_AFTER_SILENCE_S
            + self._connect_timeout_s()
            + self.RECONNECT_ALLOWANCE_S
        )

    def _connect_timeout_s(self) -> float:
        """The board's socket-open timeout, as the driver will derive it."""
        raw = self.settings.get("connect_timeout")
        try:
            configured = float(raw)
        except (TypeError, ValueError):
            configured = 0.0
        if configured > 0:
            return configured
        try:
            timeout = float(self.settings.get("timeout", 1.0))
        except (TypeError, ValueError):
            timeout = 1.0
        # Same derivation (and cap) as the connection manager.
        return min(max(timeout * 6.0, 3.0), 5.0)

    def __init__(
        self,
        role: str = DEFAULT_ROLE,
        outputs: Mapping[str, Point] | None = None,
        inputs: Mapping[str, Point] | None = None,
        commands: Mapping[str, Command] | None = None,
        mode: str = MODE_REAL,
        settings: Mapping[str, Any] | None = None,
        timing: Mapping[str, float] | None = None,
        states: Iterable[str] = (),
        initial_states: Iterable[str] = (),
        speed: float = 1.0,
        strict: bool = True,
        poll_retries: int = DEFAULT_POLL_RETRIES,
        safe_outputs: Mapping[str, Any] | None = None,
        outputs_on_open: Mapping[str, Any] | None = None,
        driver_path: str | Path = "",
        project_root: str | Path = "",
        logger=None,
        on_issue: Callable[..., Any] | None = None,
    ):
        raw_mode = str(mode or MODE_OFF).strip().lower().strip('"\'')
        if raw_mode in OFF_MODES:
            self.mode = MODE_OFF
        elif raw_mode in (MODE_FAKE, MODE_REAL):
            self.mode = raw_mode
        else:
            # Never guess. A typo here used to read as "on but not real", which
            # is the one combination that claims a board's commands and then
            # cannot drive them.
            raise KG60Error(
                f"{self._mode_key(role)} is {mode!r}; it must be one of off, fake, real"
            )

        #: The enum group in run.yaml, and the stem of every lifecycle name.
        self.role = str(role or DEFAULT_ROLE)
        self.init_command = f"init_{self.role}"
        self.exit_command = f"exit_{self.role}"
        self.ready_state = f"{self.role}_ready"

        self.outputs = dict(outputs or {})
        self.inputs = dict(inputs or {})
        self.commands = dict(commands or {})
        #: ip/port/unit_id/timeout/... handed to the driver.
        self.settings = dict(settings or {})
        # Per-board, because it is worth reporting only once a recovery that
        # was going to work would already have finished, and how long that
        # takes depends on this board's connect timeout. An instance attribute
        # rather than a property so a test can shorten it.
        self.POLL_OUTAGE_GRACE_MIN_S = self._healthy_recovery_window_s()
        #: Every key in `DEFAULT_TIMING`, resolved. Per-command overrides live
        #: on the `Command`; these are the board-wide values and the ones with
        #: no per-command equivalent (`poll_interval_s`, `input_debounce_s`).
        self.timing = {**DEFAULT_TIMING, **{k: float(v) for k, v in (timing or {}).items()}}
        self.strict = bool(strict)
        # SCALED, like every other duration here. In real mode `_scaled` returns
        # the number unchanged - a board is read as often as its config says. On
        # a bench it is divided by `speed`, and it HAS to be: `wait_timeout_for`
        # scales `ack_timeout_s` the same way, so an unscaled poll at `--speed
        # 200` left the shipped vision box with a 0.075 s timeout on a state its
        # own poll thread could not notice for 0.1 s. Every wait on a
        # timer-latched state then timed out on a bench that was working.
        #
        # Floored at 1 ms so a very fast bench cannot spin the poll thread.
        # Kept unscaled here and scaled a few lines down, because `_scaled`
        # reads `self.speed` and that is not set yet.
        self._poll_interval_config_s = max(0.01, float(self.timing["poll_interval_s"]))
        #: `--speed 20` shortens an emulated travel the same way it shortens a
        #: `hold_for`. Never applied in real mode: a cylinder does not care.
        self.speed = max(0.001, float(speed))
        self.poll_interval_s = max(0.001, self._scaled(self._poll_interval_config_s))
        self.project_root = Path(project_root) if project_root else Path.cwd()
        self.driver_path = Path(driver_path) if driver_path else None
        self.log = logger if logger is not None else get_logger(component="kg60")
        #: `on_issue(code, message, severity, **context)` — how a stuck cover
        #: reaches the health registry and the dashboard instead of only a log
        #: line. `severity="ok"` resolves one. Optional: this service also runs
        #: standalone in scripts and tests.
        self.on_issue = on_issue

        # ONLY what this config can actually latch: the states its commands
        # reach, and the terminals it reads. NOT run.yaml's `state:` list —
        # that is vocabulary, and claiming a name off it that nothing here
        # drives would leave every `wait_for` on it waiting out its timeout.
        declared = {self.ready_state}
        for point in self.inputs.values():
            if point.signal:
                declared.add(point.signal)
        for command in self.commands.values():
            declared.update(command.sets)
            declared.update(command.clears)
        self.states = tuple(sorted(declared))
        self.signals = SignalBus(self.states)
        #: What run.yaml says this board is for, kept only to check against.
        self.declared_states = tuple(dict.fromkeys(str(name) for name in states or ()))

        # WHICH STATES THE OTHER SIDE OWNS.
        #
        # A state that some command `sets:` is ours: a valve we drive, arriving
        # where we drove it. Anything else that has an input mapped is the far
        # side's — the gantry's acknowledge lines, which no command of ours can
        # reach, only ask for. The distinction costs nothing in real mode (both
        # come off the same poll) and is what makes `fake` mode a usable bench:
        # with no gantry out there, this module has to answer for one.
        driven = {state for command in self.commands.values() for state in command.sets}
        confirmed = {point.signal for point in self.inputs.values() if point.signal}
        #: Far-side states a command asks for, answered after `ack_after_s`.
        self.answered_states = tuple(sorted(confirmed - driven))
        #: Far-side states nothing asks for — a level, like `gantry_ready`.
        #: True from the start on a bench, because an idle gantry is clear.
        touched = driven | {
            state for command in self.commands.values() for state in command.clears
        }
        self.idle_states = tuple(sorted(confirmed - touched))

        #: What the run starts from in fake mode, and what a config with no
        #: switch for a resting position needs in real mode too.
        self.initial_states = tuple(_as_tuple(tuple(initial_states)))
        #: Applied by `safe()` — an emergency stop's "make the cell safe" for
        #: the outputs this board owns. Empty means "leave every valve where it
        #: is", which is the right default: dropping a valve can drop a load.
        self.safe_outputs = {
            str(name): _as_bool(value) for name, value in dict(safe_outputs or {}).items()
        }
        #: Driven by `open()`, before anything else this process writes. The
        #: board keeps its coils when the link drops and when this process
        #: dies, so a line the last run left up is still being said to the far
        #: side when the next one connects. Empty leaves every output alone.
        self.outputs_on_open = {
            str(name): _as_bool(value) for name, value in dict(outputs_on_open or {}).items()
        }

        self._device: Any = None
        self._lock = threading.RLock()
        self._opened = False
        self._stop = threading.Event()
        self._poller: threading.Thread | None = None
        #: Last level written per Dout address. What `state()` reports without
        #: going back to the wire; `read_outputs()` asks the board instead.
        self._output_cache: dict[int, bool] = {}
        #: When each Dout was last written, for `command_gap_s`.
        self._output_written_at: dict[int, float] = {}
        #: Raw input levels from the last successful poll, and when that was.
        self._input_cache: dict[int, bool] = {}
        #: signal -> (candidate value, first seen at). The debounce window.
        self._pending_inputs: dict[str, tuple[bool, float]] = {}
        #: signal -> monotonic time before which the poll must not latch it.
        #: Set by a command's `clear_hold_s`; see `_debounced`.
        self._blank_until: dict[str, float] = {}
        #: Switches this connection has read and believed at least once. The
        #: FIRST read after an open is believed at once: debounce guards a
        #: transition, and there is no believed value yet to transition from.
        self._read_since_open: set[str] = set()
        self._last_poll: float = 0.0
        #: (deadline, command) for states no Din confirms. See `_due_latches`.
        self._assumed: list[tuple[float, Command]] = []
        #: (deadline, command) for requests driven with `pulse_s: hold` and not
        #: yet answered. `_release_held` drops the line when `clears` comes back.
        self._held: list[tuple[float, Command]] = []
        #: When each signal last said "true, but stale" in the log. The runner
        #: asks every 0.25s, and one line per outage is the useful amount.
        self._stale_noted: dict[str, float] = {}
        #: The runner this board is attached to. Only used to find the board
        #: that owns a state a run.yaml step's `clears:` names. See `send`.
        self._runner: Any = None
        #: Requests asserted from a maintenance panel. Held with no deadline and
        #: skipped by the automatic release, so a line somebody put up by hand
        #: is only ever taken down by hand. See `assert_command`.
        self._manual_holds: set[str] = set()
        #: (deadline, states) the emulated far side is about to answer with.
        #: Fake mode only; in real mode the poll is the only thing that latches
        #: an input. See `send()`.
        self._fake_answers: list[tuple[float, tuple[str, ...]]] = []
        self._last_command: str = ""
        self._errors = 0
        self._poll_errors = 0
        self._commands_sent = 0
        #: When the "inputs are not answering" report last went out. See
        #: `_poll_once`: the throttle is in seconds, not in failures.
        self._poll_error_reported_at = 0.0
        #: Monotonic time of the last SUCCESSFUL input read. How long the board
        #: has been unreadable is what decides whether that is worth reporting.
        self._poll_ok_at = 0.0

        #: When an output was last driven, monotonic. The vision box board goes
        #: deaf for 1.2-4.4s starting about half a second after a coil is
        #: driven, so this is what tells a known, self-healing silence apart
        #: from a board that has actually gone. See `_silence_is_explained`.
        self._last_output_write_at = 0.0
        #: How many tries ONE poll gets. See `_poll_once` — small on purpose,
        #: and nothing like the command budget.
        self.poll_retries = max(1, int(poll_retries or DEFAULT_POLL_RETRIES))
        #: Whether the loaded driver takes a per-call attempt override. The
        #: driver is imported from a path in the config, so it is not
        #: necessarily the one in this repository; a poll must not fail with
        #: TypeError on a driver that predates the argument.
        self._poll_attempts_supported = False

    # ------------------------------------------------------------------ setup

    @staticmethod
    def _mode_key(role: str) -> str:
        """The run.yaml mode-block key for this role.

        `kg60_vision_box_controller` is the enum group and the lifecycle stem;
        `kg60_vision_box` is what the mode block says. One is the other without
        the `_controller` suffix, so a config only has to state it once.
        """
        name = str(role or DEFAULT_ROLE)
        return name[: -len("_controller")] if name.endswith("_controller") else name

    @property
    def mode_key(self) -> str:
        return self._mode_key(self.role)

    @classmethod
    def from_config(
        cls,
        config: Mapping[str, Any] | None,
        run_config: Mapping[str, Any] | None = None,
        mode: str = "",
        role: str = "",
        speed: float = 1.0,
        project_root: str | Path = "",
        **overrides,
    ) -> "KG60Service":
        """Build from `config/kg60_*.yaml` plus run.yaml's enum list.

        `mode` is the run's `kg60_vision_box:` / `kg60_plc:`; the config's own
        `enabled: false` can still veto it, so one board can be switched off
        without editing the run.
        """
        config = dict(config or {})
        # A nested `kg60:` block is accepted, and merged in, so this file can be
        # the driver's own yaml with the mapping appended — which is exactly
        # what `config/kg60_vision_box.yaml` is.
        nested = config.get("kg60")
        if isinstance(nested, Mapping):
            config = {**dict(nested), **{k: v for k, v in config.items() if k != "kg60"}}
        # `signals:` is the driver-side spelling of the same two sections.
        signals = config.get("signals")
        if isinstance(signals, Mapping):
            config = {**config, **{k: v for k, v in signals.items() if k in ("inputs", "outputs")}}

        timing = timing_from_config(config)
        outputs = points_from_config(config, "output")
        inputs = points_from_config(config, "input", timing["input_debounce_s"])
        commands = commands_from_config(config, outputs, timing)

        role = str(role or config.get("role", DEFAULT_ROLE))
        requested = str(mode or config.get("mode", MODE_REAL))
        if not _as_bool(config.get("enabled"), default=True):
            requested = MODE_OFF

        options: dict[str, Any] = {
            "role": role,
            "outputs": outputs,
            "inputs": inputs,
            "commands": commands,
            "mode": requested,
            "settings": cls._settings_from_config(config, project_root),
            "timing": timing,
            "states": enum_values(run_config, role, "state"),
            "initial_states": config.get("initial_states") or (),
            "strict": _as_bool(config.get("strict"), default=True),
            "poll_retries": config.get("poll_retries", DEFAULT_POLL_RETRIES),
            "safe_outputs": config.get("safe_outputs") or {},
            "outputs_on_open": config.get("outputs_on_open") or {},
            "driver_path": config.get("driver_path", ""),
            "project_root": project_root,
            "speed": speed,
        }
        options.update(overrides)
        service = cls(**options)
        service._check_enums(run_config)
        return service

    #: The keys the driver reads. Anything else in the config file is this
    #: module's business (the mapping, the timing) and is not passed on.
    DEVICE_KEYS = (
        "ip", "port", "unit_id", "timeout", "max_retries", "retry_delay",
        "retry_backoff", "retry_delay_max", "connect_timeout",
        "input_active_low", "reconnect_max_delay_s",
    )

    @classmethod
    def _settings_from_config(
        cls, config: Mapping[str, Any], project_root: str | Path = ""
    ) -> dict[str, Any]:
        """Network settings for the driver: a file's, then this config's on top.

        `device_config:` points at another yaml — the driver's own, or the other
        board's — and everything named inline here overrides it key by key. That
        is how a second rig needs one line instead of a forked file. The result
        is a plain mapping, so the driver never has to go looking for a path
        this module has already resolved.
        """
        settings: dict[str, Any] = {}
        device_config = config.get("device_config", "")
        if device_config:
            path = Path(device_config)
            if not path.is_absolute() and project_root:
                path = Path(project_root) / path
            # Only when it is really there: with `ip:` inline the config is
            # already complete, and a stale `device_config:` should not be the
            # thing that stops a line.
            if path.is_file():
                try:
                    with open(path, "r", encoding="utf-8") as handle:
                        loaded = yaml.safe_load(handle) or {}
                except Exception as error:
                    raise KG60Error(f"device_config {path} could not be read: {error}") from error
                base = loaded.get("kg60", loaded)
                if isinstance(base, Mapping):
                    settings.update(
                        {key: base[key] for key in cls.DEVICE_KEYS if key in base}
                    )
            else:
                logger.warning(
                    "kg60 device_config not found at {}; using the inline settings", path
                )
        for key in cls.DEVICE_KEYS:
            if key in config:
                settings[key] = config[key]
        return settings

    def _check_enums(self, run_config: Mapping[str, Any] | None) -> None:
        """Say so when the config and run.yaml's vocabulary disagree.

        Not fatal — the config file is the authority on what this board does —
        but a command in `enums_commands.<role>` that nothing implements is a
        step somebody is about to write that has no owner and will fail.
        """
        declared = set(enum_values(run_config, self.role, "commands"))
        if not declared:
            return
        lifecycle = {self.init_command, self.exit_command}
        missing = sorted(declared - set(self.commands) - lifecycle)
        extra = sorted(set(self.commands) - declared)
        if missing:
            self.log.warning(
                "run.yaml declares {} commands nothing implements: {}. Every step using "
                "one of them fails as unowned.", self.role, missing,
            )
        unlatched = sorted(set(self.declared_states) - set(self.states))
        if unlatched:
            self.log.warning(
                "run.yaml lists {} states no mapped command or input reaches: {}. Every "
                "wait_for on one of them fails as unowned.", self.role, unlatched,
            )
        if extra:
            self.log.warning(
                "the {} config implements commands run.yaml does not list under "
                "enums_commands.{}: {}", self.role, self.role, extra,
            )

    def attach(self, runner) -> "KG60Service":
        """Claim every command and state of this board on a `SequenceRunner`.

        Both halves, together: a command mapped here is executed here, and a
        `wait_for` on one of these states is answered from this board's own
        inputs. With the board `off` nothing is claimed at all — including the
        lifecycle commands, because a run.yaml that says
        `init_kg60_plc_controller` while the PLC board is switched off should
        say so on the first step rather than pretend it came up.
        """
        if not self.enabled:
            self.log.warning(
                "{} is off; its commands and states have no owner and any step using "
                "one of them will fail by name", self.role,
            )
            return self
        for name in (self.init_command, self.exit_command):
            runner.register_handler(name, self.handle)
        if not self.commands:
            # The mode is on but the config lists no commands — missing file, or
            # an empty one. There is nothing to drive and nothing that could
            # latch an input, so say so loudly: with no PLC to fall back on,
            # every step of this board's is about to fail.
            self.log.error(
                "{} is {} but no commands are mapped; its config file is missing or "
                "empty. Every step for this board will fail.", self.role, self.mode,
            )
            self._report(
                "no_mapping",
                f"{self.role} is {self.mode} but no commands are mapped; nothing can "
                "drive this board", severity="critical", key="mapping",
            )
            return self
        for name in self.claimed_commands:
            runner.register_handler(name, self.handle)
        runner.register_signals(self, *self.states)
        self._runner = runner
        self.log.info(
            "{} attached mode={} commands={} states={}",
            self.role, self.mode, sorted(self.claimed_commands), list(self.states),
        )
        return self

    # -------------------------------------------------------------- properties

    @property
    def enabled(self) -> bool:
        return self.mode != MODE_OFF

    @property
    def real(self) -> bool:
        return self.mode == MODE_REAL

    @property
    def opened(self) -> bool:
        return self._opened

    @property
    def connected(self) -> bool:
        device = self._device
        if device is None:
            return not self.real and self._opened
        try:
            return bool(device.is_connected())
        except Exception:
            return False

    @property
    def claimed_commands(self) -> tuple[str, ...]:
        """Every command this service answers, including its own lifecycle."""
        if not self.enabled:
            return ()
        return tuple(sorted(set(self.commands) | {self.init_command, self.exit_command}))

    @property
    def commands_sent(self) -> int:
        """How many commands this board has issued this run. For the summary."""
        with self._lock:
            return self._commands_sent

    def signal_for_input(self, name: str) -> str:
        point = self.inputs.get(str(name))
        return point.signal if point else ""

    def wait_timeout_for(self, signal: str) -> float:
        """The `ack_timeout_s` a `wait_for` on this state should use.

        Read by `SequenceRunner.wait_timeout`, so a step with no `timeout_s:`
        of its own is timed by the board that owns the state rather than by one
        figure shared with every other subsystem. That is the whole reason the
        two boards state their own: fifteen seconds is late for a cover on a
        limit switch and early for a gantry serving more than this cell.

        Board-wide, unless a command that `sets:` this state gives its own, and
        divided by `speed` on a bench for the same reason every other duration
        in this module is - a fake run must not sit out a plant-sized timeout.
        """
        for command in self.commands.values():
            if str(signal) in command.sets:
                return self._scaled(command.ack_timeout_s)
        return self._scaled(float(self.timing["ack_timeout_s"]))

    # -------------------------------------------------------------- reporting

    def _report(self, code: str, message: str, severity: str = "error", **context) -> None:
        """Raise a KG60 fault where somebody will see it.

        A cover that did not open and a cover whose switch stopped answering
        look identical from a step list: both time out. Which one it was is in
        the log and in the health registry, and nowhere else.
        """
        line = f"{code}: {message}" if message else code
        context.setdefault("role", self.role)
        if severity in ("critical", "error"):
            self.log.error("{} fault {} {}", self.role, line, context or "")
        elif severity == "warning":
            self.log.warning("{} warning {} {}", self.role, line, context or "")
        if self.on_issue is None:
            return
        try:
            self.on_issue(code, message, severity, **context)
        except Exception:
            self.log.exception("{} issue callback failed code={}", self.role, code)

    def _resolved(self, code: str, **context) -> None:
        if self.on_issue is None:
            return
        context.setdefault("role", self.role)
        try:
            self.on_issue(code, "", "ok", **context)
        except Exception:
            self.log.exception("{} issue callback failed code={}", self.role, code)

    # --------------------------------------------------------------- lifecycle

    def open(self) -> dict[str, Any]:
        """Connect (real mode), latch the resting states, start polling."""
        with self._lock:
            if not self.enabled:
                return {"role": self.role, "mode": self.mode, "enabled": False}
            if self._opened:
                return {"role": self.role, "mode": self.mode, "already_open": True,
                        "connected": self.connected}
            if not self.commands and not self.inputs:
                # Nothing to write and nothing to read. Opening a Modbus link to
                # a board this run will never address is a connection failure
                # waiting to be reported for no reason.
                self.log.warning("{} has no mapping; {} is a no-op", self.role, self.init_command)
                return {"role": self.role, "mode": self.mode, "enabled": True, "mapped": False}
            self._validate()
            if self.real:
                try:
                    self._open_real()
                    self._drive_outputs_on_open()
                except Exception as error:
                    # A link whose stale lines could not be dropped is not
                    # handed on: the next `open()` connects afresh and tries
                    # again, rather than the cycle starting with them up.
                    device, self._device = self._device, None
                    if device is not None:
                        try:
                            device.disconnect()
                        except Exception:
                            pass
                    self._report("open_failed", str(error), severity="critical", mode=self.mode)
                    raise
            else:
                self.log.info(
                    "Fake {}: {} output(s), {} input(s), {} command(s), nothing is driven",
                    self.role, len(self.outputs), len(self.inputs), len(self.commands),
                )
                self._drive_outputs_on_open()
            self._opened = True
            self._stop.clear()

        # Whatever the last run left latched, this run starts from what the
        # config calls the resting position — on a bench, and for a state no
        # switch confirms (the air shower). NEVER for a switch in real mode:
        # the resting position in the file is a guess, and the cell is usually
        # standing somewhere else (cover open, plate raised). Latched anyway it
        # was what every panel showed until the poll overruled it — the whole
        # time, while the board was not answering — and the maintenance tiles
        # read closed/lowered on a cover that was open and a plate that was up.
        for name in self.initial_states:
            if name in self.states and not self._confirmed_by_input(name):
                self.signals.set(name)
        # And nothing a previous open of this board latched either: a switch
        # is believed when this connection has read it, not before.
        if self.real:
            with self._lock:
                self._read_since_open.clear()
            for point in self.inputs.values():
                if point.signal in self.states:
                    self.signals.clear(point.signal)
        if self.real:
            self._poll_once(report=True)
        elif self.idle_states:
            # Bench only. `gantry_ready` and its kind are levels nothing here
            # drives, so on a rig with no far side they would never come true
            # and `wait_for: gantry_ready` in init_processing would sit out its
            # whole timeout on every bench run.
            self.signals.set(*self.idle_states)
            self.log.info(
                "Fake {}: standing in for the other side, {} true from the start",
                self.role, list(self.idle_states),
            )
        self._start_poller()
        self.signals.set(self.ready_state)
        self._resolved("open_failed")
        return self.state()

    def _drive_outputs_on_open(self) -> None:
        """Put `outputs_on_open:` on the board before this process says anything.

        A KG60 holds its coils when the link closes and when the process that
        wrote them is killed, and no run ever drops a line it did not raise
        itself: `release()` only knows this process's own holds. On 2026-11-02 a
        run killed at 12:12:55 left `gantry_vision_first_stage_completed` (Dout6)
        up; the next run asked for a load, and the gantry, still reading
        "first stage done", came straight back for the block into a closing
        cover.

        Every line is written whatever the read-back says — a read that fails
        is no reason to leave one up. The read is only for the log: a line found
        up is a previous run that ended without taking its request down.
        """
        if not self.outputs_on_open:
            return
        addresses = {name: self.outputs[name].address for name in self.outputs_on_open}
        before: dict[int, bool] = {}
        reader = getattr(self._device, "read_outputs", None)
        if callable(reader):
            try:
                before = dict(reader(sorted(set(addresses.values()))) or {})
            except Exception as error:
                self.log.warning("{} could not read its outputs before driving them error={}",
                                 self.role, error)
        for name, value in self.outputs_on_open.items():
            self._write_output(addresses[name], value)
        found = [
            f"{name} Dout{addresses[name]}={before[addresses[name]]}"
            for name, value in self.outputs_on_open.items()
            if addresses[name] in before and bool(before[addresses[name]]) != value
        ]
        driven = dict(self.outputs_on_open)
        if found:
            self.log.warning(
                "{} found {} left by an earlier run; driven to {} before anything else",
                self.role, found, driven,
            )
        else:
            self.log.info("{} outputs driven on open {}", self.role, driven)

    def _validate(self) -> None:
        """Refuse a config that cannot be right before anything moves."""
        problems: list[str] = []
        unmapped = [name for name in self.outputs_on_open if name not in self.outputs]
        if unmapped:
            problems.append(f"outputs_on_open names unmapped outputs {unmapped}")
        for point in self.outputs.values():
            if not 0 <= point.address < NUM_DOUT:
                problems.append(
                    f"output {point.name!r} Dout{point.address} is outside 0-{NUM_DOUT - 1}"
                )
        for point in self.inputs.values():
            if not 0 <= point.address < NUM_DIN:
                problems.append(
                    f"input {point.name!r} Din{point.address} is outside 0-{NUM_DIN - 1}"
                )
        for command in self.commands.values():
            for address in command.writes:
                if not 0 <= address < NUM_DOUT:
                    problems.append(
                        f"command {command.name!r} writes Dout{address}, "
                        f"outside 0-{NUM_DOUT - 1}"
                    )
            unknown = [name for name in command.sets + command.clears if name not in self.states]
            if unknown:
                problems.append(f"command {command.name!r} names unknown states {unknown}")
            if command.holds_until_ack and command.writes and not command.clears:
                # Nothing would ever bring the line down but the timeout, which
                # makes "held until answered" a lie and leaves the request
                # asserted across the whole of `ack_timeout_s` every cycle.
                problems.append(
                    f"command {command.name!r} has pulse_s: hold but clears nothing, so "
                    "no acknowledge can ever release it. Give it the state the far side "
                    "raises in answer, or give it a pulse length."
                )
        if problems:
            raise KG60Error(f"the {self.role} config is not usable: " + "; ".join(problems))

    def _open_real(self) -> None:
        driver = self._load_driver()
        settings = dict(self.settings)
        if not settings.get("ip"):
            raise KG60Error(
                f"{self.mode_key}: real needs an `ip:` in the {self.role} config, or a "
                "`device_config:` pointing at a yaml that has one"
            )
        try:
            # `KG60Controller` takes a path or an already-resolved mapping; this
            # module always hands it the mapping, because merging the file and
            # the inline overrides happened at build time.
            device = driver({"kg60": settings}, logger=self.log)
        except KG60Error:
            raise
        except Exception as error:
            raise KG60Error(f"KG60 driver could not be built: {error}") from error

        if not device.connect():
            raise KG60Error(
                f"no answer from the {self.role} board at {getattr(device, 'ip', '?')}:"
                f"{getattr(device, 'port', '?')} — check power, Ethernet, the IP and "
                "Modbus port"
            )
        self._device = device
        self._poll_attempts_supported = self._accepts_attempts(device)
        budget = getattr(device, "retry_budget_s", None)
        if callable(budget):
            # Four settings decide how long a command is persevered with
            # before it is abandoned, and the product of them is not obvious
            # from reading any one. A step that fails because the board went
            # quiet for longer than this should not require arithmetic.
            self.log.info(
                "{} retry budget: command {:.2f}s, poll {:.2f}s (one attempt, "
                "reissued every {:.2f}s)",
                self.role, budget(), budget(attempts=1), self.poll_interval_s,
            )
        if self.inputs and not self._poll_attempts_supported:
            self.log.warning(
                "{} driver's read_inputs takes no `attempts`; a failed poll will "
                "retry and hold every input unreadable while it does", self.role,
            )
        self.log.info(
            "{} open ip={} port={} unit={} outputs={} inputs={}",
            self.role,
            getattr(device, "ip", "?"), getattr(device, "port", "?"),
            getattr(device, "unit_id", "?"),
            {name: point.address for name, point in self.outputs.items()},
            {name: point.address for name, point in self.inputs.items()},
        )

    def _load_driver(self):
        """Import `KG60Controller`, by module name or from an explicit path.

        The normal case is the package: `kg60_controller/kg60_controller.py`,
        the same driver the standalone panel in that folder runs. `driver_path:`
        in the config is the escape hatch for a checkout where that folder has
        been renamed or moved. Loaded lazily so `fake` mode needs neither
        pymodbus nor the file to exist.
        """
        if not self.driver_path:
            try:
                module = importlib.import_module(DRIVER_MODULE)
            except Exception as error:
                raise KG60Error(
                    f"{DRIVER_MODULE} could not be imported: {error}. Usually the missing "
                    "piece is pymodbus (pip install pymodbus); otherwise set `driver_path:` "
                    f"in the {self.role} config to wherever kg60_controller.py lives."
                ) from error
            return getattr(module, DRIVER_CLASS)

        path = self.driver_path
        if not path.is_absolute():
            path = self.project_root / path
        if not path.is_file():
            raise KG60Error(
                f"KG60 driver not found at {path}. Set `driver_path:` in the {self.role} "
                "config to wherever kg60_controller.py lives, or remove it to use "
                f"{DRIVER_MODULE}."
            )
        module_name = f"_kg60_driver_{path.stem}"
        module = sys.modules.get(module_name)
        if module is None:
            spec = importlib.util.spec_from_file_location(module_name, path)
            if spec is None or spec.loader is None:
                raise KG60Error(f"KG60 driver at {path} could not be loaded")
            module = importlib.util.module_from_spec(spec)
            sys.modules[module_name] = module
            try:
                spec.loader.exec_module(module)
            except Exception as error:
                sys.modules.pop(module_name, None)
                raise KG60Error(
                    f"{path} failed to import: {error}. Usually the missing piece is "
                    "pymodbus: pip install pymodbus"
                ) from error
        try:
            return getattr(module, DRIVER_CLASS)
        except AttributeError:
            raise KG60Error(f"{path} defines no {DRIVER_CLASS} class") from None

    def close(self) -> dict[str, Any]:
        """Stop polling and drop the link. Safe twice, and before `open()`.

        Deliberately does NOT move anything. A shutdown that dropped the valves
        would drop whatever they are holding, and a run that ends is not a
        reason to put a cover somewhere. `safe()` is the explicit way to ask.
        """
        with self._lock:
            device, self._device = self._device, None
            was_open, self._opened = self._opened, False
        self._stop.set()
        poller, self._poller = self._poller, None
        if poller is not None and poller.is_alive() and poller is not threading.current_thread():
            poller.join(timeout=2.0)
        if device is not None:
            try:
                device.disconnect()
            except Exception as error:
                self.log.warning("{} disconnect failed error={}", self.role, error)
        with self._lock:
            self._pending_inputs.clear()
            self._blank_until.clear()
            self._assumed.clear()
            self._fake_answers.clear()
            # The link is going down; a request we can no longer release must
            # not be left recorded as still held.
            self._held.clear()
        self.signals.clear(self.ready_state)
        if was_open:
            self.log.info(
                "{} closed commands_sent={} errors={}",
                self.role, self._commands_sent, self._errors,
            )
        return {"role": self.role, "mode": self.mode, "closed": bool(was_open)}

    def safe(self) -> dict[str, Any]:
        """Drive the outputs named in `safe_outputs:` and nothing else.

        Called on an emergency stop. Empty by default: which valve is safe to
        drop is a property of the machine, not of this code, and guessing it
        wrong drops a load onto whatever is underneath.
        """
        if not self.enabled or not self.safe_outputs:
            return {"applied": {}, "reason": "no safe_outputs configured"}
        applied: dict[str, bool] = {}
        for name, value in self.safe_outputs.items():
            try:
                self.set_output(name, value)
                applied[name] = value
            except Exception as error:
                self.log.error("{} safe state failed output={} error={}", self.role, name, error)
        self.log.critical("{} driven to its safe state outputs={}", self.role, applied)
        return {"applied": applied}

    # ---------------------------------------------------------------- commands

    def handle(
        self,
        command: str,
        step: Mapping[str, Any] | None = None,
        context: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """`SequenceRunner` handler signature. One command, one write."""
        name = str(command)
        step = dict(step or {})
        started = time.monotonic()

        if name == self.init_command:
            detail = self.open()
        elif name == self.exit_command:
            detail = self.close()
        elif name in self.commands:
            detail = self.send(name, step=step)
        else:
            raise KG60Error(f"unknown {self.role} command: {name}")

        detail = dict(detail)
        detail["duration_s"] = round(time.monotonic() - started, 4)
        return detail

    def send(self, name: str, step: Mapping[str, Any] | None = None) -> dict[str, Any]:
        """Execute one mapped command.

        Fire-and-forget: the `wait_for:` step that follows in run.yaml is what
        decides the motion or the handshake finished. This returns as soon as
        the line has been driven (plus its `pulse_s` and `settle_s`, which are
        how long the FAR SIDE needs to see it), so the runner can start waiting.
        """
        command = self.commands.get(str(name))
        if command is None:
            raise KG60Error(f"no {self.role} command named {name!r}")
        if command.releases:
            return self._send_release(command)
        configured = command.clears
        command, owners = self._with_step_clears(command, step)
        if not self._opened:
            # A step list that reached a command without its init step is a
            # config in the wrong order; open rather than fail the part.
            self.log.warning(
                "{} arrived before {}; opening now", command.name, self.init_command
            )
            self.open()

        blocked = [state for state in command.requires if not self.signals.read(state)]
        if blocked:
            raise KG60Error(
                f"{command.name} refused: it requires {blocked}, which is not the case. "
                f"Fix the step order in run.yaml, or the interlock in the {self.role} config."
            )

        # Before the write, never after: a `wait_for` on a state this command is
        # about to invalidate must not be answered by last cycle's latch.
        #
        # Every one of them, including the input-confirmed ones. A cylinder does
        # not leave its limit the microsecond the coil energises — there is
        # valve dead time, and the poll that would notice is up to one interval
        # away — so a mapped Din is not proof of anything for the first few
        # milliseconds after a command. Clearing costs at most one poll interval
        # of a state reading false while it is still true, and the next poll
        # puts it back; NOT clearing costs a wait that returns instantly on a
        # mechanism that has not moved yet.
        hold_s = self._scaled(command.clear_hold_s)
        self.invalidate(
            [state for state in command.clears + command.sets if state in self.states], hold_s
        )
        # A state a run.yaml `clears:` named on ANOTHER board is cleared there,
        # by the board that reads its input, with this command's window.
        for owner, states in owners.items():
            owner.invalidate(states, hold_s)

        if command.writes:
            # BEFORE the write, not after it. The coil is driven when the
            # attempt goes out; the board then stops answering, and the driver
            # spends up to its whole retry budget getting the write through. If
            # this were recorded on success it would be stamped at the END of
            # that outage, and the poll — which went blind at the START of it —
            # would look back, see no recent write, and call the silence
            # unexplained. Measured on the rig 2026-09-22: a Dout3=False write
            # began failing at 19:53:18.0 and was not logged as sent until
            # 19:53:27.3, and the poll raised a critical at 6.3s in between.
            with self._lock:
                self._last_output_write_at = time.monotonic()

        try:
            self._write(command)
        except KG60Error:
            self._errors += 1
            self._report(
                "command_failed", f"{command.name} was not accepted by the board",
                severity="critical", key=command.name, command=command.name,
                writes={f"Dout{address}": value for address, value in command.writes.items()},
            )
            raise
        self._resolved("command_failed", key=command.name)

        with self._lock:
            self._commands_sent += 1
            self._last_command = command.name
            if command.writes:
                # Again on success: the board has now taken the write, and a
                # silence that starts after THAT is this coil's too.
                self._last_output_write_at = time.monotonic()
            travel = command.travel_s if self.real else self._fake_travel(command)
            # A timer latch still pending from an EARLIER command is overruled
            # by this one if this one clears what it would set: a stop sent
            # before the start's latch came due must not leave the air shower
            # reading both running and off.
            self._assumed = [
                (deadline, pending) for deadline, pending in self._assumed
                if not set(pending.sets) & set(command.clears)
            ]
            assumed = [state for state in command.sets if not self._confirmed_by_input(state)]
            if assumed:
                self._assumed.append((time.monotonic() + max(0.0, travel), command))
            if not self.real:
                # Stand in for the other side. In real mode these come back off
                # the poll when the gantry actually raises its line; on a bench
                # nothing ever would, and the `wait_for` after this request
                # would time out on every part.
                answers = [state for state in command.clears if state in self.answered_states]
                if answers:
                    self._fake_answers.append(
                        (
                            time.monotonic()
                            + max(0.0, float(self.timing["ack_after_s"]) / self.speed),
                            tuple(answers),
                        )
                    )

        if command.settle_s:
            time.sleep(self._scaled(command.settle_s))

        if command.clears != configured:
            self.log.info(
                "{} {} clears {} from the run.yaml step, in place of the config's {}",
                self.role, command.name, list(command.clears), list(configured),
            )
        # At INFO, every time: which line was driven when is what explains a
        # part photographed with the cover half open, three weeks later.
        self.log.info(
            "{} {} writes={} pulse_s={} sets={} clears={} confirmed_by={}",
            self.role, command.name,
            {f"Dout{address}": value for address, value in command.writes.items()},
            command.pulse_s, list(command.sets), list(command.clears),
            [state for state in command.sets if self._confirmed_by_input(state)] or "timer",
        )
        return {
            "role": self.role,
            "command": command.name,
            "writes": {f"Dout{address}": value for address, value in command.writes.items()},
            "pulse_s": command.pulse_s,
            "sets": list(command.sets),
            "clears": list(command.clears),
            "assumed": assumed,
            "mode": self.mode,
        }

    def _send_release(self, command: Command) -> dict[str, Any]:
        """A command that TAKES BACK other requests: `releases:` in the config.

        What `release()` does from the maintenance panel, reachable from a
        run.yaml step — which is how a `watchdog:` stops asking the gantry for
        a block whose answer it missed. No interlock is checked: withdrawing a
        request is always allowed. A request that is no longer held (its answer
        arrived in the meantime) is nothing to drop, and not an error.
        """
        dropped: list[str] = []
        for target in command.releases:
            dropped.extend(self.release(target, by=command.name))
        if dropped:
            self.log.warning("{} {} dropped {} without its answer", self.role, command.name, dropped)
        else:
            self.log.info(
                "{} {}: none of {} was held, nothing to drop",
                self.role, command.name, list(command.releases),
            )
        return {
            "command": command.name,
            "released": dropped,
            "releases": list(command.releases),
            "role": self.role,
            "mode": self.mode,
        }

    def _with_step_clears(
        self, command: Command, step: Mapping[str, Any] | None
    ) -> tuple[Command, dict[Any, list[str]]]:
        """`command` with the run.yaml step's `clears:` in place of its own.

        The config's list stays the default: a step that does not say keeps it.
        A step that does REPLACES it for this one send, which for a request
        held until answered also changes what releases the line:

            - product_decision: "ok"
              command: "gantry_product_remove_request"
              clears: ["product_is_cleared"]

        holds Dout5 until the gantry is out of the box, instead of until it
        raises `gantry_remove_product_completed`.

        A name this board does not own is looked up on the runner, and must
        belong to another KG60 board — one that can clear it and keep its own
        poll from putting it straight back. Returned as {owner: [states]}.
        """
        override = step_clears(step)
        if override is None:
            return command, {}
        owners: dict[Any, list[str]] = {}
        unknown: list[str] = []
        for state in override:
            if state in self.states:
                continue
            owner = self._runner.signal_source(state) if self._runner is not None else None
            if owner is None or owner is self or not callable(getattr(owner, "invalidate", None)):
                unknown.append(state)
            else:
                owners.setdefault(owner, []).append(state)
        if unknown:
            raise KG60Error(
                f"{command.name} refused: its run.yaml step clears {unknown}, which no "
                f"KG60 board owns. Check the spelling against config/kg60_*.yaml inputs."
            )
        if command.holds_until_ack and not override:
            raise KG60Error(
                f"{command.name} refused: its run.yaml step says clears: [] but the "
                "request is held until answered, so nothing could ever release it."
            )
        return replace(command, clears=override), owners

    def invalidate(self, states: Iterable[str], hold_s: float = 0.0) -> None:
        """Clear `states` and keep the poll from putting them straight back.

        What a command does to the states it `clears:` before its write, and
        what ANOTHER board's command does here when its run.yaml step names one
        of this board's states.

        `hold_s` blanks the input for that long: the far side has not seen the
        request yet, and whatever its line reads now is last cycle's answer.
        See `clear_hold_s` in `DEFAULT_TIMING`. After that the poll believes the
        input again — the state is the switch's LEVEL, nothing remembered.

        NO EDGE RULE. An idle level like `product_is_cleared` used to be barred
        from latching until its input had been seen LOW after the request, so
        "cleared" could only mean "came in and left". On a link that drops for
        seconds that is a race the poll can lose: 2026-10-06 09:37 the box went
        silent 0.26s after the discharge request, the gantry left in the 6.9s
        gap, and a low that had already happened was waited for for half an
        hour with Dout5 held. The ordering it protected is now said in run.yaml
        as levels — `wait_for: gantry_in_vision_box` before the decision, then
        `product_is_cleared` after it — and a level survives an outage: when the
        link comes back it is still there to be read.

        On a bench the stand-in gantry comes and goes in `ack_after_s`.
        """
        states = [state for state in states if state in self.states]
        if not states:
            return
        now = time.monotonic()
        # UNDER THE LOCK, and the poll's own latching is under the same one.
        #
        # Without it the two interleave: the poll reads `_blank_until`, finds
        # nothing blanked and decides to believe the line, THEN this runs and
        # clears it, THEN the poll latches on the decision it took before the
        # blank existed. The state comes back true inside the very window
        # `clear_hold_s` exists to hold it down, and the `wait_for` after this
        # request passes on the PREVIOUS part's acknowledge. Rare, because the
        # poll has to be mid-scan on that one input, and invisible when it
        # happens - the cycle simply runs a step early.
        with self._lock:
            for state in states:
                self.signals.clear(state)
                self._pending_inputs.pop(state, None)
                if hold_s > 0:
                    self._blank_until[state] = now + hold_s
                if state in self.idle_states and not self.real:
                    self._fake_answers.append(
                        (now + max(0.0, float(self.timing["ack_after_s"]) / self.speed),
                         (state,))
                    )

    def _read_state(self, state: str) -> bool:
        """A state this board owns, or one another board owns for a step's `clears:`."""
        if state in self.states:
            return self.signals.read(state)
        owner = self._runner.signal_source(state) if self._runner is not None else None
        return bool(owner is not None and owner.read_signal(state))

    def _scaled(self, seconds: float) -> float:
        """Wall-clock seconds this run should actually spend on `seconds`.

        In REAL mode, never scaled: a pulse is how long the gantry PLC needs to
        see a line, and a cylinder does not care what `--speed` says.

        In `fake` mode, divided by `speed`, like every other duration on a
        bench. There is no far side to see a 0.4 s pulse and no valve to settle,
        so holding the thread for one is pure wall-clock cost — a bench cycle
        that spent four real seconds inside emulated handshakes is a test suite
        that takes half an hour.
        """
        return float(seconds) if self.real else float(seconds) / self.speed

    def _fake_travel(self, command: Command) -> float:
        """How long an emulated motion or handshake takes.

        `travel_s` for a mechanism; `ack_after_s` for a command whose states are
        confirmed by an input in the real rig, because on a bench there is no
        far side to answer and `travel_s: 0` would latch it before the step
        after it had even started.
        """
        seconds = command.travel_s
        if not seconds:
            seconds = float(self.timing["ack_after_s"])
        return seconds / self.speed

    def _write(self, command: Command) -> None:
        """Drive the lines. What happens next is `pulse_s`'s to say.

        `pulse_s` is the handshake knob, in three shapes:

          0        LEVEL. The line is left where it was put — a valve.
          > 0      MOMENTARY. Held for one far-side scan and released here, so
                   the edge is one the gantry is guaranteed to see.
          `hold`   HELD UNTIL ANSWERED. Driven and left driven; this method
                   returns at once and `_release_held`, on the poll thread,
                   drops it when the acknowledge arrives. For a far side that
                   samples a level instead of catching an edge, and for one
                   whose scan is too irregular to trust a fixed pulse to.

        A command with more than one line drives them in the order its config
        file lists them, and `release_writes` brings them down in the opposite
        one. That order is the whole guarantee behind a flag written beside a
        request: see `gantry_ng_product_remove_request` in config/kg60_plc.yaml.
        """
        for address, value in command.writes.items():
            self._write_output(address, value, gap_s=self._scaled(command.command_gap_s))
        if command.holds_until_ack:
            self._arm_hold(command)
            return
        if command.pulse_s > 0:
            time.sleep(self._scaled(command.pulse_s))
            for address, value in command.release_writes:
                self._write_output(address, value, gap_s=0.0)

    def _arm_hold(self, command: Command) -> None:
        """Remember a line that must come down when the answer does."""
        deadline = time.monotonic() + self._scaled(command.ack_timeout_s)
        with self._lock:
            # Re-sending the same request re-arms it rather than queueing a
            # second entry that would drop the line under the new request.
            self._held = [item for item in self._held if item[1].name != command.name]
            self._held.append((deadline, command))
        self.log.info(
            "{} {} HELD until {} answers ({})",
            self.role, command.name, list(command.clears),
            "no timeout" if math.isinf(deadline) else f"or {command.ack_timeout_s}s",
        )

    def _release_held(self) -> None:
        """Drop every held request whose answer has come back, or which timed out.

        Runs on the poll thread, in both modes, so a held line is released by
        the same thing that noticed the acknowledge. The answer is every state
        in `clears`: those are exactly the acknowledges the far side raises for
        this request, and `clear_hold_s` has already kept the previous cycle's
        copy of them down long enough not to be mistaken for this one's.
        """
        now = time.monotonic()
        with self._lock:
            if not self._held:
                return
            still: list[tuple[float, Command]] = []
            done: list[tuple[Command, bool]] = []
            for deadline, command in self._held:
                if command.name in self._manual_holds:
                    still.append((deadline, command))
                    continue
                answered = all(self._read_state(state) for state in command.clears)
                if answered:
                    done.append((command, True))
                elif now >= deadline:
                    done.append((command, False))
                else:
                    still.append((deadline, command))
            self._held = still

        for command, answered in done:
            for address, value in command.release_writes:
                try:
                    self._write_output(address, value, gap_s=0.0)
                except KG60Error as error:
                    self.log.error(
                        "{} could not release {} Dout{} error={}",
                        self.role, command.name, address, error,
                    )
            if answered:
                self.log.info(
                    "{} {} released: {} answered", self.role, command.name,
                    list(command.clears),
                )
            else:
                # The line is dropped anyway. Leaving a request asserted after
                # the far side has plainly not answered is worse than dropping
                # it: the next cycle would re-assert a line that never went low
                # and the gantry would see no edge at all.
                self._report(
                    "hold_timeout",
                    f"{command.name} was held for {command.ack_timeout_s}s and "
                    f"{list(command.clears)} never came back; the line has been dropped",
                    severity="error", key=command.name, command=command.name,
                )

    def held_commands(self) -> list[str]:
        """Requests currently asserted and waiting for their answer."""
        with self._lock:
            return [command.name for _deadline, command in self._held]

    def manual_holds(self) -> list[str]:
        """Requests a person put up by hand, which only a person takes down."""
        with self._lock:
            return sorted(self._manual_holds)

    def assert_command(self, name: str) -> dict[str, Any]:
        """Drive a command's lines and KEEP them up until `release` drops them.

        `send()` obeys the command's own `pulse_s`: a fixed pulse falls again on
        its own, and `pulse_s: hold` falls when the far side answers or
        `ack_timeout_s` runs out. Both are right inside a cycle and neither is
        what a maintenance engineer testing a wire wants — they want the line UP
        while they go and put a meter on it, and down when they say so.

        So this writes the same outputs `send()` would and registers the command
        as held with NO deadline. Nothing drops it but `release()`, which is the
        same button that put it up.

        Interlocks and `requires:` are deliberately not checked: this is the
        maintenance path, and the panel has already asked.
        """
        command = self.commands.get(str(name))
        if command is None:
            raise KG60Error(f"{name!r} is not a {self.role} command")
        for address, value in command.writes.items():
            self._write_output(address, bool(value),
                               gap_s=self._scaled(command.command_gap_s))
        with self._lock:
            self._held = [item for item in self._held if item[1].name != command.name]
            # `inf` so the poll thread never times it out, and `_manual_holds`
            # so it does not drop when the far side answers either. Both matter:
            # a line put up by hand comes down by hand, and an engineer with a
            # meter on it should not have it vanish because the gantry replied.
            self._held.append((math.inf, command))
            self._manual_holds.add(command.name)
        self.log.info("{} {} asserted and HELD until released by hand",
                      self.role, command.name)
        return {"asserted": command.name, "writes": len(command.writes)}

    def release(self, name: str = "", by: str = "hand") -> list[str]:
        """STOP SENDING a held request. Returns what was dropped.

        A `pulse_s: hold` request stays asserted until the far side answers or
        its `ack_timeout_s` runs out — which is right in a cycle and wrong on a
        bench, where somebody has just pulsed `gantry_input_product_request` at
        a gantry that is switched off and now has a line stuck up with minutes
        to run. Waiting out the timeout is not a way to test the NEXT request,
        because re-sending only re-arms the same hold.

        So this drops it the same way `_release_held` does — the command's own
        `release_writes`, so a request with an NG flag beside it drops both in
        the right order — and takes it off the held list. `name` empty releases
        every one of them.

        Not a silent no-op when nothing is held: the empty list IS the answer,
        and a panel showing "nothing to release" is what tells an operator the
        line they are looking at is up for some other reason.

        `by` is who dropped it, for the log: "hand" from the panel, the command
        name from a `releases:` command, "halt" when a halted cycle withdraws
        everything it was asking for.
        """
        wanted = str(name or "")
        with self._lock:
            keep: list[tuple[float, Command]] = []
            dropping: list[Command] = []
            for deadline, command in self._held:
                if not wanted or command.name == wanted:
                    dropping.append(command)
                else:
                    keep.append((deadline, command))
            self._held = keep
            for command in dropping:
                self._manual_holds.discard(command.name)

        released: list[str] = []
        for command in dropping:
            for address, value in command.release_writes:
                try:
                    self._write_output(address, value, gap_s=0.0)
                except KG60Error as error:
                    self.log.error(
                        "{} could not release {} Dout{} error={}",
                        self.role, command.name, address, error,
                    )
            released.append(command.name)
            self.log.info("{} {} released by {}", self.role, command.name, by)
        return released

    def _write_output(self, address: int, value: bool, gap_s: float = 0.0) -> None:
        address = int(address)
        # Hold off until the far side has had time to see the previous level on
        # this same line. Doing it here rather than in `_write` covers
        # `set_output()` from a panel as well.
        if gap_s > 0:
            with self._lock:
                last = self._output_written_at.get(address, 0.0)
            remaining = (last + gap_s) - time.monotonic()
            if remaining > 0:
                time.sleep(remaining)

        device = self._device
        if device is None:
            if self.real and self._opened:
                raise KG60Error(f"the {self.role} link is closed")
            self.log.debug("{} fake write Dout{}={}", self.role, address, value)
        else:
            try:
                ok = bool(device.write_output(address, bool(value)))
            except Exception as error:
                raise KG60Error(f"Dout{address}={value} failed: {error}") from error
            if not ok:
                raise KG60Error(f"Dout{address}={value} was rejected by the board")
        with self._lock:
            self._output_cache[address] = bool(value)
            self._output_written_at[address] = time.monotonic()

    def set_output(self, target: str | int, value: bool) -> bool:
        """Drive one output by mapped name or raw address. For panels and tests."""
        point = self.outputs.get(str(target))
        address = point.address if point is not None else int(target)
        self._write_output(
            address, bool(value), gap_s=self._scaled(float(self.timing["command_gap_s"]))
        )
        return True

    # ----------------------------------------------------------------- polling

    def _confirmed_by_input(self, state: str) -> bool:
        """True when an input, not a timer, decides this state.

        Only ever in real mode: in `fake` there is no line to read, so a mapped
        input is a description of the rig rather than a source of truth, and
        every state falls back to a timer. Without this, a bench run of a fully
        instrumented config would wait forever.
        """
        return self.real and any(point.signal == str(state) for point in self.inputs.values())

    def _start_poller(self) -> None:
        if self._poller is not None and self._poller.is_alive():
            return
        self._poller = threading.Thread(
            target=self._poll_loop, name=f"{self.role}-poll", daemon=True
        )
        self._poller.start()

    def _silence_is_explained(self, blind_since: float) -> bool:
        """Did a coil transition just before the board stopped answering?

        Caller holds `self._lock`. `blind_since` is the last good read: the
        silence began there, and the write that explains it lands just before
        it, because the board keeps answering for about half a second after the
        coil moves.
        """
        written_at = self._last_output_write_at
        if written_at <= 0.0:
            return False
        return written_at >= blind_since - self.COIL_DISTURBANCE_WINDOW_S

    @property
    def poll_outage_grace_s(self) -> float:
        """Seconds of unreadable inputs before it is worth reporting."""
        raw = self.timing.get("ack_timeout_s", DEFAULT_TIMING["ack_timeout_s"])
        # `ack_timeout_s: none` is legal and means a wait may take as long as
        # it takes — config/kg60_plc.yaml uses it for a far side allowed to be
        # slow. There is no step deadline to derive from, so fall back to the
        # floor rather than waiting forever to mention a dead board.
        if _is_hold(raw):
            return self.POLL_OUTAGE_GRACE_MIN_S
        try:
            ack = float(raw)
        except (TypeError, ValueError):
            return self.POLL_OUTAGE_GRACE_MIN_S
        return max(self.POLL_OUTAGE_GRACE_MIN_S, ack * self.POLL_OUTAGE_GRACE_FRACTION)

    @staticmethod
    def _accepts_attempts(device: Any) -> bool:
        """Does this driver's `read_inputs` take an `attempts` override?"""
        reader = getattr(device, "read_inputs", None)
        if reader is None:
            return False
        try:
            return "attempts" in inspect.signature(reader).parameters
        except (TypeError, ValueError):
            return False

    def _poll_loop(self) -> None:
        while not self._stop.is_set():
            try:
                if self.real:
                    self._poll_once()
                self._due_latches()
                # After the latching, never before: a request held until its
                # acknowledge must see the acknowledge this poll just believed.
                self._release_held()
            except Exception:
                self.log.exception("{} poll loop error", self.role)
            self._stop.wait(self.poll_interval_s)

    def _poll_once(self, report: bool = False) -> dict[str, bool] | None:
        """One read of the inputs, debounced, mirrored into the signal bus.

        This is what makes a `wait_for` honest in real mode: the state is true
        because the line is closed, and it goes false again on its own when the
        mechanism leaves the limit or the gantry drops its acknowledge. Nothing
        has to remember to clear it.
        """
        device = self._device
        if device is None or not self.inputs:
            # No inputs mapped is not an error, it is a rig whose states come
            # from `travel_s`. Reading the register anyway would put a Modbus
            # round trip on the wire every poll interval for nothing.
            return None
        # The link is DOWN and the supervisor is already reconnecting: say
        # nothing and come back in `poll_interval_s`.
        #
        # This is not the same event as "the board did not answer". A failed
        # transaction closes the socket, and the reconnect behind it takes
        # about 0.7s (a 0.5s supervisor tick plus the board's 0.2s settle) --
        # roughly seven polls. With a single attempt and no delay a poll cannot
        # bridge that gap, so each of those seven logged an error and counted
        # as an input failure, and one real fault became a run of them. That is
        # what put "the inputs are not answering" on the screen continuously.
        # The link going down is reported by the connection manager already;
        # repeating it once per poll tells the operator nothing new.
        linked = True
        is_connected = getattr(device, "is_connected", None)
        if callable(is_connected):
            try:
                linked = bool(is_connected())
            except Exception:
                linked = True          # cannot tell: try the read and find out

        addresses = [point.address for point in self.inputs.values()]
        raw = None
        try:
            if not linked:
                # Skip the READ, but not the duration check below. A link that
                # is down for a moment is the reconnect and says nothing; a
                # link that is down for good still has to raise the fault, or a
                # dead board would now be silent here — which is what an
                # unconditional early return would have caused.
                raise _LinkDown
            # A SMALL budget of its own — see DEFAULT_POLL_RETRIES.
            #
            # The retry is not really a retry: it is what RECONNECTS. A failed
            # transaction closes the socket, and the next attempt reopens it
            # and reads again, so one lost frame recovers inside the poll and
            # the operator never hears about it. Taking that away is what put a
            # permanent fault on the panel. The command budget is not the
            # answer either — seven attempts is 13.5s with every limit switch
            # unreadable.
            raw = (
                device.read_inputs(addresses, attempts=self.poll_retries)
                if self._poll_attempts_supported
                else device.read_inputs(addresses)
            )
        except _LinkDown:
            raw = None
        except Exception as error:
            raw = None
            self.log.debug("{} input read raised error={}", self.role, error)
        if raw is None:
            now = time.monotonic()
            with self._lock:
                self._poll_errors += 1
                consecutive = self._poll_errors
                if not self._poll_ok_at:
                    self._poll_ok_at = now          # first poll of the run
                blind_for = now - self._poll_ok_at
                # REPORT ON DURATION, NOT ON A COUNT.
                #
                # A count means nothing once the poll rate can change: at 10Hz
                # "the first failure" is a single lost frame, which the next
                # poll 0.1s later almost always recovers from, and shouting
                # CRITICAL about it put a permanent alarm on the operator's
                # screen for a fault that never affected a `wait_for`.
                #
                # What actually hurts is the inputs being unreadable for long
                # enough that a step waiting on a switch notices. So that is
                # what is measured: how long since the last GOOD read.
                explained = self._silence_is_explained(self._poll_ok_at)
                grace = (
                    self.poll_outage_grace_s if explained
                    else min(self.poll_outage_grace_s, self.POLL_OUTAGE_GRACE_FAST_S)
                )
                due = report or (
                    blind_for >= grace
                    and now - self._poll_error_reported_at >= self.POLL_ERROR_REPORT_INTERVAL_S
                )
                if due:
                    self._poll_error_reported_at = now
            if due:
                self._report(
                    "input_read_failed",
                    f"the {self.role} inputs have not answered for {blind_for:.1f}s; every "
                    "wait_for on one of its states will time out until they do",
                    severity="critical", key="inputs", consecutive=consecutive,
                )
            return None

        with self._lock:
            # `had_errors` gates the all-clear, so it must only be true when a
            # fault was actually announced. A couple of lost frames that never
            # reached the grace period were never reported and need no resolve.
            had_errors = self._poll_error_reported_at > 0.0
            self._poll_errors = 0
            self._poll_error_reported_at = 0.0
            self._poll_ok_at = time.monotonic()
            self._last_poll = time.time()
            self._input_cache = {int(address): bool(value) for address, value in raw.items()}
        if had_errors:
            self._resolved("input_read_failed", key="inputs")

        now = time.monotonic()
        states: dict[str, bool] = {}
        # The wire read is done and is NOT held under the lock - a command must
        # never queue behind a Modbus round trip. Deciding and latching is,
        # because `send()` clears and blanks under the same lock and the two
        # interleaving is what let a stale acknowledge back through.
        with self._lock:
            for point in self.inputs.values():
                if not point.signal:
                    continue
                value = point.value(bool(raw.get(point.address, False)))
                states[point.signal] = value
                if point.signal not in self.states:
                    continue
                if not self._debounced(point, value, now):
                    continue
                if value:
                    self.signals.set(point.signal)
                else:
                    self.signals.clear(point.signal)
        return states

    def _debounced(self, point: Point, value: bool, now: float) -> bool:
        """True once `value` has held for this input's debounce window.

        Two windows, in order. `clear_hold_s` blanks the input entirely for a
        moment after the command that cleared it, so last cycle's acknowledge —
        which the far side has not dropped yet — cannot answer this cycle's
        request. `debounce_s` then requires the new value to hold: a gantry line
        read mid-scan, and a limit switch bouncing on contact, both look like a
        one-poll blip, and believing one costs a part because the step after the
        `wait_for` starts while the mechanism is still moving.

        Both default to 0, which believes every poll immediately.
        """
        blanked = self._blank_until.get(point.signal, 0.0)
        if blanked:
            if now < blanked:
                return False
            self._blank_until.pop(point.signal, None)

        window = point.debounce_s
        if window <= 0 or point.signal not in self._read_since_open:
            self._read_since_open.add(point.signal)
            self._pending_inputs.pop(point.signal, None)
            return True
        if self.signals.read(point.signal) == value:
            # Already where it should be; nothing to confirm.
            self._pending_inputs.pop(point.signal, None)
            return True
        candidate, since = self._pending_inputs.get(point.signal, (None, 0.0))
        if candidate is not value:
            self._pending_inputs[point.signal] = (value, now)
            return False
        if now - since < window:
            return False
        self._pending_inputs.pop(point.signal, None)
        return True

    def _due_latches(self) -> None:
        """Latch the states no input confirms, once their travel time is up.

        Assumed, and logged as such. A rig with limit switches on everything
        never reaches this; one without gets the same step list, with a weaker
        claim behind it.
        """
        now = time.monotonic()
        with self._lock:
            due = [item for item in self._assumed if item[0] <= now]
            self._assumed = [item for item in self._assumed if item[0] > now]
        for _deadline, command in due:
            assumed = [
                state for state in command.sets
                if state in self.states and not self._confirmed_by_input(state)
            ]
            if not assumed:
                continue
            self.signals.set(*assumed)
            self.log.debug(
                "{} assumed {} after {}s (no input mapped) states={}",
                self.role, command.name, command.travel_s, assumed,
            )

        with self._lock:
            answers = [item for item in self._fake_answers if item[0] <= now]
            self._fake_answers = [item for item in self._fake_answers if item[0] > now]
        for _deadline, states in answers:
            self.signals.set(*[state for state in states if state in self.states])
            self.log.debug("Fake {} answers with {}", self.role, list(states))

    # ---------------------------------------------------------------- signals

    def wait_for(self, signal: str, timeout: float | None = None) -> bool:
        """`core.signals.SignalSource`, for `SequenceRunner.register_signals`.

        The switch's LEVEL, and only a fresh one. A state an input decides is
        believed only while the poll is actually reading the board: during an
        outage it still holds the value from before the link went quiet, and
        passing a wait on that would start the next step on a switch that may
        have changed meanwhile. So a true value older than `input_fresh_s`
        waits for the next good read and is decided on that. Nothing is
        remembered across it — no edge, no latch — only "is it true now".

        `timeout=0` answers at once, under the same rule.
        """
        signal = str(signal)
        if not self._confirmed_by_input(signal):
            return self.signals.wait_for(signal, timeout=timeout)
        deadline = None if timeout is None else time.monotonic() + max(0.0, float(timeout))
        while True:
            remaining = None if deadline is None else max(0.0, deadline - time.monotonic())
            if not self.signals.wait_for(signal, timeout=remaining):
                return False
            age = self._input_age_s()
            if age <= self._input_fresh_s:
                return True
            now = time.monotonic()
            if now - self._stale_noted.get(signal, -math.inf) >= 5.0:
                self._stale_noted[signal] = now
                self.log.warning(
                    "{} {} reads true, but from {:.1f}s ago - the inputs are not "
                    "answering. Waiting for a fresh read before believing it.",
                    self.role, signal, age,
                )
            if deadline is not None and time.monotonic() >= deadline:
                return False
            nap = self.poll_interval_s
            if deadline is not None:
                nap = min(nap, max(0.0, deadline - time.monotonic()))
            time.sleep(nap)

    @property
    def _input_fresh_s(self) -> float:
        return max(self._scaled(float(self.timing["input_fresh_s"])), 3 * self.poll_interval_s)

    def _input_age_s(self) -> float:
        """Seconds since the poll last read this board successfully."""
        with self._lock:
            ok_at = self._poll_ok_at
        return math.inf if not ok_at else max(0.0, time.monotonic() - ok_at)

    def signal_stale(self, signal: str) -> bool:
        """True when a switch decides this state and the switch is not being read.

        Real mode only: the inputs have not answered for longer than
        `input_fresh_s` (or never have, on this connection), so the latched
        value is history, not the cover. A panel shows "no signal" for it
        rather than whatever was true when the link went quiet.
        """
        return self._confirmed_by_input(str(signal)) and self._input_age_s() > self._input_fresh_s

    def read_signal(self, signal: str) -> bool:
        """The state now. A switch's state only while the switch is being read.

        The same rule as `wait_for`: a stale True is not believed, so nothing
        that reads this — the maintenance tiles, a held request on the other
        board waiting for this one's switch — acts on a value from before the
        link went quiet. `signal_stale` says which reads those were.
        """
        signal = str(signal)
        if self.signal_stale(signal):
            return False
        return self.signals.read(signal)

    # ------------------------------------------------------------- inspection

    def read_inputs(self) -> dict[str, bool] | None:
        """Fresh logical input states, keyed by mapped name. None on a read failure."""
        if not self.real:
            return {
                name: self.signals.read(point.signal) if point.signal else False
                for name, point in self.inputs.items()
            }
        self._poll_once()
        with self._lock:
            cache = dict(self._input_cache)
        if not cache:
            return None
        return {
            name: point.value(bool(cache.get(point.address, False)))
            for name, point in self.inputs.items()
        }

    def read_outputs(self, live: bool = True) -> dict[str, bool] | None:
        """Output levels, from the board when `live` and it is reachable.

        The cache answers when the board is not asked, and it is what was
        WRITTEN — which is the coil, not the cylinder. A valve that is energised
        and a cover that arrived are two different questions; the second one is
        `read_inputs()`.
        """
        device = self._device
        if live and device is not None:
            try:
                raw = device.read_outputs([point.address for point in self.outputs.values()])
            except Exception as error:
                self.log.debug("{} output read raised error={}", self.role, error)
                raw = None
            if raw is not None:
                with self._lock:
                    self._output_cache.update({int(a): bool(v) for a, v in raw.items()})
                return {
                    name: bool(raw.get(point.address, False))
                    for name, point in self.outputs.items()
                }
        with self._lock:
            cache = dict(self._output_cache)
        return {name: cache.get(point.address, False) for name, point in self.outputs.items()}

    def state(self) -> dict[str, Any]:
        """The whole picture, in one dict: what the dashboard should ask for."""
        with self._lock:
            return {
                "role": self.role,
                "mode": self.mode,
                "enabled": self.enabled,
                "opened": self._opened,
                "connected": self.connected,
                "ip": self.settings.get("ip", getattr(self._device, "ip", "")),
                "port": self.settings.get("port", getattr(self._device, "port", "")),
                "outputs": {
                    name: self._output_cache.get(point.address, False)
                    for name, point in self.outputs.items()
                },
                "inputs": {
                    name: point.value(bool(self._input_cache.get(point.address, False)))
                    for name, point in self.inputs.items()
                },
                "signals": self.signals.snapshot(),
                "commands": sorted(self.commands),
                "timing": dict(self.timing),
                "last_command": self._last_command,
                "commands_sent": self._commands_sent,
                "errors": self._errors,
                "poll_errors": self._poll_errors,
                "last_poll_age_s": (
                    round(time.time() - self._last_poll, 3) if self._last_poll else None
                ),
            }

    def summary(self) -> str:
        """One line for a log or a status bar."""
        state = self.state()
        if not state["enabled"]:
            return f"{self.role} off"
        return (
            f"{self.role} {state['mode']} connected={state['connected']} "
            f"outputs={state['outputs']} inputs={state['inputs']}"
        )

    def __enter__(self) -> "KG60Service":
        self.open()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    def __repr__(self) -> str:
        return f"<KG60Service {self.role} {self.mode} commands={len(self.commands)} opened={self._opened}>"


__all__ = [
    "COMMAND_TIMING_KEYS",
    "DEFAULT_DRIVER_PATH",
    "DEFAULT_ROLE",
    "DEFAULT_TIMING",
    "DRIVER_CLASS",
    "DRIVER_MODULE",
    "MODE_FAKE",
    "MODE_OFF",
    "MODE_REAL",
    "NUM_DIN",
    "NUM_DOUT",
    "Command",
    "KG60Error",
    "KG60Service",
    "Point",
    "commands_from_config",
    "points_from_config",
    "timing_from_config",
]
