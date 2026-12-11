# rf-test-harness

[![CI](https://github.com/AryaA94/rf-test-harness/actions/workflows/ci.yml/badge.svg)](https://github.com/AryaA94/rf-test-harness/actions/workflows/ci.yml)

A Python test automation harness for RF amplifiers. **All instruments and all
devices under test (DUTs) are simulated in software:** the signal generator and
spectrum analyzer are mock SCPI servers on local TCP sockets, and the
amplifiers are a numerical model. No real hardware was used, and no result here
describes a real part. The point of the project is the test software:
instrument drivers, measurement routines, limit checking, data logging,
statistics and reporting, built so that a bad reading is never reported as a
pass.

![Fleet report](docs/images/report.png)

## What is simulated and what is real

| Simulated (stand-ins for hardware) | Real software (what this project is about) |
|---|---|
| Signal generator and spectrum analyzer, speaking SCPI over TCP (`src/rftest/sim/`) | Drivers that talk to them through PyVISA / pyvisa-py, exactly as to LAN instruments (`src/rftest/drivers/`) |
| Amplifier model: gain ripple and roll-off, Rapp compression, harmonics, noise ([equations](docs/dut_model.md)) | Measurements: gain, flatness, P1dB search, harmonics with noise-floor check (`src/rftest/measurements.py`) |
| Unit-to-unit variation and injected faults | Limit file and validator, PASS / FAIL / ERROR evaluation with margins (`specs/`, `src/rftest/spec.py`, `src/rftest/suite.py`) |
| Link faults: dropped, late, garbled, truncated replies; device errors | Retry, resync and error-queue handling; tests proving faults never become a wrong pass |
| | SQLite data log, yield / Cp / Cpk statistics, histograms, HTML report, CLI, CI |

## Quickstart

```bash
git clone https://github.com/AryaA94/rf-test-harness.git
cd rf-test-harness
python -m venv .venv && . .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements-dev.txt -e .
rftest fleet --units 200 --report out/report.html
```

The last command starts the simulated bench, tests 200 simulated units, logs
every result to `out/fleet.db`, prints the statistics and writes the HTML
report to `out/report.html`. Run the test suite with `pytest`.

## Architecture

```
            rftest CLI / pytest RF suite
                       │
             suite.py  (test plan: steps → limits → PASS / FAIL / ERROR)
                       │
         measurements.py  (Station: gain, sweep, P1dB, harmonics)
                       │
   drivers/  SignalGenerator · SpectrumAnalyzer   ← range checks, read-back
                       │
             ScpiSession  ← strict parsing, *OPC?, SYST:ERR?, retry, resync
                       │
             VisaTransport (PyVISA, pyvisa-py backend)
                       │   TCPIP0::127.0.0.1::5025::SOCKET
   ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ┼ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─  TCP  ─ ─ ─ ─ ─
                       │
   sim/  InstrumentServer (+ FaultInjector)  ×2
         SimSignalGenerator ──► Amplifier model ──► SimSpectrumAnalyzer

   results ──► datalog.py (SQLite) ──► stats.py / plots.py ──► report.py (HTML)
```

```
src/rftest/
  sim/            scpi.py (SCPI parser, error queue), instruments.py, dut.py, rf.py, server.py
  drivers/        errors.py, transport.py, scpi.py (ScpiSession), instrument.py
  measurements.py Station, gain / flatness / P1dB / harmonic measurements
  spec.py         limit file loader and validator
  results.py      TestResult: value, limits, margin, status
  suite.py        test plan and the step runner
  datalog.py      SQLite schema and writer
  fleet.py        simulated production lot with seeded fault injection
  stats.py        yield, mean, std, Cp, Cpk, normality
  plots.py, report.py, templates/   histograms and HTML report
  cli.py          rftest run | fleet | stats | report
specs/amplifier.yaml   limits and test conditions
tests/unit/            parser, session logic, model, stats, data log (fakes, no sockets)
tests/integration/     drivers and measurements over real sockets, robustness, report
tests/rf/              production suite, parametrized over DUT serial numbers
```

## Test plan

Limits are in [`specs/amplifier.yaml`](specs/amplifier.yaml). They were chosen
for this project from the spread of the simulated units, not taken from a
datasheet.

| Test | How it is measured | Limit |
|---|---|---|
| `gain_center` | Tone at 2.0 GHz, −30 dBm in; gain = output − input | 19.0 to 21.0 dB |
| `gain_band` | Gain at 1.8, 2.0 and 2.2 GHz (per-frequency limits) | 18.5 to 21.5 dB at the edges |
| `gain_flatness` | 21-point frequency sweep 1.8 to 2.2 GHz, peak-to-peak gain | ≤ 0.8 dB |
| `op1db` | Gain at −30 dBm as reference; 1 dB input steps until compression ≥ 1 dB; bisection to a 0.05 dB bracket; linear interpolation | ≥ 14.5 dBm |
| `h2`, `h3` | Fundamental, then marker at 2f and 3f, at −15 dBm in; a harmonic within 6 dB of the adjacent noise floor is reported as an upper bound | ≤ −35 dBc, ≤ −48 dBc |

Run the production suite on chosen units, optionally with a fault and a data log:

```bash
pytest tests/rf -v --serials SN0001,SN0002,SN0003 --fault SN0003=excess_harmonics --db out/rf.db
```

## How the harness avoids silently passing

* **Strict parsing.** A reply must match the instrument's number format
  (`+1.50000000000E+09`). A reply cut in half, `+1.500000`, still parses as 1.5;
  the format check rejects it. SCPI's `9.91E37` "not a number" is rejected too.
* **Error queue after every setting.** `command()` sends `SETTING;*OPC?` and then
  drains `SYST:ERR?`; any entry raises. A refused setting (e.g. −222 out of
  range) is never followed by a measurement at the old setting.
* **Retry only what is safe to repeat,** and never `SYST:ERR?` (each read deletes
  an entry). After a timeout the session **resynchronises**: it writes a random
  token to `*ESE` and reads until the token comes back, so a late reply cannot be
  taken as the answer to the next query.
* **Completion waits sized to the operation.** Settings use the I/O timeout;
  sweeps ask the analyzer for `SWE:TIME?` and wait twice that plus the I/O
  timeout.
* **Signal checks.** A tone must be at the expected frequency (±5 kHz) and above
  −90 dBm, or the measurement raises; a dead unit gives ERROR, not "gain = −110 dB".
* **ERROR is a first-class result.** Every limit a step declares gets exactly
  one result; instrument and measurement problems become ERROR; non-finite
  values become ERROR; ERROR counts against yield. Harness bugs are not caught,
  so they stop the run instead of hiding in a report.
* **The database enforces it again.** CHECK constraints reject a PASS without a
  value or with negative margin.
* **Spec validation.** Unknown keys, `min > max`, missing limits and YAML 1.1
  traps (`1.8e9` loads as a string) stop the run before any unit is tested.

`tests/integration/test_robustness.py` (44 tests) injects dropped, late,
garbled, truncated and NaN replies and device errors into the middle of each
measurement step, on both instruments, and checks that every result is either
ERROR or agrees with a clean measurement of the same unit. It also covers
out-of-range settings (refused by the driver, and refused by the instrument)
and a fleet that continues past a unit with instrument trouble.

## Results

All numbers below come from simulated instruments and simulated units, and can
be reproduced with the command shown next to them. The runs are deterministic
for a given seed: the same command gives the same statistics.

### Test suite

```bash
pytest
```

274 tests: 139 unit, 115 integration, 20 in the RF suite (5 serials × 4 tests).
CI runs them on Ubuntu with Python 3.11, 3.12 and 3.13 and on Windows with
Python 3.13, plus lint (ruff), strict type checking (mypy) and an end-to-end
job that starts `rftest-sim` as a separate process, tests a good and a faulty
unit over TCP, runs a 20-unit fleet and uploads the report.

### Measurements checked against the model's true values

The DUT model has closed-form values for each quantity, so the measurement code
can be checked against them (`tests/integration/test_measurements.py`,
`test_gain_measurement.py`), on 5 units each:

| Quantity | Agreement asserted |
|---|---|
| Gain at centre | within ±0.1 dB |
| Flatness (21 points) | within ±0.1 dB |
| Output P1dB (coarse sweep + bisection) | within ±0.15 dB, fewer than 45 measurement points |
| H2, H3 (dBc) | within ±0.15 dB |

This validates the software against the model it was written with. It says
nothing about accuracy on real hardware.

### Fleet of 200 simulated units

```bash
rftest fleet --units 200 --lot-seed 1 --fault-rate 0.05 --db out/fleet.db --report out/report.html
```

```
parameter              unit     LSL     USL    n     mean    std   yield    Cp   Cpk   SW p
-------------------------------------------------------------------------------------------
gain_center            dB     19.00   21.00  196   19.987  0.269   98.0%  1.24  1.22  0.902
gain_band@1800MHz      dB     18.50   21.50  196   19.839  0.275   98.0%  1.82  1.62  0.580
gain_band@2000MHz      dB     19.00   21.00  196   19.989  0.270   98.0%  1.24  1.22  0.905
gain_band@2200MHz      dB     18.50   21.50  196   19.868  0.279   98.0%  1.79  1.63  0.590
gain_flatness          dB         -    0.80  196    0.397  0.083   98.0%     -  1.62  0.088
op1db                  dBm    14.50       -  196   15.742  0.601   97.0%     -  0.69  0.000
h2                     dBc        -  -35.00  196  -39.858  1.826   97.0%     -  0.89  0.000
h3                     dBc        -  -48.00  196  -53.824  2.618   97.0%     -  0.74  0.000

Units: 200, passed all tests: 192, overall yield 96.0%
Injected faults (simulation): 8, caught: 8
```

* 8 units had a fault injected (4 dead, 2 early compression, 2 excess
  harmonics); all 8 were caught, and no other unit failed. Dead units show as
  ERROR on every test (no signal), the others as FAIL on the targeted test.
* The fault units are outliers, so `op1db`, `h2` and `h3` are not normally
  distributed (Shapiro-Wilk p < 0.001) and their Cpk understates the process.
  Without the 8 injected units, which only a simulation knows, `op1db` has
  σ = 0.299 dB and Cpk = 1.45 (the model's spread is 0.3 dB). The report shows
  both tables.
* The run took 32.2 s on a 4-vCPU cloud VM (Intel Xeon @ 2.30 GHz) with
  simulated instrument delays switched off (the default `--time-scale 0`);
  time depends on the machine.

![OP1dB histogram](docs/images/hist_op1db.png)

### A driver finding: 40 ms per setting

Sending a setting and `*OPC?` as two separate writes cost about 44 ms per
setting through pyvisa-py, the signature of Nagle's algorithm meeting delayed
ACKs. Sending both on one line (`FREQ 1e9;*OPC?`) brought it to about 0.9 ms.
Measured once on the development VM with simulated delays off; the fix is in
`ScpiSession.wait_complete`.

## Limitations

* **No real hardware.** Instruments and DUTs are simulated. The drivers follow
  common SCPI conventions, but command sets differ between real instrument
  models, and the drivers have not been run against any real instrument.
* **Simplified DUT and analyzer physics** (see [docs/dut_model.md](docs/dut_model.md)):
  harmonics come from intercept points with no frequency dependence; noise is
  white; there is no phase, VSWR, temperature or drift; the analyzer has a
  single peak marker and no reference-level, attenuation or overload behaviour.
* **No calibration or uncertainty budget.** Cable losses are configurable but 0;
  there is no path-loss calibration file. Measurement uncertainty is only
  represented by the simulator's noise, and the comparison tolerances above are
  based on that noise, not on a real uncertainty analysis.
* **Limits are invented** for the fictional part from the simulated spread.
* **Results are all-or-nothing per step:** if one measurement in a step cannot
  be made, all of that step's limits are ERROR, even ones measured before it.
* **The P1dB search assumes compression only grows with drive.**
* **SCPI subset:** each command in a `;`-separated line is treated as an
  absolute path; only one marker; no binary block transfers.
* **Single station, single writer.** The data log is SQLite; many stations
  writing at once would need a server database.
* `rftest run` only tests the unit already in the fixture; there is no operator
  prompt or DUT handler.

## Environment

Developed and run on Ubuntu 24.04.5 LTS (x86_64) with Python 3.13.18. Key
package versions (all pinned in `requirements.txt` / `requirements-dev.txt`):
PyVISA 1.16.2, PyVISA-py 0.8.1, NumPy 2.4.6, SciPy 1.17.1, Matplotlib 3.11.2,
Jinja2 3.1.6, PyYAML 6.0.4, pytest 9.2.0, ruff 0.17.7, mypy 2.4.1. SQLite comes
with Python. The pins have wheels for Python 3.11 to 3.13 on Linux, Windows and
macOS; CI tests Linux and Windows.

## Commands

| Command | What it does |
|---|---|
| `rftest fleet --units N [--report FILE]` | Test N simulated units, log, print statistics, optionally write the report |
| `rftest stats [--db DB] [--run ID] [--plots DIR]` | Statistics (and histograms) for a logged run |
| `rftest report [--db DB] [--run ID] [--out FILE]` | HTML report for a logged run |
| `rftest-sim [--serial SN] [--fault F]` | Serve the simulated instruments on ports 5025 / 5026 until Ctrl-C |
| `rftest run --dut SN [--generator RES] [--analyzer RES]` | Test the unit in the (external) fixture; exit code 1 if it did not pass |
| `pytest tests/rf [--serials ...] [--fault SN=F] [--db DB]` | Production suite as pytest tests |

## License

MIT, see [LICENSE](LICENSE).

Built with assistance from Claude (Anthropic).
