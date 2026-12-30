"""Keep simulating Grand Masters careers and close what is left between them and the real ones.

    python -X utf8 tools/gm_calibrate.py            runs until tools/out/gm_calibrate.stop exists (or --passes N)

Every pass plays fresh careers of every real trainee + deck group (gm_real_targets.json: means of
437 real MQA careers), playing like MQA does, and moves a small per-turn stat correction (one per
12 turns) toward the real stat curve. Steps shrink as 1/pass, so noise averages out. Groups marked
"test" are never tuned on: their gap is the honest one. Resumes from its own state file.
The SP gap (spent SP, in the groups whose logs hold it) is spread evenly over the career.
ponytail: stats and SP only; hints get no correction, and races are not played.
"""
import argparse, json, os, random, statistics as S, sys, time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

os.environ["UMA_REGION"] = "jp"
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import career_sim as cs

OUT = HERE / "out"
STATE, STOP, LOG = OUT / "gm_calibrate.state.json", OUT / "gm_calibrate.stop", OUT / "gm_calibrate.log"
TRY = OUT / "gm_calibrate.try.json"


def start():
    cs.boot()
    if os.name == "nt":  # below normal: the PC stays usable
        import ctypes
        k = ctypes.windll.kernel32
        k.GetCurrentProcess.restype = ctypes.c_void_p
        k.SetPriorityClass(ctypes.c_void_p(k.GetCurrentProcess()), 0x4000)


SEEN = [None]  # the calibration file this process last read


def real_career(g: dict, i: int) -> dict:
    """The group's config as one of its real careers was played: the races off her route (JSON made the turns
    strings) and the turn MQA planned the goddess outings for at the time."""
    i, by = i % g["n"], g.get("outings_by")  # an older statistics file lacks it
    return {**g["cfg"], "extra_races": {int(t): tuple(v) for t, v in g["races"][i].items()},
            "policy": {"anc_target": by[i], "anc_slack": 0} if by else {}}


def play(job):
    cfg, P, seed = job
    P = {**P, **(cfg.get("policy") or {})}
    path = os.environ.get("UMA_SIM_CALIB")
    stamp = path and os.stat(path).st_mtime_ns
    if stamp != SEEN[0]:  # one pool plays every pass (its processes keep all they looked up): read the pass's file
        SEEN[0] = stamp
        cs.load_calib()
    random.seed(seed)
    curve, orig = {}, cs.inspiration

    def spy(st):
        r = orig(st)
        curve[st["ci"]["turn"]] = [st["ci"][k] for k in cs.STATS]
        return r
    cs.inspiration = spy
    try:
        r = cs.summary(cs.play(cs.new_career(cfg), P, False), P)
    finally:
        cs.inspiration = orig
    return [curve.get(12 * b + 1) for b in range(1, 7)] + [[r[k] for k in cs.STATS]], r["score"], r["score"] - r["rating"], r["sp_spent"]


def mean_gap(g, runs):
    """Simulated minus real: stats at each checkpoint, rank score, its skill part, SP spent."""
    st = [[S.mean(x[0][b][i] for x in runs) - real[i] for i in range(5)] if real else None
          for b, real in enumerate(g["stats"])]
    return st, S.mean(x[1] for x in runs) - g["score"], S.mean(x[2] for x in runs) - g["skill"], \
        S.mean(x[3] for x in runs) - g["sp_spent"] if g["sp_spent"] else None


def step(add, gaps, rate):
    """Move each 12-turn block's per-turn correction against the stat gap that opens inside it."""
    avg = [[S.mean(g[0][b][i] for g in gaps if g[0][b]) for i in range(5)] for b in range(7)]
    sp = [g[3] for g in gaps if g[3] is not None]
    sp_fix = rate * S.mean(sp) / 78 if sp else 0.0
    new = {}
    for b in range(7):
        turns = 12 if b < 6 else 6  # T73-78
        old = add.get(f"all|{b}", [0.0] * 8)
        new[f"all|{b}"] = [old[i] - rate * (avg[b][i] - (avg[b - 1][i] if b else 0)) / turns for i in range(5)] + [old[5] - sp_fix, 0.0, 0.0]
    return new


def save(path, obj):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(obj), encoding="utf-8")
    os.replace(tmp, path)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--passes", type=int, default=0, help="stop after this many (default: never)")
    ap.add_argument("--n", type=int, default=12, help="careers per group per pass")
    ap.add_argument("--workers", type=int, default=max(1, (os.cpu_count() or 2) - 2))
    ap.add_argument("--baseline", action="store_true", help="measure the server's rules alone: no correction, nothing saved")
    a = ap.parse_args()
    OUT.mkdir(exist_ok=True)
    data = json.loads((HERE / "gm_real_targets.json").read_text(encoding="utf-8"))
    data["story"] = [x if isinstance(x[0], int) else [0, x] for x in data["story"]]  # an older one names no trainee
    G = sorted((g for g in data["groups"] if g["n"] >= 8), key=lambda g: -g["n"])
    test = {j for j in range(len(G)) if j % 4 == 2}
    P = {**cs.BASE, "model": data["model"], "skill_value": "rank", "rank_w": 1, "skills": "final"}
    s = {"pass": 0, "add": {}, "hist": []}
    if STATE.exists() and not a.baseline:
        s = json.loads(STATE.read_text(encoding="utf-8"))
    STOP.unlink(missing_ok=True)
    done = 0
    os.environ["UMA_SIM_CALIB"] = str(TRY)
    ex = ProcessPoolExecutor(a.workers, initializer=start)  # started once: a new one per pass cost a fifth of the pass
    while not STOP.exists() and (not a.passes or done < a.passes):
        t0, k = time.time(), s["pass"]
        calib = {"add": {} if a.baseline else s["add"], "skill_ratio": 1.0, "story": data["story"]}
        save(TRY, calib)
        jobs = [(real_career(g, i + k * a.n), P, 10**6 * (k + 1 + done * a.baseline) + j * 1000 + i) for j, g in enumerate(G) for i in range(a.n)]
        out = list(ex.map(play, jobs, chunksize=4))
        gaps = [mean_gap(g, out[j * a.n:(j + 1) * a.n]) for j, g in enumerate(G)]
        tune, held = [x for j, x in enumerate(gaps) if j not in test], [x for j, x in enumerate(gaps) if j in test]
        row = {"pass": k, "tuned": S.mean(x[1] for x in tune), "test": S.mean(x[1] for x in held),
               "skill": S.mean(x[2] for x in gaps), "sp": S.mean(x[3] for x in gaps if x[3] is not None),
               "stats": [S.mean(x[0][6][i] for x in gaps) for i in range(5)], "groups": [x[1] for x in gaps]}
        s["hist"].append(row)
        last = s["hist"][-10:]
        line = (f"pass {k:>4}  rank-score gap: tuned {row['tuned']:+6.0f}  test {row['test']:+6.0f}  | last {len(last)}: "
                f"tuned {S.mean(x['tuned'] for x in last):+.0f} test {S.mean(x['test'] for x in last):+.0f}  | stats "
                f"{[round(x) for x in row['stats']]} skill {row['skill']:+.0f} SP {row['sp']:+.0f}  {time.time() - t0:.0f}s")
        print(line, flush=True)
        done += 1
        if a.baseline:
            continue
        with LOG.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")
        s["add"], s["pass"] = step(s["add"], tune, max(0.02, 1 / (k + 1))), k + 1
        save(STATE, s)
        save(cs.SHARED_CALIB, {"trainee": "all", "real_careers": sum(g["n"] for g in G), "passes": s["pass"],
                               "test_gap_last10": S.mean(x["test"] for x in last), "skill_ratio": 1.0,
                               "add": s["add"], "story": data["story"]})


if __name__ == "__main__":
    # self-check: a constant gap that opens in block 0 is corrected there and nowhere else
    chk = step({}, [([[-12.0] * 5] * 7, 0, 0, -78.0)], 1)
    assert chk["all|3"][5] == 1.0
    assert chk["all|0"][:5] == [1.0] * 5 and not any(chk["all|3"][:5])
    main()
