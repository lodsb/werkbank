# OWON XDM1041: the SCPI dialect as the meter answers it

Measured on a unit with firmware **V4.5.0** (`*IDN?` →
`OWON,XDM1041,<serial>,V4.5.0,3`), USB-CDC, 115200, newline-terminated.

Two references exist, and they disagree in places:

- OWON's *XDM1000 Series Digital Multimeter Programming Manual*. It covers the
  whole family, with an XDM2041 as its example.
- TheHWcave's *OWON XDM1041 SCPI commands*. It's a community document for
  firmware V1.2.0 / 20210525, and it records quirks that OWON's manual doesn't
  ([github.com/TheHWcave/OWON-XDM1041](https://github.com/TheHWcave/OWON-XDM1041)).

Where the meter and a reference disagree, the meter wins. Each row below says
how it was checked.

## What the driver uses

| purpose | command | V4.5.0 | notes |
|---|---|---|---|
| identify | `*IDN?` | ✓ | |
| function | `FUNC?` | ✓ | quoted: `"VOLT"`, `"RES"`, `"TEMP"`, … |
| DC volts | `CONF:VOLT:DC [AUTO\|range]` | ✓ | no argument = 5 V auto |
| resistance | `CONF:RES [AUTO\|range]` | ✓ | 2-wire only |
| temperature | `CONF:TEMP:RTD KITS90\|PT100` | ✓ | K-type is under the **RTD** node; `CONF:TEMP:THER …` gets no answer |
| sensor type | `TEMP:RTD:TYPE?` | ✓ | `KITS90` |
| temperature unit | `TEMP:RTD:UNIT C\|F\|K`, `…?` | ✓ | |
| temperature display | `TEMP:RTD:SHOW TEMP\|MEAS\|ALL`, `…?` | ✓ | replies `All` |
| read | `MEAS?` | ✓ | plain float, no unit; in dual display, "main, sub" |
| read with unit | `MEAS:SHOW?` | ✓ | GBK bytes for the unit, see below |
| second display | `MEAS2?`, `FUNC2?` | ✓ | `NONe` when off |
| rate | `RATE S\|M\|F`, `RATE?` | ✓ | **`S`, not the manual's `L`**; global; **ignored in TEMP mode** |
| auto range | `AUTO`, `AUTO?` | ✓ | `AUTO?` reads 0 after a CONF with a fixed range |
| range | `RANGE?` | ✓ | display text (`5 V`); in TEMP it gives the sensor (`KITS90`) |
| front panel | `SYST:REM`, `SYST:LOC` | not checked | from both references |

## Quirks

- **K-type stalls.** The community guide (V1.2.0) says the meter refreshes
  its cold-junction reference every ~600 s and answers nothing for ~3 s,
  **queueing** the replies, so a client that simply retries ends up one
  reading behind from then on. **V4.5.0 does not do that**: polled at 2.5 Hz
  for 670 s (1641 queries), no reply was lost. Instead one reply every
  ~60 s takes ~0.5 s rather than ~0.1 s, probably the same refresh, shorter
  and more often. The driver's 2 s timeout covers it. `read_value()` still
  waits out a real stall, drops whatever arrived and asks again
  (`tests/test_owon_dialect.py`), in case another firmware does stall.
- **`TEMP:RTD:SHOW MEAS` freezes `MEAS?`** (community guide): the temperature
  it returns stops updating. `configure_temperature()` moves that setting to
  `ALL`.
- **Unit symbols are GBK double bytes:** `A6 B8` = Ω, `A1 E6` = ℃,
  `A8 48` = ℉. Micro is `AA CC`, which GBK doesn't map, but the meter writes
  `u` for µA anyway. See `decode_display()`.
- **After a `RATE` change, queries are dropped (not queued) for up to ~3 s.**
  Read back after 0.3 s and you get nothing. The driver waits 1 s and then
  retries the read-back for up to 5 s, clearing the input before each retry.
  A function or range change can also cost one empty answer.
- **`SYST:ERR?` returns nothing**, so an unknown command and an accepted one
  look the same from outside. That is why every setter reads its setting back.
- **Thermocouple absolute error:** cold-junction compensation and the adapter's
  junctions give a 1–2 K offset. Changes resolve to ~0.03 K at ~20 readings/s.
  Check the offset in ice water if it matters.
