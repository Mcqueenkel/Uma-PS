"""Parent lab: what each inheritance spark is worth to a trainee, and what a finished career rolls.

    python tools/parent_lab.py worth tools/career_gm_mine.json -n 400   # what to want in a parent
    python tools/parent_lab.py odds  tools/career_gm_mine.json -n 200   # the sparks that career ends with

worth  plays the SAME careers (same seeds) with different families and reports each family's score
       against the config's own parents: without each kind of spark, with all six sharing 8/14/16 G1
       wins (affinity), on other umas (--umas p1,gp,gp,p2,gp,gp), with every member's blue / pink
       swapped for one stat / aptitude at 3 stars, with 3-star white sparks of the skills the trainee
       buys most, and all of the best together.
odds   plays the config's careers as PARENT runs and rolls the server's end-of-career sparks on each
       (_roll_career_factors): the chance of every blue / pink at each star count, the white sparks to
       expect, and how many careers a wish list takes (--want "speed 3" "mile 3").

Both use the server's own inheritance code through career_sim.py, so they are as right as it is.
Config "parents": as in career_sim.py, plus "wins": [win saddle ids] on a parent or grandparent
(G1 races won in common raise affinity: +3 each between parent-grandparent and parent-parent).
"""
import argparse, collections, json, math, os, random, statistics as S, sys, time, traceback
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import career_sim as cs

KIND = {1: "blue", 2: "pink", 3: "green", 4: "white skill", 5: "race", 6: "scenario"}
BLUE = {"speed": 1, "stamina": 2, "power": 3, "guts": 4, "wit": 5}
PINK = {k: g for k, g in cs.SPARK_GROUP.items() if g > 10}
KEEP = ("score", "final_score", "finish", "rating", "skills", "sp_spent", "sparks", "skill_ids", "gm_won", *cs.STATS)
FT: dict = {}  # factor_group_id -> factor_type (boot)
FIDS: set = set()  # every factor id in master.mdb: some groups exist at one star count only


def boot(cfg):
    if int(cfg.get("scenario", 1)) == 5:
        os.environ["UMA_REGION"] = "jp"
        os.environ.setdefault("UMA_SIM_CALIB", str(cs.SHARED_CALIB))
    cs.boot()
    from app import master_data
    FT.update({r["factor_group_id"]: r["factor_type"] for r in master_data.query(
        "SELECT DISTINCT factor_group_id, factor_type FROM succession_factor")})
    FIDS.update(r["factor_id"] for r in master_data.query("SELECT factor_id FROM succession_factor"))
    return master_data


def kind(fid: int) -> int:
    return FT.get(fid // 100, 0)


def spark_name(m, fid: int) -> str:
    r = m.query_one('SELECT text FROM text_data WHERE category=147 AND "index"=?', (fid,))
    return f"{r['text'] if r else fid} {fid % 100}*"


def norm(cfg) -> list:
    """The config's parents with every spark as a factor id."""
    def member(x):
        out = {**x, "sparks": [cs.spark_id(s, int(x["card"])) for s in x.get("sparks") or ()]}
        out["grandparents"] = [member(g) for g in x.get("grandparents") or ()]
        return out
    return [member(p) for p in cfg.get("parents") or ()]


def edit(parents, fn) -> list:
    """A copy of the family with fn(member) -> sparks on all six members."""
    ok = lambda x: [f for f in fn(x) if f in FIDS]  # noqa: E731
    return [{**p, "sparks": ok(p), "grandparents": [{**g, "sparks": ok(g)} for g in p.get("grandparents") or ()]}
            for p in parents]


def g1_ids(k: int) -> list:
    """k win saddle ids of k different G1 races (which races is irrelevant to affinity, only how many)."""
    by_group = {}
    for sid, g in sorted(cs.G.s._g1_saddle_group().items()):
        by_group.setdefault(g, sid)
    return sorted(by_group.values())[:k]


def share(parents, k: int) -> list:
    """The family with all six members holding the same k G1 wins: every link shares k, +3 affinity each."""
    ids = g1_ids(k)
    return [{**p, "wins": ids, "grandparents": [{**g, "wins": ids} for g in p.get("grandparents") or ()]} for p in parents]


def recast(parents, cards: list) -> list:
    """The family on other umas: cards = [p1, gp, gp, p2, gp, gp]; a green spark becomes the new uma's own."""
    it = iter(cards)
    def member(x):
        card = int(next(it))
        return {**x, "card": card, "sparks": [f for f in (card * 100 + f % 100 if kind(f) == 3 else f for f in x["sparks"]) if f in FIDS]}
    return [{**member(p), "grandparents": [member(g) for g in p.get("grandparents") or ()]} for p in parents]


def affinity(cfg, fam) -> str:
    """Each member's affinity as the server rolls it: parent (grandparent, grandparent) / parent (gp, gp)."""
    a = [v for _, _, v in cs.G.s._lineage_affinity(int(cfg["trainee"]) // 100, list(cs.lineage({**cfg, "parents": fam}).values()))]
    return " / ".join(f"{a[i]} ({a[i + 1]}, {a[i + 2]})" for i in range(0, len(a), 3)) if len(a) == 6 else str(a)


def one(job):
    try:
        r = cs.run_one(job)
        return {k: r.get(k) for k in KEEP}
    except BaseException:
        return {"error": traceback.format_exc()}


def run(ex, cfg, P, families: dict, n: int, seed0: int) -> dict:
    jobs = [({**cfg, "parents": fam}, P, seed0 + j, True, True) for fam in families.values() for j in range(n)]
    res = list(ex.map(one, jobs, chunksize=2))
    for r in res:
        if "error" in r:
            sys.exit(r["error"])
    return {name: res[i * n:(i + 1) * n] for i, name in enumerate(families)}


def diff(rs, base, key="score") -> tuple:
    d = [a[key] - b[key] for a, b in zip(rs, base)]
    return S.mean(d), (S.stdev(d) / len(d) ** .5 if len(d) > 1 else 0.0)


def table(res: dict, base: str, cfg, fams: dict) -> list:
    b = res[base]
    L = ["| Family | Affinity P1 (GPs) / P2 (GPs) | Score | vs yours | Stats total | Skills | Skill/race sparks fired | GM final won |",
         "|---|---|---|---|---|---|---|---|"]
    for name, rs in res.items():
        d, se = diff(rs, b)
        note = "" if name == base else (f"{d:+,.0f} ± {se:.0f}" + ("" if abs(d) > 2 * se else " (tie)"))
        L.append(f"| {name} | {affinity(cfg, fams[name]) if fams[name] else '-'} | {S.mean(r['score'] for r in rs):,.0f} | {note} | "
                 f"{S.mean(sum(r[k] for k in cs.STATS) for r in rs):,.0f} | {S.mean(r['skills'] for r in rs):.1f} | "
                 f"{S.mean(r['sparks'] for r in rs):.1f} | {S.mean(bool(r['gm_won']) for r in rs):.0%} |")
    return L


def worth(a, cfg, m):
    P = {**cs.POLICIES["rating"], **(cfg.get("policy") or {})}
    cur = norm(cfg)
    if len(cur) != 2:
        sys.exit("worth needs the config's two parents (\"parents\")")
    six = [x for p in cur for x in (p, *p.get("grandparents", ()))]
    out = HERE / "out" / "parent_lab"
    out.mkdir(parents=True, exist_ok=True)
    L = [f"# What a parent is worth: {Path(a.config).name}", "",
         f"Trainee {cfg['trainee']}, {a.n} careers per family on the same seeds, real goal races. "
         "Score = the game's rank score (stats + skills), weighted by the chance of losing a goal race. "
         "\"tie\" = within 2 standard errors.", ""]
    umas = [int(c) for c in a.umas.split(",")] if a.umas else None
    if umas and len(umas) != 6:
        sys.exit("--umas needs six card ids: p1,gp,gp,p2,gp,gp")
    with ProcessPoolExecutor(a.workers, initializer=cs.boot) as ex:
        # 1. what the family gives today, kind by kind
        fams = {"your parents now": cur, "no parents": [], "same umas, no sparks": edit(cur, lambda x: [])}
        for k in sorted({kind(f) for x in six for f in x["sparks"]}):
            fams[f"now, without the {KIND.get(k, f'type {k}')} sparks"] = edit(cur, lambda x, k=k: [f for f in x["sparks"] if kind(f) != k])
        for k in (8, 14, 16):
            fams[f"now, all six won the same {k} G1s"] = share(cur, k)
        if umas:
            fams["same sparks on your best-affinity umas"] = recast(cur, umas)
            fams["best-affinity umas, same 16 G1s"] = share(recast(cur, umas), 16)
        res = run(ex, cfg, P, fams, a.n, a.seed)
        base = res["your parents now"]
        L += ["## Your family now", "", *table(res, "your parents now", cfg, fams), ""]
        print("\n".join(L), flush=True)

        # 2. one upgrade at a time
        bought = collections.Counter(s for r in base for s in r["skill_ids"])
        groups = []
        for sid, _ in bought.most_common():
            g = (cs.skill_row(sid) or {}).get("group_id")
            if FT.get(g) == 4 and g not in groups:
                groups.append(g)
        top = groups[:a.top]
        swap = lambda k, fid: edit(cur, lambda x: [f for f in x["sparks"] if kind(f) != k] + [fid])  # noqa: E731
        ups = {"your parents now": cur}
        for stat, g in BLUE.items():
            ups[f"blue: all six 3* {stat}"] = swap(1, g * 100 + 3)
        for apt, g in PINK.items():
            ups[f"pink: all six 3* {apt}"] = swap(2, g * 100 + 3)
        for stars in (1, 3):
            ups[f"white: {stars}* of your {len(top)} most bought skills on all six"] = edit(
                cur, lambda x, stars=stars: [f for f in x["sparks"] if f // 100 not in top] + [g * 100 + stars for g in top])
        ups["green: own unique 3* on all six"] = edit(
            cur, lambda x: [f for f in x["sparks"] if kind(f) != 3] + ([int(x["card"]) * 100 + 3] if FT.get(int(x["card"])) == 3 else []))
        res2 = run(ex, cfg, P, ups, a.n, a.seed)
        L2 = ["## One upgrade at a time", "", *table(res2, "your parents now", cfg, ups), "",
              f"Most bought skills with a white spark: {', '.join(spark_name(m, g * 100 + 3)[:-3] for g in top)}.", ""]
        print("\n".join(L2), flush=True)

        # 3. the best of each together
        best = lambda pre: max((n for n in res2 if n.startswith(pre)), key=lambda n: S.mean(r["score"] for r in res2[n]))  # noqa: E731
        bb, bp = best("blue"), best("pink")
        dream = edit(cur, lambda x: [])
        for i, p in enumerate(dream):
            for j, x in enumerate((p, *p["grandparents"])):
                src = lambda fam: (fam[i], *fam[i]["grandparents"])[j]["sparks"]  # noqa: E731
                x["sparks"] = sorted({f for f in src(ups[bb]) if kind(f) == 1} | {f for f in src(ups[bp]) if kind(f) == 2}
                                     | {g * 100 + 3 for g in top if g * 100 + 3 in FIDS} | {f for f in src(ups["green: own unique 3* on all six"]) if kind(f) == 3}
                                     | {f for f in src(cur) if kind(f) in (4, 5, 6) and f // 100 not in top})
        together = {"your parents now": cur, f"all together ({bb.split('3* ')[1]} blue, {bp.split('3* ')[1]} pink, whites, greens)": dream,
                    "all together, same 16 G1s": share(dream, 16)}
        if umas:
            together["all together, same 16 G1s, best-affinity umas"] = share(recast(dream, umas), 16)
        res3 = run(ex, cfg, P, together, a.n, a.seed + 10 * a.n)  # fresh seeds: the picks above carry their luck
        L3 = ["## The best of each together", "", *table(res3, "your parents now", cfg, together), ""]
        print("\n".join(L3), flush=True)
    (out / f"{Path(a.config).stem}_worth.md").write_text("\n".join(L + L2 + L3), encoding="utf-8")
    (out / f"{Path(a.config).stem}_worth.json").write_text(json.dumps({"now": res, "upgrades": res2, "together": res3, "top_groups": top}), encoding="utf-8")
    print("saved:", out / f"{Path(a.config).stem}_worth.md")


def parent_run(job):
    """One career as a parent run: its end-of-career spark rolls (factor ids) and its summary."""
    cfg, P, seed, rolls = job
    try:
        cs.boot()
        cs.STRICT_GOALS = True
        random.seed(seed)
        st = cs.new_career(cfg)
        st["seed"] = seed
        cs.play(st, P, True)
        s, ci = cs.G.s, st["ci"]
        if st["failed_goal"]:
            return {"failed": True}
        ci["state"] = 3  # the career was completed: its scenario spark can roll
        groups = collections.Counter(f["factor_id"] // 100 for x in cs.lineage(cfg).values()
                                     for y in (x, *x["succession_chara_array"]) for f in y["factor_info_array"])
        random.seed(f"{seed}|roll")
        return {"rolls": [[f["factor_id"] for f in s._roll_career_factors(ci, st["history"], groups)] for _ in range(rolls)],
                "alive": st.get("alive", 1.0),  # chance the career got this far (a goal race lost some of the time)
                "score": cs.rank_score(ci), **{k: ci[k] for k in cs.STATS}, "skills": len(ci["skill_array"]),
                "g1": sum(1 for h in st["history"] if h["result_rank"] == 1)}
    except BaseException:
        return {"error": traceback.format_exc()}


def careers_for(p: float, sure: float) -> str:
    return "never" if p <= 0 else f"{math.ceil(math.log(1 - sure) / math.log(1 - p)):,}" if p < 1 else "1"


def odds(a, cfg, m):
    P = {**cs.POLICIES["rating"], **(cfg.get("policy") or {})}
    want = [cs.spark_id(w, int(cfg["trainee"])) for w in a.want or ()]  # before the long run: a typo exits here
    with ProcessPoolExecutor(a.workers, initializer=cs.boot) as ex:
        res = list(ex.map(parent_run, [(cfg, P, a.seed + j, a.rolls) for j in range(a.n)], chunksize=2))
    for r in res:
        if "error" in r:
            sys.exit(r["error"])
    done = [r for r in res if "rolls" in r]
    # every roll weighs the chance its career really got to the end (a goal race lost some of the time)
    rolls = [(roll, r["alive"]) for r in done for roll in r["rolls"]]
    N = sum(w for _, w in rolls)
    if not N:
        sys.exit("no career finished")
    wm = lambda vals: sum(v * w for v, (_, w) in zip(vals, rolls)) / N  # noqa: E731  weighted mean over rolls
    count = collections.Counter()
    for roll, w in rolls:
        for f in roll:
            count[f] += w
    L = [f"# What a finished career rolls: {Path(a.config).name}", "",
         f"Trainee {cfg['trainee']}: {len(done)} of {a.n} careers finished (chance of finishing {S.mean(r['alive'] for r in done):.0%}), "
         f"{a.rolls} spark rolls each. Average score {S.mean(r['score'] for r in done):,.0f}, stats "
         + " / ".join(f"{k} {S.mean(r[k] for r in done):.0f}" for k in cs.STATS)
         + f", {S.mean(r['skills'] for r in done):.0f} skills, {S.mean(r['g1'] for r in done):.1f} races won.", ""]
    for title, names, k in (("Blue", BLUE, 1), ("Pink", PINK, 2)):
        L += [f"## {title}", "", "| Spark | 1* | 2* | 3* | careers for a 3* (half the time / 9 in 10) |", "|---|---|---|---|---|"]
        for name, g in names.items():
            p = [count[g * 100 + s] / N for s in (1, 2, 3)]
            if any(p):
                L.append(f"| {name} | {p[0]:.1%} | {p[1]:.1%} | {p[2]:.2%} | {careers_for(p[2], .5)} / {careers_for(p[2], .9)} |")
        L.append("")
    for k in (3, 4, 5, 6):
        per = [[f for f in roll if kind(f) == k] for roll, _ in rolls]
        if not any(per):
            continue
        L += [f"## {KIND[k].capitalize()} sparks", "", f"{wm(map(len, per)):.2f} per career "
              f"({wm(sum(f % 100 == 3 for f in x) for x in per):.2f} at 3*, {wm(sum(f % 100 == 2 for f in x) for x in per):.2f} at 2*).", ""]
        if k != 3:
            groups = collections.Counter()
            for x, (_, w) in zip(per, rolls):
                for f in x:
                    groups[f // 100] += w
            L += ["| Spark | any star | 3* |", "|---|---|---|"]
            L += [f"| {spark_name(m, g * 100 + 3)[:-3]} | {c / N:.1%} | {count[g * 100 + 3] / N:.2%} |" for g, c in groups.most_common(a.top)]
            L.append("")
    if want:
        # a wanted spark counts at its star count or better
        hits = [all(any(f // 100 == w // 100 and f % 100 >= w % 100 for f in roll) for w in want) for roll, _ in rolls]
        hit = wm(hits)
        L += ["## Your wish list", "", f"{', '.join(spark_name(m, w) for w in want)} or better, all in one career: {hit:.3%} per career. "
              f"Careers needed: {careers_for(hit, .5)} for an even chance, {careers_for(hit, .9)} for 9 in 10"
              + ("" if sum(hits) >= 20 else f" (only {sum(hits)} hits in {len(rolls):,} rolls of {len(done)} careers: rough)") + ".", ""]
    print("\n".join(L))
    out = HERE / "out" / "parent_lab"
    out.mkdir(parents=True, exist_ok=True)
    (out / f"{Path(a.config).stem}_odds.md").write_text("\n".join(L), encoding="utf-8")
    print("saved:", out / f"{Path(a.config).stem}_odds.md")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("mode", choices=("worth", "odds"))
    ap.add_argument("config")
    ap.add_argument("-n", type=int, default=200, help="careers per family (worth) or careers (odds)")
    ap.add_argument("--top", type=int, default=10, help="how many most-bought skills get a white spark / rows to list")
    ap.add_argument("--rolls", type=int, default=50, help="odds: spark rolls per finished career")
    ap.add_argument("--want", nargs="+", metavar="SPARK", help='odds: a wish list, e.g. "speed 3" "mile 3" "skill 200332 2"')
    ap.add_argument("--umas", metavar="CARDS", help="worth: six card ids (p1,gp,gp,p2,gp,gp) to recast the family on, e.g. the best-affinity umas")
    ap.add_argument("--seed", type=int, default=70_000)
    ap.add_argument("--workers", type=int, default=min(os.cpu_count() or 1, 12))
    a = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    cfg = json.loads(Path(a.config).read_text(encoding="utf-8"))
    m = boot(cfg)
    t0 = time.time()
    (worth if a.mode == "worth" else odds)(a, cfg, m)
    print(f"{time.time() - t0:.0f}s")


if __name__ == "__main__":
    main()
