"""Shared helpers of the fidelity checks. A check script starts with `from common import *` and ends with `done()`."""
import glob, json, os, sys, tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
LIB = Path(os.environ.get("UMA_API_LIBRARY") or ROOT.parent / "Mcqueen Uma auto/uma_runtime/api_library")
os.environ.setdefault("UMA_REGION", "global")
os.environ["UMA_ADMIN_ENABLED"] = "0"
sys.path.insert(0, str(ROOT / "server"))
import logging
logging.disable(50)
from app import config
config.load = lambda: {}          # the testing knobs must not colour the comparison
from app import accounts, master_data, state
_tmp = tempfile.TemporaryDirectory(prefix="fidelity_", ignore_cleanup_errors=True)     # never the player's own save
for _mod in (state, accounts):
    _mod._db_path = lambda name=_mod.__name__: Path(_tmp.name) / (name + ".sqlite3")
from app.handlers import single_mode_team as s

bad = []


def check(name, ok, n, floor=100.0):
    """One line of the report. `ok` of `n` samples agree with the real server; below `floor` % (or n == 0) it fails."""
    pct = 100 * ok / n if n else 0
    good = bool(n) and pct >= floor
    print(f"{'ok  ' if good else 'FAIL'} {name:66} {ok:6} of {n:6}  {pct:.2f}%", flush=True)
    if not good:
        bad.append(name)


def replies(pattern, *words):
    """(ts, data) of every recorded real reply under api_library/<pattern>, e.g. "single_mode*/finish*.jsonl"."""
    for path in sorted(glob.glob(str(LIB / pattern))):
        for line in open(path, encoding="utf-8", errors="ignore"):
            if '"RES"' in line and (not words or any(w in line for w in words)):
                try:
                    packet = json.loads(line)
                    data = (packet.get("data") or {}).get("data")
                except (ValueError, AttributeError):
                    continue
                if isinstance(data, dict):
                    yield float(packet.get("ts") or 0), data


def done():
    sys.exit(bool(bad))
