"""After stage 1: re-test the best trainees on fresh seeds (stage2), then search decks for the best 4 + Ines Fujin."""
import glob, json, os, pickle, subprocess, sys, time
from pathlib import Path
HERE = Path(__file__).resolve().parent
INES = 103102


def table(stage):
    out = {}
    for f in glob.glob(str(HERE / stage / "*.pkl")):
        d = pickle.load(open(f, "rb"))
        sc = lambda rs: sum(r["score"] if r["failed_goal"] is None else 0 for r in rs if "error" not in r) / len(rs)
        gm = lambda rs: sum(bool(r.get("gm_won")) for r in rs) / len(rs)
        out[d["card"]] = (max(map(sc, d["res"].values())), max(map(gm, d["res"].values())), d["flags"])
    return out


def main():
    total = int(sys.argv[1])
    while len(glob.glob(str(HERE / "stage1" / "*.pkl"))) < total:
        time.sleep(20)
    time.sleep(15)
    t = table("stage1")
    top = lambda t, i, n: sorted(t, key=lambda c: -t[c][i])[:n]
    glob_ids = set(json.loads((HERE / "global_ids.json").read_text())["umas"])
    tg = {c: v for c, v in t.items() if c in glob_ids}
    picks = sorted({*top(tg, 0, 20), *top(tg, 1, 12), *top(t, 0, 6), INES})  # + the 6 best of any region, for reference
    print("stage 2:", picks, flush=True)
    subprocess.run([sys.executable, str(HERE / "run.py"), "stage2", "1000", "16", *map(str, picks)],
                   env={**os.environ, "SEED0": "300000"}, check=True)
    for args in (["--out", "cm_front", "--style", "front", "--add", "106801", "106802"],):
        print("CM builder", *args, flush=True)
        r = subprocess.run([sys.executable, str(HERE.parents[1] / "cm_builder.py"), *args])
        if r.returncode:
            print("CM builder FAILED, going on", flush=True)
    t = {c: v for c, v in table("stage2").items() if "parent" not in v[2] and c in glob_ids}
    best = [c for c in top(t, 0, 5) if c != INES][:4]
    print("decks:", [INES, *best], flush=True)
    subprocess.run([sys.executable, str(HERE / "decks.py"), "decks", "1", *map(str, [INES, *best])], check=True)


if __name__ == "__main__":
    main()
