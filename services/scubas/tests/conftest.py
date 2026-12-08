import sys
from pathlib import Path

here = Path(__file__).resolve()
sys.path[:0] = [str(here.parents[1]), str(here.parents[3] / "common")]

import os

# SCUBAS's examples folder (network_1989.py + datasets/1989): a local checkout or the CI download
os.environ.setdefault("SCUBAS_EXAMPLES", str(Path(os.environ.get("SCUBAS_REPO", "~/Research/CodeBase/SCUBAS")).expanduser() / "examples"))
