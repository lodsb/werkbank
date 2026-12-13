"""The OWON XDM1041 dialect, as firmware V4.5.0 answers it. No instrument.

Pins what was measured on a unit on 2026-12-13 (docs/owon-xdm1041-scpi.md):
- `CONF:TEMP:RTD KITS90` selects a K-type thermocouple; FUNC? -> "TEMP";
- RATE takes S/M/F (not the manual's L) and is ignored in TEMP mode;
- AUTO? reads 0 after CONF with a fixed range;
- during a stall (older firmware) the meter QUEUES replies: a retry must
  drop them, or every later read is one behind.

    python -m pytest tests      or      python tests/test_owon_dialect.py
"""
import werkbank.owon_xdm1041 as owon
from werkbank.owon_xdm1041 import OwonXDM1041, decode_display


class FakeMeter:
    """A serial port with a small XDM1041 behind it."""
    def __init__(self, take_temp=True, stall_once=False):
        self.take_temp, self.stall_once = take_temp, stall_once
        self.func, self.kind, self.unit, self.show = '"VOLT"', "KITS90", "C", "MEAS"
        self.rate, self.auto, self.reading = "S", "1", "1.874000E+01"
        self.queue, self.sent = [], []

    def write(self, data):
        cmd = data.decode("ascii").strip()
        self.sent.append(cmd)
        word, _, arg = cmd.partition(" ")
        if word == "CONF:TEMP:RTD" and self.take_temp:
            self.func, self.kind = '"TEMP"', arg
        elif word == "CONF:VOLT:DC":
            self.func, self.auto = '"VOLT"', "1" if arg in ("", "AUTO") else "0"
        elif word == "RATE" and self.func != '"TEMP"' and arg in ("S", "M", "F"):
            self.rate = arg
        elif word == "TEMP:RTD:UNIT":
            self.unit = arg
        elif word == "TEMP:RTD:SHOW":
            self.show = arg
        replies = {"FUNC?": self.func, "TEMP:RTD:TYPE?": self.kind, "RATE?": self.rate,
                   "AUTO?": self.auto, "TEMP:RTD:UNIT?": self.unit,
                   "TEMP:RTD:SHOW?": self.show, "MEAS:VOLT:DC?": self.reading}
        if cmd in replies:
            if cmd == "MEAS:VOLT:DC?" and self.stall_once:
                self.stall_once = False
                self.queue.append(b"9.999000E+00\n")     # stale, delivered late
                self.queue.append(b"")                   # ...but this read times out first
                self.queue.reverse()
                return
            self.queue.append((replies[cmd] + "\n").encode())

    def flush(self):
        pass

    def readline(self):
        return self.queue.pop(0) if self.queue else b""

    def reset_input_buffer(self):
        self.queue.clear()


def meter(**kw):
    m = object.__new__(OwonXDM1041)      # no port is opened
    m.ser = FakeMeter(**kw)
    m._read_cmd = None
    return m


def test_temperature_mode():
    m = meter()
    m.configure_temperature(settle=0)
    assert m.ser.sent[0] == "CONF:TEMP:RTD KITS90"
    assert m.function() == "TEMP"
    assert m.ser.show == "ALL"           # SHOW MEAS freezes MEAS?: moved to ALL
    assert m.read_temperature() == 18.74


def test_temperature_refused_when_not_taken():
    m = meter(take_temp=False)
    try:
        m.configure_temperature(settle=0)
    except RuntimeError as e:
        assert "VOLT" in str(e)
    else:
        raise AssertionError("accepted a meter still in volts")


def test_rate():
    m = meter()
    m.set_rate("F"); assert m.rate() == "F"
    m.set_rate("L"); assert m.rate() == "S"          # the manual's spelling of slow
    m.configure_temperature(settle=0)
    try:
        m.set_rate("M")
    except RuntimeError as e:
        assert "temperature" in str(e)
    else:
        raise AssertionError("set a rate in TEMP mode, which the meter ignores")


def test_fixed_range_checked():
    m = meter()
    m.configure_vdc(5)
    assert not m.is_auto()
    m.ser.auto = "1"                                 # a meter that ignored it
    m.ser.write = (lambda orig: (lambda d: (orig(d), setattr(m.ser, "auto", "1"))))(m.ser.write)
    try:
        m.configure_vdc(5)
    except RuntimeError:
        pass
    else:
        raise AssertionError("a fixed range that did not take went unnoticed")


def test_stall_does_not_leave_reads_one_behind():
    owon.STALL_S = 0
    m = meter(stall_once=True)
    m._read_cmd = "MEAS:VOLT:DC?"
    assert m.read_value() == 18.74                   # not the stale 9.999
    assert m.read_value() == 18.74


def test_display_decoding():
    assert decode_display(b"21.108\xa1\xe6") == "21.108℃"
    assert decode_display(b"50 K\xa6\xb8") == "50 KΩ"
    assert decode_display(b"5 \xaa\xccF") == "5 uF"


if __name__ == "__main__":
    for name, f in list(globals().items()):
        if name.startswith("test_"):
            f(); print("ok ", name)
