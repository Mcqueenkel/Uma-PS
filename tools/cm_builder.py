"""Champions Meeting builder: which uma + running style + deck + stats + skills wins the cup, out of careers
that can really be played (Grand Masters careers on the simulator) with what the Global client has.

    UMA_REGION=global python tools/cm_race.py            # once per cup: the Global race data
    python tools/cm_builder.py [--out cm] [--scale 1]    # ~2 h; run again to resume, 0.03 = smoke test

 1 skills    what every Global skill gains on this track, per running style (finish time, same races with / without)
 2 umas      every Global uma with turf + distance aptitude B or better; careers buying skills for this race;
             their builds race each other, the best become the rival field ("meta")
 3 training  stat targets / weights for the best umas
 4 decks     Global SSR/SR cards at max limit break, for the best 3
 5 final     fresh careers against the stronger field, then teams of three
A career races 8 rivals drawn from the strongest 10% of builds (1 win in 9 = 11% is an even match). Combos are ranked
by points, (runners beaten / 8) cubed: 1 for a win, 0.67 for 2nd, 0.42 for 3rd. Wins alone are too rare to tell combos
apart. A career that fails a goal scores 0. Rivals are our own best builds, not recorded players: compare combos, don't read the
percentage as a forecast."""
import argparse, json, math, os, pickle, random, re, statistics as S, sys, time, traceback
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
sys.path[:0] = [str(TOOLS), str(TOOLS / "out/all_umas")]
import career_sim as cs
import cm_race as cm
import decks as D
import run as R

STYLE = {1: "front", 2: "pace", 3: "late", 4: "end"}
STYLE_APT = dict(zip((1, 2, 3, 4), cm.APT[4:8]))
REF = dict(card=103102, speed=1300, stamina=600, power=1050, guts=750, wiz=1000, skills=[], **{a: 7 for a in cm.APT})
_files = {}


def load(path):
    if path not in _files:
        _files[path] = pickle.loads(Path(path).read_bytes())
    return _files[path]


def skill_job(job):
    """Mean raw time of the reference runner over some seeds, with a variant applied."""
    style, variant, seeds = job
    me = {**REF, "style": style, "mood": 4}
    if isinstance(variant, str):
        me[variant] += 100
    elif variant:
        me["skills"] = [(variant, 1)]
    field = [me] + [{**REF, "style": 1 + i % 4, "mood": 4} for i in range(8)]
    return [cm.race(field, s, random.Random(s))[1][0] for s in seeds]


def strength(build, meta, k, seed=0):
    """(share won, points) over k races."""
    wins = pts = 0
    for j in range(k):
        rng = random.Random(seed + j)
        pos = cm.race([build] + rng.sample(meta, 8), 900_000 + seed + j, rng)[0][0]
        wins += pos == 0
        pts += ((8 - pos) / 8) ** 3
    return wins / k, pts / k


def career(job):
    table, cfg, P, seed, style, meta, k = job
    cs.boot()
    s = cs.G.s
    if os.environ.get("UMA_SIM_SKILL_TABLE") != table:
        os.environ["UMA_SIM_SKILL_TABLE"] = table
        cs.measured_table.cache_clear()
    if not hasattr(s, "_cm_best"):
        s._cm_best = s._best_running_style
        s._best_running_style = lambda ci: s._cm_style if "max_vital" in ci else s._cm_best(ci)  # the trainee only
    s._cm_style = style
    try:
        cs.STRICT_GOALS = True
        random.seed(seed)
        st = cs.play(cs.new_career(cfg), P, True)
        ci = st["ci"]
        skills = [(x["skill_id"], x.get("level") or 1) for x in ci["skill_array"] if x["skill_id"] in global_skills()]
        b = {"card": ci["card_id"], "style": style, "skills": skills, **{a: ci[a] for a in (*cs.STATS, *cm.APT)},
             "ok": st["failed_goal"] is None, "gm": bool(st["gm_won"]), "score": cs.summary(st, P)["score"], "sp": ci["skill_point"]}
        b["win"], b["pts"] = strength(b, load(meta), k) if meta and b["ok"] else (0.0, 0.0)
        return b
    except BaseException:
        return {"error": traceback.format_exc()}


def global_skills():
    if "gs" not in _files:
        _files["gs"] = {r["id"] for r in json.loads(cm.DUMP.read_text(encoding="utf-8"))["skill_data"]}
    return _files["gs"]


def tourney(job):
    pool, i, k = load(job[0]), job[1], job[2]
    rng, pts = random.Random(i), 0
    for j in range(k):
        rivals = rng.sample([x for x in range(len(pool)) if x != i], 8)
        pts += ((8 - cm.race([pool[i]] + [pool[x] for x in rivals], i * 1000 + j, rng)[0][0]) / 8) ** 3
    return pts / k


def team_job(job):
    trio, meta, k = job
    meta, wins = load(meta), 0
    for j in range(k):
        rng = random.Random(j)
        mine = [{**rng.choice(b), "team": 1} for b in trio]
        pos, _ = cm.race(mine + rng.sample(meta, 6), 700_000 + j, rng)
        wins += pos.index(0) < 3
    return wins / k


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", default="cm")
    ap.add_argument("--scale", type=float, default=1)
    ap.add_argument("--style", choices=list(STYLE.values()), help="tune only umas running this style")
    ap.add_argument("--add", type=int, nargs="*", default=[], help="outfits to tune whatever their rank (needs --style); the best one also gets a deck search")
    a = ap.parse_args()
    sc = lambda x, lo: max(lo, round(x * a.scale))  # noqa: E731
    out = TOOLS / "out" / a.out
    out.mkdir(parents=True, exist_ok=True)
    os.environ["UMA_REGION"] = "jp"  # the careers; cm_race itself is always Global
    os.environ["UMA_SIM_CALIB"] = str(cs.SHARED_CALIB)
    g = cs.boot()
    from app import master_data as m
    names = json.loads((cm.DUMP.parent / "global_names.json").read_text(encoding="utf-8"))
    ids = json.loads((TOOLS / "out/all_umas/global_ids.json").read_text())
    base = json.loads((TOOLS / "career_gm_deck7.json").read_text(encoding="utf-8"))
    info = {int(c["id"]): c for c in g.tf._CARDS}
    chara = {r["id"]: r["chara_id"] for r in m.query("SELECT id, chara_id FROM support_card_data")}
    say = lambda *x: print(time.strftime("%H:%M"), *x, flush=True)  # noqa: E731
    uma = lambda c: names["uma"].get(str(c), str(c))  # noqa: E731
    sname = lambda i: names["skill"].get(str(i), str(i))  # noqa: E731

    def saved(name, make):
        f = out / f"{name}.pkl"
        if not f.exists():
            t = time.time()
            x = make()
            f.with_suffix(".tmp").write_bytes(pickle.dumps(x))
            f.with_suffix(".tmp").replace(f)
            say(f"{name} done in {(time.time() - t) / 60:.1f} min")
        return pickle.loads(f.read_bytes())

    with ProcessPoolExecutor(16, initializer=cs.boot) as ex:
        # ---- 1 skills ----
        def skills():
            rows = {r["id"]: r for r in json.loads(cm.DUMP.read_text(encoding="utf-8"))["skill_data"]}

            def fits(r, style):
                for p in ("1", "2"):
                    c = f"{r['precondition_' + p] or ''}&{r['condition_' + p] or ''}"
                    ok = True
                    for key, val in (("running_style", style), ("distance_type", 3), ("ground_type", 1)):
                        named = {int(v) for v in re.findall(rf"{key}==(\d)", c)}
                        ok &= not named or val in named
                    if ok and (p == "1" or r["condition_2"] not in (None, "", "0")):
                        return True
                return False
            cand = [int(i) for i in names["cost"] if int(i) in rows and rows[int(i)]["rarity"] in (1, 2)]
            seeds = list(range(sc(160, 8)))
            variants = [(st, v) for st in STYLE for v in [None, *cs.STATS, *[i for i in cand if fits(rows[i], st)]]]
            say(f"measuring {len(variants)} skill/style pairs x {len(seeds)} races")
            t = list(ex.map(skill_job, [(st, v, seeds) for st, v in variants], chunksize=1))
            res = {}
            for st in STYLE:
                mine = {v: x for (s2, v), x in zip(variants, t) if s2 == st}
                b = mine.pop(None)
                gain = {v: S.mean(p - q for p, q in zip(b, x)) for v, x in mine.items()}
                rate = max(1e-5, *(gain[k] / 100 for k in cs.STATS))  # seconds per point of the best stat
                table = {i: -1.0 for i in cand} | {v: gain[v] / rate for v in gain if not isinstance(v, str)}
                for x in {r["id"] for r in m.query("SELECT id FROM skill_data")} - set(rows):
                    table[x] = -1.0  # not in the Global client
                f = out / f"table_{st}.json"
                f.write_text(json.dumps({"values": table}), encoding="utf-8")
                res[st] = {"stat_ms_per_point": {k: gain[k] * 10 for k in cs.STATS}, "skills": {v: x for v, x in gain.items() if not isinstance(v, str)}}
            return res
        sk = saved("skills", skills)
        table = {st: str(out / f"table_{st}.json") for st in STYLE}

        def run(jobs, what):
            """jobs: {key: (cfg, policy, style, n, seed0)} -> {key: [builds]}"""
            flat = [(k, j) for k, v in jobs.items() for j in range(v[3])]
            rs = list(ex.map(career, [(table[jobs[k][2]], jobs[k][0], jobs[k][1], jobs[k][4] + j, jobs[k][2], meta, races) for k, j in flat], chunksize=2))
            bad = [r for r in rs if "error" in r]
            if bad:
                say(f"{what}: {len(bad)} errors, first: {bad[0]['error'].strip().splitlines()[-1]}")
            if len(bad) > len(rs) / 10:
                raise RuntimeError(bad[0]["error"])
            res = {k: [] for k in jobs}
            for (k, _), r in zip(flat, rs):
                if "error" not in r:
                    res[k].append(r)
            return res
        mean = lambda bs: sum(b["pts"] for b in bs) / max(1, len(bs))  # noqa: E731
        CM = {**cs.POLICIES["rating"], "rank_w": 0.05}
        races, meta = 12, None

        # ---- 2 umas ----
        def umas():
            jobs = {}
            for c in ids["umas"]:
                cfg, flags = R.config(base, c, m)
                if "parent" in flags:
                    continue  # the saved parents can't be used for this uma
                ci = cs.new_career(cfg)["ci"]
                if ci["proper_ground_turf"] < 6 or ci["proper_distance_middle"] < 6:
                    continue
                best = sorted(STYLE, key=lambda s: -ci[STYLE_APT[s]])
                for s in best[:2]:
                    if ci[STYLE_APT[s]] >= 7 or s == best[0]:
                        jobs[c, s] = (cfg, CM, s, sc(60, 3), 10_000)
            if a.scale < 0.2:
                jobs = dict(list(jobs.items())[:12])
            say(f"{len(jobs)} uma/style pairs x {sc(60, 3)} careers")
            return run(jobs, "umas")
        um = saved("umas", umas)

        def field(name, groups, k, per):
            """k builds spread evenly over the strongest 10% of a round robin, at most `per` of one uma."""
            pool = [b for bs in groups for b in bs if b["ok"]]
            f = str(out / f"pool_{name}.pkl")  # workers cache by path: one file per field
            Path(f).write_bytes(pickle.dumps(pool))
            rk = [x for x in ex.map(tourney, [(f, i, sc(30, 6)) for i in range(len(pool))], chunksize=4)]
            pick, seen = [], {}
            for i in sorted(range(len(pool)), key=lambda i: -rk[i])[:max(40, len(pool) // 10)]:
                c = pool[i]["card"]
                if seen.get(c, 0) < per:
                    seen[c] = seen.get(c, 0) + 1
                    pick.append(pool[i])
            step = max(1, len(pick) / k)
            pick = [pick[int(j * step)] for j in range(min(k, len(pick)))]
            return pick
        saved("meta1", lambda: field("meta1", um.values(), 60, 4 if a.scale >= 0.2 else 99))
        meta = str(out / "meta1.pkl")

        def rank1():
            items = [(k, b) for k, bs in um.items() for b in bs if b["ok"]]
            w = list(ex.map(strength_job, [(b, meta, 24) for _, b in items], chunksize=2))
            tot = {k: [0.0, 0.0] for k in um}
            for (k, _), (win, pts) in zip(items, w):
                tot[k][0] += pts
                tot[k][1] += win
            return {k: (tot[k][0] / len(um[k]), tot[k][1] / len(um[k])) for k in um}
        r1 = saved("rank1", rank1)
        top = sorted(r1, key=lambda k: -r1[k][0])
        for k in top[:15]:
            print(f"   {uma(k[0])} {STYLE[k[1]]}: points {r1[k][0]:.3f}, wins {r1[k][1]:.1%}, goals {S.mean(b['ok'] for b in um[k]):.0%}")
        # one style per uma going on, and no uma twice (a team can't hold two of one character)
        lead, used = [], set()
        pool = [k for k in top if not a.style or STYLE[k[1]] == a.style]
        if a.style:  # also the one whose finished careers race best: a failed career can be played again
            done = lambda k: r1[k][0] / max(0.1, S.mean(b["ok"] for b in um[k]))  # noqa: E731
            ace = max(pool, key=done)
            pool = [*[k for k in pool if k[0] // 100 != ace[0] // 100][:1], ace, *pool[1:]]
        for k in pool:
            if k[0] // 100 not in used:
                used.add(k[0] // 100)
                lead.append(k)
        lead = lead[:sc(8, 3)]
        added = [k for k in pool if k[0] in a.add]
        lead += [k for k in added if k not in lead]

        # ---- 3 training ----
        def training():
            rng = random.Random(7)
            pols = {"rating": CM, "friendship": {**CM, "bond": 9, "bond_until": 48}, "balanced": {**CM, "objective": "targets"}}
            for i in range(sc(45, 2)):
                tg = {"speed": rng.randrange(1200, 1501, 50), "stamina": rng.randrange(400, 1101, 50), "power": rng.randrange(800, 1401, 50),
                      "guts": rng.randrange(300, 1201, 50), "wiz": rng.randrange(600, 1301, 50)}
                pols[f"p{i}"] = {**CM, "objective": "targets", "targets": tg, "weights": {k: round(rng.uniform(0.6, 1.8), 2) for k in cs.STATS},
                                 "rank_w": rng.choice((0, 0.05, 0.15)), "bond": rng.choice((3, 6, 9)), "bond_until": rng.choice((36, 48)),
                                 "rest_at": rng.choice((25, 35, 45)), "skill_eff": rng.choice((0.25, 0.5))}
            def tune(k):
                cfg = R.config(base, k[0], m)[0]
                r = run({p: (cfg, P, k[1], sc(32, 3), 20_000) for p, P in pols.items()}, "training")
                best = sorted(r, key=lambda p: -mean(r[p]))[:6]
                again = run({p: (cfg, pols[p], k[1], sc(200, 4), 30_000) for p in dict.fromkeys([*best, "rating"])}, "training")
                win = max(again, key=lambda p: mean(again[p]))
                res = {"policy": pols[win], "name": win, "all": {p: mean(x) for p, x in again.items()}, "builds": again[win]}
                say(f"{uma(k[0])} {STYLE[k[1]]}: {win} {mean(again[win]):.3f} (rating {mean(again['rating']):.3f})")
                return res
            return {k: saved(f"training_{k[0]}_{k[1]}", lambda k=k: tune(k)) for k in lead}
        tr = saved("training", training)
        lead.sort(key=lambda k: -mean(tr[k]["builds"]))  # the deck search goes to the best after tuning
        saved("meta2", lambda: field("meta2", [*um.values(), *(x["builds"] for x in tr.values())], 60, 4 if a.scale >= 0.2 else 99))
        meta = str(out / "meta2.pkl")

        # ---- 4 decks ----
        def deck_search(k):
            cfg, P = R.config(base, k[0], m)[0], tr[k]["policy"]
            own = tuple(c for c, _ in cfg["deck"])
            pool = sorted(c for c in ids["supports"] if c in info and info[c]["rarity"] in ("SSR", "SR") and chara[c] != k[0] // 100)
            rng, total = random.Random(k[0]), {}
            legal = lambda d: len(d) == 6 and len({chara[c] for c in d}) == 6  # noqa: E731

            def go(decks, n, seed0):
                r = run({d: ({**cfg, "deck": [[c, 4] for c in d]}, P, k[1], n, seed0) for d in decks}, "decks")
                for d, bs in r.items():
                    t = total.setdefault(d, [0.0, 0])
                    t[0] += sum(b["pts"] for b in bs)
                    t[1] += len(bs)
                return r
            first = set()
            while len(first) < sc(1200, 30):
                d = rng.sample(pool, 6)
                if rng.random() < 0.6 and D.LINK not in d:
                    d[0] = D.LINK
                if legal(d):
                    first.add(tuple(sorted(d)))
            go(sorted(first), 6, 40_000)
            go([tuple(sorted(own))], 24, 41_000)
            for r in range(sc(10, 2)):
                scale = 1000  # card_effects' ridge is unit-free; keep the numbers readable
                eff = D.card_effects([(d, scale * t[0] / t[1]) for d, t in total.items()], pool)
                mu = scale * sum(t[0] for t in total.values()) / sum(t[1] for t in total.values())
                est = {d: (scale * t[0] + 16 * (mu + sum(eff[c] for c in d))) / (t[1] + 16) for d, t in total.items()}
                best = sorted(est, key=est.get, reverse=True)[:20]
                heat = max(1e-6, (max(eff.values()) - min(eff.values())) / 8)
                w = [math.exp((eff[c] - max(eff.values())) / heat) for c in pool]
                new = set(best[:10])
                for _ in range(20_000):
                    if len(new) >= sc(100, 12):
                        break
                    d = set(rng.choice(best))
                    if rng.random() < 0.3:
                        d = set(rng.sample(sorted(d | set(rng.choice(best))), 6))
                    for _ in range(rng.choice((1, 1, 2))):
                        d.discard(rng.choice(sorted(d)))
                    while len(d) < 6:
                        d.add(rng.choices(pool, w)[0])
                    if legal(d):
                        new.add(tuple(sorted(d)))
                go(sorted(new), 20, 50_000 + 1000 * r)
            good = sorted((d for d, t in total.items() if t[1] >= 20), key=lambda d: -(total[d][0] / total[d][1] - 0.3 / total[d][1] ** .5))[:sc(8, 2)]
            say(f"decks for {uma(k[0])}: {sum(t[1] for t in total.values()):,} careers")
            return {"own": cfg["deck"], "decks": good, "effects": eff}
        dk = {k: saved(f"decks_{k[0]}_{k[1]}", lambda k=k: deck_search(k)) for k in dict.fromkeys([*lead[:sc(3, 1)], *[k for k in lead if k in added][:1]])}

        # ---- 5 final ----
        races = 24

        def final():
            jobs = {}
            for k in lead:
                cfg, P = R.config(base, k[0], m)[0], tr[k]["policy"]
                jobs[k, "yours"] = (cfg, P, k[1], sc(400, 6), 80_000)
                for i, d in enumerate(dk.get(k, {}).get("decks", ())):
                    jobs[k, i] = ({**cfg, "deck": [[c, 4] for c in d]}, P, k[1], sc(400, 6), 80_000)
            return run(jobs, "final")
        fin = saved("final", final)

        def teams():
            """Trios of the best build sets: each runner is one of her set's best 10% of careers (the ones you'd enter)."""
            best = {}
            for (k, d), bs in fin.items():
                if k not in best or mean(bs) > mean(fin[k, best[k]]):
                    best[k] = d
            keep = {k: sorted(fin[k, d], key=lambda b: -b["pts"])[:max(2, len(fin[k, d]) // 10)] for k, d in best.items()}
            import itertools
            trios = [t for t in itertools.combinations(keep, 3) if len({k[0] // 100 for k in t}) == 3]
            w = list(ex.map(team_job, [([keep[k] for k in t], meta, sc(400, 20)) for t in trios]))
            return sorted(zip(w, trios), key=lambda x: -x[0]), best
        tm = saved("teams", teams) if len(lead) >= 3 else None

    # ---- report ----
    L = ["# Pisces Cup builds (Nakayama turf 2000 m, spring, sunny, firm, 9 runners)", "",
         "Wins = share of races won against 8 rivals from the strongest 10% of builds (11% = even). Points also count close places: 1st 1, 2nd 0.67, 3rd 0.42. Failed careers count as 0.", ""]
    L.append("## Best combinations")
    for (k, d), bs in sorted(fin.items(), key=lambda x: -mean(x[1])):
        ok = [b for b in bs if b["ok"]]
        if not ok:
            continue
        ten = sorted(ok, key=lambda b: -b["pts"])[:max(1, len(bs) // 10)]
        se = S.pstdev([b["pts"] for b in bs]) / len(bs) ** .5
        fin_deck = dk[k]["decks"][d] if d != "yours" else [c for c, _ in R.config(base, k[0], m)[0]["deck"]]
        L.append(f"\n### {uma(k[0])}, {STYLE[k[1]]}, {'your deck' if d == 'yours' else f'deck {d + 1}'}: points {mean(bs):.3f} +/-{1.96 * se:.3f}, wins {S.mean(b['win'] for b in bs):.1%}")
        L.append(f"- goals {len(ok) / len(bs):.0%}, Grand Masters {S.mean(b['gm'] for b in bs):.0%}, full score {S.mean(b['score'] for b in ok):,.0f}")
        L.append(f"- best 10% of careers: wins {S.mean(b['win'] for b in ten):.1%}, stats " + " / ".join(f"{k2} {S.mean(b[k2] for b in ten):.0f}" for k2 in cs.STATS))
        L.append(f"- average stats " + " / ".join(f"{k2} {S.mean(b[k2] for b in ok):.0f}" for k2 in cs.STATS))
        L.append("- deck: " + ", ".join(f"{info[c]['title']} {info[c]['rarity']} {info[c]['type']}" for c in fin_deck))
        cnt = {}
        for b in ten:
            for s, _ in b["skills"]:
                cnt[s] = cnt.get(s, 0) + 1
        L.append("- skills in the best careers: " + ", ".join(f"{sname(s)} {100 * n // len(ten)}%" for s, n in sorted(cnt.items(), key=lambda x: -x[1])[:18]))
    if tm:
        L += ["", "## Best teams (one team of 3 against 6 strong rivals; 33% = even)"]
        L += [f"- {w:.1%}: " + " + ".join(f"{uma(k[0])} ({STYLE[k[1]]})" for k in t) for w, t in tm[0][:8]]
    L += ["", "## Training settings behind them"]
    for k, x in tr.items():
        L.append(f"- {uma(k[0])} {STYLE[k[1]]}: {x['name']} " + json.dumps({q: x["policy"][q] for q in ("objective", "targets", "weights", "bond", "bond_until", "rest_at", "rank_w", "skill_eff")}))
    L += ["", "## What gains time on this track"]
    for st in STYLE:
        c = names["cost"]
        L.append(f"- **{STYLE[st]}** one stat point (ms): " + ", ".join(f"{k} {v:.2f}" for k, v in sk[st]["stat_ms_per_point"].items()))
        L.append("  - biggest gain: " + ", ".join(f"{sname(i)} {v * 1000:.0f}ms/{c[str(i)]}SP" for i, v in sorted(sk[st]["skills"].items(), key=lambda x: -x[1])[:20]))
    (out / "report.md").write_text("\n".join(L), encoding="utf-8")
    say("report:", out / "report.md")


def strength_job(job):
    return strength(job[0], load(job[1]), job[2])


if __name__ == "__main__":
    sys.stdout.reconfigure(errors="replace", encoding="utf-8")
    main()
