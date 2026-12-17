"""Best deck for a trainee out of every SSR/SR support card at max limit break. Saved per phase; run again to resume.
decks.py OUT SCALE card [card ...]      SCALE 1 = full search (~65k careers per trainee), 0.02 = smoke test
Score = average final rating with a failed career counted as 0, so an unsafe deck can't win on rating alone.
  1 random decks -> a least-squares estimate of what each card adds
  2 rounds of mutating / crossing the best decks, proposals weighted by that estimate
  3 the leaders and the original deck again on fresh seeds (the only numbers to quote)"""
import json, math, os, pickle, random, sys, time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import run as R
cs = R.cs
LINK = 30137  # Grand Masters' own card


def solve(A, b):
    """Gaussian elimination with pivoting (no numpy in the server's venv)."""
    n = len(b)
    M = [row[:] + [y] for row, y in zip(A, b)]
    for i in range(n):
        p = max(range(i, n), key=lambda r: abs(M[r][i]))
        M[i], M[p] = M[p], M[i]
        for r in range(i + 1, n):
            f = M[r][i] / M[i][i]
            if f:
                M[r] = [x - f * y for x, y in zip(M[r], M[i])]
    x = [0.0] * n
    for i in reversed(range(n)):
        x[i] = (M[i][n] - sum(M[i][j] * x[j] for j in range(i + 1, n))) / M[i][i]
    return x


def card_effects(data, pool):
    """Ridge fit: deck score ~ mean + sum of card effects."""
    ix = {c: i for i, c in enumerate(pool)}
    mu = sum(y for _, y in data) / len(data)
    A = [[0.0] * len(pool) for _ in pool]
    b = [0.0] * len(pool)
    for i in range(len(pool)):
        A[i][i] = 8.0
    for deck, y in data:
        for c in deck:
            b[ix[c]] += y - mu
            for d in deck:
                A[ix[c]][ix[d]] += 1
    return dict(zip(pool, solve(A, b)))


def main():
    out, scale = HERE / sys.argv[1], float(sys.argv[2])
    out.mkdir(exist_ok=True)
    os.environ["UMA_REGION"] = "jp"
    os.environ["UMA_SIM_CALIB"] = str(cs.SHARED_CALIB)
    base = json.loads((R.TOOLS / "career_gm_deck7.json").read_text(encoding="utf-8"))
    g = cs.boot()
    cs.STRICT_GOALS = True
    from app import master_data as m
    chara = {r["id"]: r["chara_id"] for r in m.query("SELECT id, chara_id FROM support_card_data")}
    info = {int(c["id"]): c for c in g.tf._CARDS}
    on_global = set(json.loads((HERE / "global_ids.json").read_text())["supports"])  # only cards the Global client has
    universe = cs.skill_universe
    S = lambda x, lo: max(lo, round(x * scale))  # noqa: E731
    with ProcessPoolExecutor(16, initializer=cs.boot) as ex:
        class Shared:
            def __init__(self, *a, **k): pass
            def __enter__(self): return ex
            def __exit__(self, *a): return False
        cs.ProcessPoolExecutor = Shared
        for card in map(int, sys.argv[3:]):
            done = out / f"{card}.pkl"
            if done.exists():
                continue
            t0 = time.time()
            cfg, flags = R.config(base, card, m)
            own = [(c, lb) for c, lb in cfg["deck"]]
            pool = sorted(c for c, x in info.items() if x["rarity"] in ("SSR", "SR") and c in on_global and c in chara and chara[c] != card // 100)

            # one skill table covering every card's hints, so decks are valued alike
            def everything(cfg, ci, style):
                found = set()
                for i in range(0, len(pool), 6):
                    six = pool[i:i + 6]
                    c2 = {**ci, "support_card_array": [{"support_card_id": c, "position": j + 1, "limit_break_count": 4, "exp": 10 ** 9}
                                                       for j, c in enumerate(six)]}
                    found.update(universe(cfg, c2, style))
                return sorted(found)
            tables = out / f"tables_{card}"
            tables.mkdir(exist_ok=True)
            root, os.environ["UMA_DATA_ROOT"] = os.environ["UMA_DATA_ROOT"], str(tables)
            cs.skill_universe = everything
            try:
                cs.measure_skills(cfg, 8 if scale >= 0.5 else 1, 16)
            finally:
                cs.skill_universe, os.environ["UMA_DATA_ROOT"] = universe, root
            table = os.environ["UMA_SIM_SKILL_TABLE"]

            def play(decks, n, seed0, policy="rating"):
                jobs = [(table, ({**cfg, "deck": [list(x) if isinstance(x, tuple) else [x, 4] for x in d]}, cs.POLICIES[policy],
                                 seed0 + j, True, True)) for d in decks for j in range(n)]
                res = list(ex.map(R.one, jobs, chunksize=4))
                bad = [r for r in res if "error" in r]
                if bad:
                    print(f"  {len(bad)} errors: {bad[0]['error'].strip().splitlines()[-1]}", flush=True)
                return [[r for r in res[i * n:(i + 1) * n] if "error" not in r] for i in range(len(decks))]

            score = lambda rs: sum(r["score"] if r["failed_goal"] is None else 0 for r in rs) / max(1, len(rs))  # noqa: E731
            legal = lambda d: len(d) == 6 and len({chara[c] for c in d}) == 6  # noqa: E731
            rng = random.Random(card)

            def rand_deck():
                while True:
                    d = tuple(sorted(rng.sample(pool, 6)))
                    if rng.random() < 0.5 and LINK not in d:
                        d = tuple(sorted((LINK, *d[1:])))
                    if legal(d):
                        return d
            total, n1 = {}, 8  # deck -> [sum, careers]

            def add(decks, rss):
                for d, rs in zip(decks, rss):
                    t = total.setdefault(d, [0.0, 0])
                    t[0] += score(rs) * len(rs)
                    t[1] += len(rs)
            first = list({rand_deck() for _ in range(S(2500, 40))})
            add(first, play(first, n1, 1_000_000))
            start = tuple(sorted(c for c, _ in own))
            add([start], play([start], 24, 1_500_000))
            print(f"{time.strftime('%H:%M')} {card} {len(first)} random decks done, {time.time() - t0:.0f}s", flush=True)
            rounds = S(12, 2)
            for k in range(rounds):
                eff = card_effects([(d, t[0] / t[1]) for d, t in total.items()], pool)
                mu = sum(t[0] for t in total.values()) / sum(t[1] for t in total.values())
                # noisy means are pulled to the fit's own prediction (worth 16 careers)
                est = {d: (t[0] + 16 * (mu + sum(eff[c] for c in d))) / (t[1] + 16) for d, t in total.items()}
                best = sorted(est, key=est.get, reverse=True)[:20]
                heat = max(1.0, (max(eff.values()) - min(eff.values())) / 8)
                w = [math.exp((eff[c] - max(eff.values())) / heat) for c in pool]
                new = set(best[:10])  # re-run the leaders too: more careers on them
                for _ in range(20_000):
                    if len(new) >= S(120, 16):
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
                new = sorted(new)
                add(new, play(new, 24, 2_000_000 + k * 1000))
            eff = card_effects([(d, t[0] / t[1]) for d, t in total.items()], pool)
            lead = sorted((d for d, t in total.items() if t[1] >= 24), key=lambda d: total[d][0] / total[d][1] - 4000 / total[d][1] ** .5, reverse=True)[:S(16, 3)]
            final = [tuple(own), *lead]
            n = S(600, 8)
            fin = {p: play(final, n, 5_000_000, p) for p in ("rating", "friendship")}
            tmp = done.with_suffix(".tmp")
            tmp.write_bytes(pickle.dumps({"card": card, "flags": flags, "final": final, "res": fin, "effects": eff, "total": total}))
            tmp.replace(done)
            print(f"{time.strftime('%H:%M')} {card} {flags or ''} finished in {(time.time() - t0) / 60:.1f} min, {sum(t[1] for t in total.values()) + 2 * n * len(final):,} careers")
            for p, rows in fin.items():
                order = sorted(range(len(final)), key=lambda i: -score(rows[i]))
                for i in [0, *[i for i in order if i][:5]]:
                    rs = rows[i]
                    ok = [r["score"] for r in rs if r["failed_goal"] is None]
                    print(f"  {p:<10} {'YOUR DECK' if i == 0 else ''} score {score(rs):,.0f} goals {len(ok) / len(rs):.0%} "
                          f"GM {sum(bool(r['gm_won']) for r in rs) / len(rs):.0%} rating {sum(ok) / max(1, len(ok)):,.0f}: "
                          + ", ".join(f"{info[c]['title']} {info[c]['rarity']} {info[c]['type']} ({c})"
                                      for c in (x[0] if isinstance(x, tuple) else x for x in final[i])), flush=True)


if __name__ == "__main__":
    sys.stdout.reconfigure(errors="replace")
    main()
