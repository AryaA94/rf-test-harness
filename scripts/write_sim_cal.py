"""Write the calibration file for the simulated cables (``rftest-sim --cables``).

    python scripts/write_sim_cal.py cal/sim_cables.csv

The points are sampled from the simulator's cable model. On a real station
they would come from measuring each path with a power sensor.
"""

from __future__ import annotations

import sys
from pathlib import Path

from rftest.calibration import format_calibration
from rftest.sim.instruments import sim_calibration_points

COMMENT = """Path loss of the SIMULATED station cables (rftest-sim --cables).
Sampled from the simulator's cable model by scripts/write_sim_cal.py; not a real measurement."""


def calibration_text() -> str:
    return format_calibration(sim_calibration_points(), COMMENT)


def main() -> None:
    out = Path(sys.argv[1] if len(sys.argv) > 1 else "cal/sim_cables.csv")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(calibration_text(), encoding="utf-8", newline="\n")
    print(f"wrote {out}")


if __name__ == "__main__":
    main()
