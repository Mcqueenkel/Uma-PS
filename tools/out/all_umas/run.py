"""Every trainee x 4 strategies, one saved file per trainee; run again to resume.
run.py OUT N SKILL_SEEDS [card ids...]   (SKILL_SEEDS 0 = skip measuring, smoke test)"""
import json, os, pickle, sys, time, traceback
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
TOOLS = HERE.parents[1]
sys.path.insert(0, str(TOOLS))
import career_sim as cs

NAMES = ["rating", "friendship", "balanced", "cautious"]
# the game forbids the trainee's own support card: a same-type SSR stands in (these umas are flagged)
STAND_IN = {30134: 30146, 30010: 30146, 30107: 30116, 30028: 30116, 30130: 30102}


def one(x):
    table, job = x
    if os.environ.get("UMA_SIM_SKILL_TABLE") != table:  # workers are shared between trainees
        os.environ["UMA_SIM_SKILL_TABLE"] = table
        cs.measured_table.cache_clear()
    cs.MISSES.clear()
    try:
        r = cs.run_one(job)
        r.pop("resid", None)
        return r
    except BaseException:
        return {"error": traceback.format_exc(), "seed": job[2]}


def config(base, card, m):
    chara = card // 100
    deck, flags = [], []
    for sid, lb in base["deck"]:
        if m.query_one("SELECT chara_id FROM support_card_data WHERE id=?", (sid,))["chara_id"] == chara:
            sid = STAND_IN[sid]
            flags.append("deck")
        deck.append([sid, lb])
    if any(p["card"] // 100 == chara for p in base["parents"]):
        flags.append("parent")  # not allowed in the game either; kept, flagged
    return {**base, "trainee": card, "deck": deck}, flags


def main():
    out, n, seeds = HERE / sys.argv[1], int(sys.argv[2]), int(sys.argv[3])
    out.mkdir(exist_ok=True)
    os.environ["UMA_REGION"] = "jp"
    os.environ["UMA_SIM_CALIB"] = str(cs.SHARED_CALIB)
    base = json.loads((TOOLS / "career_gm_deck7.json").read_text(encoding="utf-8"))
    cs.boot()
    cs.STRICT_GOALS = True
    from app import master_data as m
    cards = [int(x) for x in sys.argv[4:]] or [r["id"] for r in m.query("SELECT id FROM card_data WHERE id < 1000000 ORDER BY id")]
    t0, did = time.time(), 0
    with ProcessPoolExecutor(16, initializer=cs.boot) as ex:
        class Shared:  # measure_skills' own pool -> this one (saves 16 process starts per trainee)
            def __init__(self, *a, **k): pass
            def __enter__(self): return ex
            def __exit__(self, *a): return False
        cs.ProcessPoolExecutor = Shared
        for i, card in enumerate(cards):
            f = out / f"{card}.pkl"
            if f.exists():
                continue
            t1 = time.time()
            try:
                cfg, flags = config(base, card, m)
                table = ""
                if seeds:
                    keep, sys.stdout = sys.stdout, open(os.devnull, "w", encoding="utf-8")
                    try:
                        cs.measure_skills(cfg, seeds, 16)
                    finally:
                        sys.stdout = keep
                    table = os.environ["UMA_SIM_SKILL_TABLE"]
                t2 = time.time()
                res = list(ex.map(one, [(table, (cfg, cs.POLICIES[k], int(os.environ.get("SEED0", 100_000)) + j, True, True)) for k in NAMES for j in range(n)], chunksize=2))
            except Exception:
                print(f"{card} SKIPPED: {traceback.format_exc()}", flush=True)
                continue
            tmp = f.with_suffix(".tmp")
            tmp.write_bytes(pickle.dumps({"card": card, "flags": flags, "res": {k: res[j * n:(j + 1) * n] for j, k in enumerate(NAMES)}}))
            tmp.replace(f)
            did += 1
            errs = [r for r in res if "error" in r]
            left = (len(cards) - i - 1) * (time.time() - t0) / did / 60
            print(f"{time.strftime('%H:%M:%S')} {i + 1}/{len(cards)} {card} skills {t2 - t1:.0f}s careers {time.time() - t2:.0f}s "
                  f"errors {len(errs)} {flags or ''} left {left:.0f} min"
                  + (" | " + errs[0]["error"].strip().splitlines()[-1] if errs else ""), flush=True)


if __name__ == "__main__":
    main()
