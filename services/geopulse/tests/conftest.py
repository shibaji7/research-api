import sys
from pathlib import Path

here = Path(__file__).resolve()
sys.path[:0] = [str(here.parents[1]), str(here.parents[3] / "common")]

import os

# GeoPulse's benchmarks folder (horton2012/epri21.m + expected_gic.csv): set GEOPULSE_BENCHMARKS
# to a checkout's benchmarks/ (CI extracts it from the pinned tarball)
assert os.environ.get("GEOPULSE_BENCHMARKS"), "set GEOPULSE_BENCHMARKS to GeoPulse's benchmarks/ folder"
