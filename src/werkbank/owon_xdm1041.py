"""Thin serial driver for the Owon XDM1041 bench DMM.

The XDM1041 presents as a USB CDC virtual COM port and speaks a SCPI-like
command set terminated with newline. The exact spelling of the "read the
measurement" command varies a little between firmware revisions, so this
driver keeps a small fallback chain and `python -m werkbank.instruments` can
be used to confirm which one your unit answers.

Role: the trusted-measurement side of a bench setup. It reads; it never
actuates.

Dialect as answered by firmware V4.5.0, and where it differs from OWON's
XDM1000 programming manual and the community guide: docs/owon-xdm1041-scpi.md.
"""

import re
import time

import serial  # pyserial
from serial.tools import list_ports


# Candidate SCPI queries that return the primary DC-volts reading, most
# standard first. discover_instruments.py probes this same list.
VDC_READ_CANDIDATES = (
    "MEAS:VOLT:DC?",
    "MEASure:VOLTage:DC?",
    "MEAS?",
    "READ?",
    "FETC?",
    "VAL1?",
)

RATES = ("S", "M", "F")          # slow / medium / fast, as V4.5.0 answers
STALL_S = 4.0                    # K-type CJC refresh on old firmware: ~3 s silent

_FLOAT_RE = re.compile(r"[-+]?\d*\.?\d+(?:[eE][-+]?\d+)?")


def parse_float(response: str):
    """Pull the first float out of an instrument response, or None.

    Handles bare numbers, scientific notation (+2.877000E-01), and
    responses that carry trailing units/labels.
    """
    if not response:
        return None
    m = _FLOAT_RE.search(response)
    return float(m.group(0)) if m else None


def decode_display(raw: bytes) -> str:
    """Decode a display-formatted reply (MEAS:SHOW?, RANGE?).

    Unit symbols come as GBK double bytes (0xA6B8 = Ω, 0xA1E6 = ℃,
    0xA848 = ℉); micro is 0xAACC, which GBK does not map, so it becomes
    'u' -- the spelling the meter itself uses for uA.
    """
    return raw.replace(b"\xaa\xcc", b"u").decode("gbk", errors="replace").strip()


def find_ports():
    """Return a list of (device, description, hwid) for all serial ports."""
    return [(p.device, p.description, p.hwid) for p in list_ports.comports()]


class OwonXDM1041:
    def __init__(self, port, baudrate=115200, timeout=2.0, read_cmd=None):
        # USB-CDC ignores the baud rate, but pyserial still wants a value.
        self.ser = serial.Serial(port, baudrate, timeout=timeout)
        time.sleep(0.2)
        self.ser.reset_input_buffer()
        self.ser.reset_output_buffer()
        self._read_cmd = read_cmd  # if known; else resolved on first read

    # --- low level -------------------------------------------------------
    def write(self, cmd, settle=0.05):
        self.ser.write((cmd + "\n").encode("ascii"))
        self.ser.flush()
        if settle:
            time.sleep(settle)

    def query(self, cmd, settle=0.1):
        self.write(cmd, settle=0)
        time.sleep(settle)
        return self.ser.readline().decode("ascii", errors="replace").strip()

    # --- high level ------------------------------------------------------
    def idn(self):
        return self.query("*IDN?")

    def configure_vdc(self, vrange=None):
        """Put the meter into DC-volts mode.

        `vrange`: None = the default (5 V, auto range); 'AUTO'; or a full
        scale in volts (0.05, 0.5, 5, 50, 500, 1000) for a FIXED range,
        which is then checked (AUTO? must read 0). A fixed range is what a
        long log wants: an auto-range switch mid-run is a step in the data.
        """
        self.write(f"CONF:VOLT:DC {vrange if vrange is not None else ''}".strip())
        time.sleep(0.3)
        self._check_fixed(vrange)

    def _check_fixed(self, vrange):
        if vrange is not None and str(vrange).upper() != "AUTO":
            got = self._readback("AUTO?", "0")
            if got != "0":
                raise RuntimeError(f"range {vrange!r} not taken: AUTO? says {got!r}")

    def is_auto(self):
        """True if auto range is on (AUTO?)."""
        return self.query("AUTO?").strip() == "1"

    def auto_range(self):
        """Turn auto range on (for the present function)."""
        self.write("AUTO", settle=0.3)

    def range_text(self):
        """The range as the display shows it, e.g. '5 V', '50 kΩ', 'KITS90'.
        Not answered in diode and continuity mode."""
        self.write("RANGE?", settle=0.1)
        return decode_display(self.ser.readline())

    def display(self):
        """The main reading formatted as displayed, WITH its unit (MEAS:SHOW?)."""
        self.write("MEAS:SHOW?", settle=0.1)
        return decode_display(self.ser.readline())

    def _readback(self, cmd, want, timeout=5.0):
        """Query `cmd` until it answers `want` (case-insensitive) or `timeout`
        runs out; returns the last answer. After a rate, range or function
        change the meter DROPS queries for a while (a RATE change: up to
        ~3 s, measured on V4.5.0), so one empty answer is not a refusal.
        Stale input is cleared before each retry."""
        t_end = time.time() + timeout
        while True:
            got = self.query(cmd).strip()
            if got.upper() == want.upper() or time.time() > t_end:
                return got
            time.sleep(0.2)
            self.ser.reset_input_buffer()

    def rate(self):
        """The measuring rate: 'S', 'M' or 'F'."""
        return self.query("RATE?").strip()

    def set_rate(self, rate):
        """Set the measuring rate, 'S' (slow, finest), 'M' or 'F', and check it.

        The rate is global, but the meter ignores RATE while it is in
        temperature mode -- set it before configure_temperature(). OWON's
        programming manual spells slow 'L'; V4.5.0 ignores 'L' and takes 'S',
        so 'L' is accepted here and sent as 'S'.
        """
        r = {"L": "S"}.get(rate.upper(), rate.upper())
        if r not in RATES:
            raise ValueError(f"rate must be one of {RATES}, got {rate!r}")
        if self.function() == "TEMP":
            raise RuntimeError("RATE is ignored in temperature mode; set it in another function first")
        self.write(f"RATE {r}", settle=1.0)
        got = self._readback("RATE?", r)
        if got != r:
            raise RuntimeError(f"rate {r!r} not taken: RATE? says {got!r}")

    def remote(self, lock=True):
        """Lock (SYST:REM) or unlock (SYST:LOC) the front panel. Remote
        commands work either way; locking keeps a hand off a long log."""
        self.write("SYST:REM" if lock else "SYST:LOC", settle=0.1)

    def _resolve_read_cmd(self):
        """Find a read command this firmware actually answers with a number."""
        for cmd in VDC_READ_CANDIDATES:
            if parse_float(self.query(cmd)) is not None:
                self._read_cmd = cmd
                return cmd
        raise RuntimeError(
            "No known DC-volts read command returned a number. "
            "Run discover_instruments.py to inspect the raw responses."
        )

    def resolve_read_cmd(self):
        """Determine (and cache) which read command this firmware answers.

        Called lazily by read_vdc(); call it explicitly if you want to know
        the resolved command up front (e.g. to log it before a run starts).
        """
        return self._read_cmd or self._resolve_read_cmd()

    def configure_resistance(self, vrange=None):
        """Put the meter into 2-wire resistance mode.

        Lead resistance is included, which is ~0.2 Ω on typical probes. On a
        100 Ω reference resistor that is 0.2 % and can simply be subtracted
        after shorting the probes; on anything of ohm order it would dominate,
        so do not use this mode to measure a shunt.
        """
        self.write(f"CONF:RES {vrange if vrange is not None else ''}".strip())
        time.sleep(0.5)     # range hunting is slower than on volts
        self._check_fixed(vrange)

    def function(self):
        """The active function as the meter names it: 'VOLT', 'RES', 'TEMP', ..."""
        return self.query("FUNC?").strip().strip('"')

    def configure_temperature(self, sensor="KITS90", unit="C", settle=1.5):
        """Put the meter into temperature mode for `sensor`.

        On firmware V4.5.0 the thermocouple types sit under the RTD node:
        `CONF:TEMP:RTD KITS90` selects a K-type thermocouple (ITS-90 table)
        and `TEMP:RTD:TYPE?` reads it back; `CONF:TEMP:THER ...` is not
        answered. Verified by reading both back, so a firmware that files it
        elsewhere raises here instead of silently measuring volts.

        The reading is in the unit the meter displays (degrees C as shipped).
        Cold-junction compensation uses the meter's own temperature, and a
        thermocouple-to-banana adapter adds junctions at the terminals, so an
        absolute offset of 1-2 K is normal; changes are good to a few 10 mK.
        `sensor`: KITS90 (K-type) or PT100; `unit`: C, F or K.

        Two quirks handled here: with the display set to show the raw
        measurement only (TEMP:RTD:SHOW MEAS), MEAS? stops updating -- so
        that setting is moved to ALL; and with KITS90 the meter refreshes its
        cold-junction reference -- on V4.5.0 a ~0.5 s slow reply every ~60 s,
        on older firmware a ~3 s silence every ~10 min with queued replies,
        which read_value() resynchronises after.
        """
        self.write(f"CONF:TEMP:RTD {sensor}", settle=settle)
        func, kind = self.function(), self.query("TEMP:RTD:TYPE?").strip()
        if func != "TEMP" or kind.upper() != sensor.upper():
            raise RuntimeError(f"temperature mode not taken: FUNC? {func!r}, "
                               f"TEMP:RTD:TYPE? {kind!r} (wanted TEMP / {sensor})")
        self.write(f"TEMP:RTD:UNIT {unit}", settle=0.2)
        got = self._readback("TEMP:RTD:UNIT?", unit)
        if got.upper() != unit.upper():
            raise RuntimeError(f"temperature unit {unit!r} not taken: {got!r}")
        if self.query("TEMP:RTD:SHOW?").strip().upper() == "MEAS":
            self.write("TEMP:RTD:SHOW ALL", settle=0.2)

    def read_value(self):
        """Read in whatever mode the meter is currently in.

        The resolved read command (`MEAS?` and friends) returns the present
        measurement regardless of function, so the same command serves volts
        and ohms. Only the interpretation differs, which is the caller's job.
        """
        if self._read_cmd is None:
            self._resolve_read_cmd()
        val = parse_float(self.query(self._read_cmd))
        if val is None:
            # A stall (the K-type CJC refresh): the meter QUEUES the replies
            # and sends them when it is back, so a naive retry reads the
            # previous reading and stays one behind from then on. Wait the
            # stall out, drop whatever arrived, ask again.
            time.sleep(STALL_S)
            self.ser.reset_input_buffer()
            val = parse_float(self.query(self._read_cmd))
        if val is None:
            # firmware hiccup — re-resolve once
            self._resolve_read_cmd()
            val = parse_float(self.query(self._read_cmd))
        return val

    def read_vdc(self):
        """Return the present DC voltage as a float (volts)."""
        return self.read_value()

    def read_temperature(self):
        """The present temperature (after configure_temperature)."""
        return self.read_value()

    def close(self):
        try:
            self.ser.close()
        except Exception:
            pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    @classmethod
    def autodetect(cls, exclude=(), timeout=2.0):
        """Find the Owon by *IDN? (not by COM number) and open it.

        Returns (instrument, Detected). Raises if not found. `exclude` is a
        list of ports to leave untouched (e.g. a parallel project's port).
        """
        from .instruments import find_owon
        d = find_owon(exclude=exclude)
        if d is None:
            raise RuntimeError(
                "Owon XDM1041 not found on any serial port. "
                "Is it connected? Run instruments.py to see what's on the bus."
            )
        return cls(d.port, baudrate=d.baud, timeout=timeout), d
