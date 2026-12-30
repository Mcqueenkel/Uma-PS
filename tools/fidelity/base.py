"""Shared-engine rules: final score, skill tiers, one-line rules."""
from common import *
from app import rating_formula, training_formula as tf


def scores():
    seen = {}
    for _ts, d in replies("single_mode*/finish*.jsonl"):
        q = d.get("single_mode_finish_common") or d
        for t in q.get("trained_chara") or () if isinstance(q, dict) else ():
            seen[(t["trained_chara_id"], t["rank_score"])] = t
    check("rank score of real trained umas", sum(rating_formula.get_career_score(t) == t["rank_score"]
                                                for t in seen.values()), len(seen))


def tiers():
    """No real trainee holds two tiers of a skill group, and a purchase here leaves none either."""
    real = [[x["skill_id"] for x in (d.get("chara_info") or {}).get("skill_array") or ()]
            for _ts, d in replies("single_mode*/gain_skills*.jsonl")]
    real = [r for r in real if r]
    kept = 0
    for ids in real:
        got = [{"skill_id": i, "level": 1} for i in ids]
        s._drop_lower_tiers(got)
        kept += [x["skill_id"] for x in got] == ids
    check("skill purchases: every real skill list is left alone", kept, len(real))
    pairs = master_data.query(
        "SELECT a.id lo, b.id hi FROM skill_data a JOIN skill_data b ON a.group_id=b.group_id AND a.group_rate=1 "
        "AND b.group_rate=2 WHERE a.id > 200000 AND b.id > 200000")
    ok = 0
    for p in pairs:
        got = [{"skill_id": p["lo"], "level": 1}, {"skill_id": p["hi"], "level": 1}]
        s._drop_lower_tiers(got)
        ok += [x["skill_id"] for x in got] == [p["hi"]]
    check("skill purchases: the better tier replaces the lower", ok, len(pairs))


def rules():
    """Rules one assert each can hold."""
    from app.scenarios.trackblazer import impl as tb, shop
    from app.scenarios.grand_live import impl as gl
    st = {"win_points": 0, "prev_win_points": 210}
    tb.add_win_points(st, 60), tb.add_win_points(st, 40)
    live = {"raise_cap_after_turn": 24, "token_cap": 200}
    gl._set_tokens(live, {t: 50 for t in gl.PERF_TYPES})
    gl.settle_lives({gl.STATE_KEY: live})
    ok = [st["win_points"] == 100 and st["prev_win_points"] == 210,
          shop._LIMITED_LIFETIME == 3,
          set(gl._tokens(live).values()) == {60} and live["token_cap"] == 250,
          s._appraisal_chance(1, 102) == s._appraisal_chance(2, 103) == 1.0,
          s._FACTOR_RELOTTERY_LIMIT == 1,
          tf._apply_stat_cap(1, 1199, 1600) == 1 and tf._apply_stat_cap(2, 1199, 1600) == 2,
          config.get("force_failure_rate") is None]
    for path in ("server/client_config.json", "server/data/jp/client_config.json"):
        ok.append(json.loads((ROOT / path).read_text(encoding="utf-8")).get("force_failure_rate") is None)
    check("one-line rules", sum(ok), len(ok))
    if not all(ok):
        print("     ", ok)


scores(), tiers(), rules()
done()
