"""Temperature mode on the OWON XDM1041. No instrument needed.

Pins what firmware V4.5.0 answers (2026-12-13, a K-type probe on an
adapter): `CONF:TEMP:RTD KITS90` selects the thermocouple, FUNC? then says
"TEMP" and TEMP:RTD:TYPE? says KITS90; MEAS? returns degrees.

    python -m pytest tests      or      python tests/test_owon_temperature.py
"""
from werkbank.owon_xdm1041 import OwonXDM1041


class FakeSerial:
    """Answers queries from a table; remembers what was configured."""
    def __init__(self, take_temp=True):
        self.take_temp = take_temp
        self.func, self.kind, self.line = '"VOLT"', "KITS90", b""
        self.sent = []

    def write(self, data):
        cmd = data.decode("ascii").strip()
        self.sent.append(cmd)
        if cmd.startswith("CONF:TEMP:RTD") and self.take_temp:
            self.func, self.kind = '"TEMP"', cmd.split()[-1]
        reply = {"FUNC?": self.func, "TEMP:RTD:TYPE?": self.kind,
                 "MEAS:VOLT:DC?": "1.874000E+01"}.get(cmd)
        self.line = (reply + "\n").encode() if reply is not None else b"\n"

    def flush(self):
        pass

    def readline(self):
        out, self.line = self.line, b""
        return out


def meter(**kw):
    m = object.__new__(OwonXDM1041)      # no port is opened
    m.ser = FakeSerial(**kw)
    m._read_cmd = None
    return m


def test_configure_and_read():
    m = meter()
    m.configure_temperature(settle=0)
    assert m.ser.sent[0] == "CONF:TEMP:RTD KITS90"
    assert m.function() == "TEMP"
    assert m.read_temperature() == 18.74


def test_refuses_when_mode_not_taken():
    m = meter(take_temp=False)
    try:
        m.configure_temperature(settle=0)
    except RuntimeError as e:
        assert "VOLT" in str(e)
    else:
        raise AssertionError("configure_temperature accepted a meter still in volts")


if __name__ == "__main__":
    test_configure_and_read()
    test_refuses_when_mode_not_taken()
    print("ok")
