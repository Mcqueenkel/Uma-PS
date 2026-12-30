"""Checks that this server plays like the real one: real recordings against its own rules, plus
the rules no recording can show. Exits 1 when one breaks.

    python -X utf8 tools/fidelity_check.py [name ...]        runs tools/fidelity/<name>.py, default all

The recordings are read in place from MQA's api_library (or $UMA_API_LIBRARY). Training screens,
failure rates and fans live in tools/ps_vs_real.py.
"""
import subprocess, sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

DIR = Path(__file__).resolve().parent / "fidelity"


def run(path):
    p = subprocess.run([sys.executable, "-X", "utf8", str(path)], capture_output=True, text=True, encoding="utf-8")
    return path.stem, p.returncode, p.stdout + (p.stderr if p.returncode else "")


if __name__ == "__main__":
    names = sys.argv[1:] or sorted(p.stem for p in DIR.glob("*.py") if p.stem != "common")
    with ThreadPoolExecutor(5) as pool:
        results = list(pool.map(run, [DIR / f"{n}.py" for n in names]))
    for name, code, out in results:
        print(f"== {name}\n{out}", end="")
    sys.exit(any(code for _n, code, _o in results))
