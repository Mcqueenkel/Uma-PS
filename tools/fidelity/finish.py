"""From the retry button to the finish screen, all five Global careers."""
from common import *
import base64, collections, copy, gzip
from app.simulation.scenario_format import decode_scenario

FAMS = "single_mode single_mode_team single_mode_live single_mode_free single_mode_venus".split()


def talk(fam, *endpoints):
    """[ts, endpoint, request, reply] of these endpoints of one career family, in time order."""
    out = []
    for ep in endpoints:
        for path in glob.glob(str(LIB / fam / f"{ep}*.jsonl")):
            if Path(path).name.split(".")[0] != ep:
                continue
            req = {}
            for line in open(path, encoding="utf-8", errors="ignore"):
                try:
                    p = json.loads(line)
                except ValueError:
                    continue
                if p["direction"] == "REQ":
                    req = p["data"].get("payload") or p["data"]
                else:
                    out.append([p["ts"], ep, req, p["data"].get("data") or {}])
    return sorted(out, key=lambda x: x[0])


def the_race(d):
    """(the trainee's start entry, the decoded race) of a race_start reply."""
    me = next(h for h in d["race_start_info"]["race_horse_data"] if h.get("single_mode_chara_id"))
    return me, decode_scenario(gzip.decompress(base64.b64decode(d["race_scenario"])))


def finish_place(d):
    """Where the trainee came in, read out of a race_start reply."""
    me, race = the_race(d)
    return race["results"][me["frame_order"] - 1].finish_order + 1


def retries():
    budget, places, offered, allowed = [], [], [], []
    for sid, fam in enumerate(FAMS, 1):
        used, stock, st, route, most = {}, 9, None, None, 0
        for ts, ep, req, d in talk(fam, "continue", "race_start", "race_entry", "race_end"):
            ci = d.get("chara_info") or {}
            most = max(most, (d.get("home_info") or {}).get("available_continue_num", 0))
            route = (ci.get("turn"), ci.get("route_race_id_array")) if ci else route
            if ep == "race_start":
                st = (ts, req.get("current_turn"), d)
            if ep != "continue":
                continue
            if st and st[1] == req.get("current_turn") and ts - st[0] < 60 and stock and route and route[0] == st[1]:
                pid = st[2]["race_start_info"]["program_id"]
                chara = {"scenario_id": sid, "route_race_id_array": route[1]}
                ctx = {"turn": st[1], "program_id": pid, "player_finish_order": finish_place(st[2]),
                       "is_goal": s._is_goal_race({}, pid, st[1]) or any(g[:2] == (st[1], pid) for g in s._route_goal_rows(tuple(route[1])))}
                offered.append(s._continue_offered(chara, ctx, [{"program_id": pid, "turn": st[1], "result_rank": 9}] * 9) == bool(ci))
            if ci:
                # a career joined midway starts from what its first reply says
                home, key = d["home_info"], ci["single_mode_chara_id"]
                top = 5 if sid == 4 else 3
                fake = used.setdefault(key, {s.STATE_KEY: {"data": {"chara_info": {"scenario_id": sid}}},
                                             s.CONTINUES_USED_KEY: top - 1 - home["available_continue_num"],
                                             "item_list_state": [{"item_id": 95, "number": 99}]})
                s.patch._servertime = lambda: int(ts)
                got = s._take_continue(fake, req["continue_type"]) and s._continue_counts(fake)
                budget.append(got and all(got[k] == home[k] for k in ("available_continue_num", "free_continue_num"))
                              and (req["continue_type"] == 2 or got["available_free_continue_num"] == 0))
                stock = (d.get("user_item") or {"number": 9})["number"]
                if st and st[1] == req.get("current_turn") and ts - st[0] < 60:
                    places.append(d["race_start_info"]["continue_num"] == st[2]["race_start_info"]["continue_num"] + 1)
        allowed.append(most == s._paid_continue_allowance({s.STATE_KEY: {"data": {"chara_info": {"scenario_id": sid}}}}))
    check("retry: how many a career gets, by scenario", sum(allowed), len(allowed))
    check("retry: one budget per career, 3 (Trackblazer 5), free one counts", sum(map(bool, budget)), len(budget))
    check("retry: which lost races it is offered for", sum(offered), len(offered))
    check("retry: continue_num counts the attempts of one race", sum(places), len(places))



def finishes():
    """(time, request, single_mode_finish_common, the new veteran) of every recorded finish."""
    for fam in FAMS:
        for ts, _, req, d in talk(fam, "finish"):
            q = d.get("single_mode_finish_common")
            if q:
                yield ts, req, q, next(t for t in q["trained_chara"] if t["trained_chara_id"] == q["trained_chara_id"])


def rewards(rows):
    items, bond_, camps = [], [], []
    for ts, _, q, new in rows:
        s.patch._servertime = lambda: int(ts)
        c = s._career_campaigns(new["scenario_id"])
        items.append(s._finish_rewards(new, c) == q["reward_item_info"]["add_item_list"])
        love = q["love_point_info"]
        got = sum(love[k + "_after"] - love[k + "_before"] for k in ("love_point", "love_point_pool"))
        bond_.append(int(s.bond.career_love_points(new["rank"]) * s._campaign_rate(c, 11) + 0.5) == got)
        camps.append([x["campaign_id"] for x in c] == (q["campaign_id_array"] or []))
    check("finish: Monies and Support Points paid", sum(items), len(items))
    check("finish: bond paid", sum(bond_), len(bond_))
    check("finish: campaigns named", sum(camps), len(camps))


# What no recording shows: trainings failed (20), the hot spring (97), a scenario's own counters.
UNSEEN = {20, 97, 152, 153, 154, 155, 162, 163, 180, 181, 182, 184, *range(233, 242), *range(269, 278)}


def race_facts():
    """{(viewer, trainee, turn, program): how the race was run} from every recorded race_start."""
    out = {}
    for fam in FAMS:
        for _, ep, req, d in talk(fam, "race_start", "venus_race_start"):
            d = d.get("venus_data_set") or d if ep != "race_start" else d
            if not d.get("race_scenario"):
                continue
            me, race = the_race(d)
            i = me["frame_order"] - 1
            second = next((r for r in race["results"] if r.finish_order == 1), None)
            rush = [h[i].temptation_mode for _, h in race["frames"]]
            out[req.get("viewer_id"), me["single_mode_chara_id"], req.get("current_turn"), d["race_start_info"]["program_id"]] = {
                "mood": me["motivation"],
                "rival_ranks": {h["chara_id"]: race["results"][h["frame_order"] - 1].finish_order + 1
                                for h in d["race_start_info"]["race_horse_data"] if h is not me and not h["mob_id"]},
                "win_margin_lengths": second and s.epithets.win_margin_lengths(second.finish_time - race["results"][i].finish_time),
                "rushed_count": sum(b and not a for a, b in zip([0] + rush, rush)),
                "skills_used": len({e["params"][1] for e in race["events"] if e["type"] == 3 and e["params"][0] == i})}
    return out


def epithets_in_career(rows):
    """chara_info.nickname_id_array while these careers were running, every 40th reply. Trackblazer's own come
    with their event, which the replay does not see (UNSEEN + those)."""
    careers = {(req.get("viewer_id"), q["chara_info"]["single_mode_chara_id"]): (q, new) for _, req, q, new in rows}
    how = {i for i, _, _, tree in s.epithets.catalogue() if any(
        w in repr(tree) for w in ("margin", "mood", "rushed", "skills_used", "beat_", "wins_against", "legacy"))}
    blind = how | UNSEEN | {i for i, *_ in s.epithets.trackblazer_run_epithets()}
    replies_ = [(req.get("viewer_id"), ep, d["chara_info"]) for fam in FAMS
                for _, ep, req, d in talk(fam, "race_end", "gain_skills", "venus_race_end") if d.get("chara_info")]
    replies_ = [(careers[v, ci["single_mode_chara_id"]], ep, ci) for v, ep, ci in replies_ if (v, ci["single_mode_chara_id"]) in careers][::40]
    right = n = 0
    for (q, new), ep, ci in replies_:
        races = [r for r in new["race_result_list"] if r["turn"] < ci["turn"] + (ep != "gain_skills" or ci["playing_state"] not in (1, 2))]
        ours = set(s.epithets.earned_ids(s.epithets.build_facts({"race_history": races}, ci, {}))) - blind
        real = set(ci["nickname_id_array"]) - blind
        right, n = right + len(ours & real), n + len(ours | real)
    check("epithets: the ones listed while the career runs", right, n, 99.5)


def epithet_awards(rows, run):
    """Every recorded career put through epithets.py; its epithets against the real ones."""
    right = false = missed = worn = 0
    how = {i for i, _, _, tree in s.epithets.catalogue() if any(
        w in repr(tree) for w in ("margin", "mood", "rushed", "skills_used", "beat_", "wins_against"))}
    for _, req, q, new in rows:
        ci, real = q["chara_info"], set(new["nickname_id_array"])
        seen = [run.get((req.get("viewer_id"), ci["single_mode_chara_id"], r["turn"], r["program_id"]))
                for r in new["race_result_list"]]
        facts = s.epithets.build_facts(
            {"race_history": [dict(r, **(x or {})) for r, x in zip(new["race_result_list"], seen)]},
            ci, {s.trained_chara.ROSTER_KEY: q["trained_chara"]})
        ours, blind = set(s.epithets.earned_ids(facts)), UNSEEN | (how if None in seen else set())
        if facts["legacy_count"] < 2:            # a borrowed parent's record is not in the reply
            blind = blind | {i for i, _, _, tree in s.epithets.catalogue() if "legacy" in repr(tree)}
        right += len(ours & real)
        false += len(ours - real - (blind & how))
        missed += len(real - ours - blind)
        worn += s.epithets.best_id(real) == new["nickname_id"]
    check("epithets: what the recordings can decide", right, right + false + missed)
    check("epithets: the one a new veteran wears", worn, len(rows))


def veterans(rows):
    """What a career leaves on its new veteran and on its parents."""
    grade, races, used, last = [], [], [], {}
    for _, req, q, new in sorted(rows, key=lambda r: r[0]):
        won = sum(r["result_rank"] == 1 for r in new["race_result_list"])
        grade.append(s.trained_chara._chara_grade_for(new["fans"], won, len(new["race_result_list"])) == new["chara_grade"])
        races.append(s.trained_chara._career_race_results({"data": {"race_history": new["race_result_list"]}}, {}) == new["race_result_list"])
        now = {t["trained_chara_id"]: t["succession_num"] for t in q["trained_chara"]}
        before = last.get(req.get("viewer_id"), {})
        parents = [q["chara_info"]["succession_trained_chara_id_%d" % i] for i in (1, 2)]
        if before and not set(now) - set(before) - {q["trained_chara_id"]}:       # no career finished in between
            used += [now[i] - before[i] == (i in parents) for i in now if i in before]
        used.append(now[q["trained_chara_id"]] == 0)
        last[req.get("viewer_id")] = now
    check("veteran: class from fans, wins and races", sum(grade), len(grade))
    check("veteran: race list kept as it was run", sum(races), len(races))
    check("veteran: succession_num is 0, and +1 for a parent", sum(used), len(used), 99)


def skill_screen():
    """handle_gain_skills run on each recorded purchase; what it answers against the real reply."""
    state, ok, n = {}, 0, 0
    s.state_store.get_state, s.state_store.save_state = lambda v: state, lambda v, new: None
    for fam in FAMS:
        for _, _, req, d in talk(fam, "gain_skills")[-150:]:
            real = d.get("chara_info")
            if not real or not req.get("gain_skill_info_array"):
                continue
            bought = {g["skill_id"] for g in req["gain_skill_info_array"]}
            before = dict(real, skill_point=99999, skill_array=[x for x in real["skill_array"] if x["skill_id"] not in bought],
                          playing_state=real["playing_state"] if real["state"] == 0 else 1)
            state = {s.STATE_KEY: {"data": {"chara_info": before, "home_info": {}}}}
            ours = s.handle_gain_skills(dict(req, viewer_id=1))["data"]["chara_info"]
            same = {x["skill_id"] for x in ours["skill_array"]} == {x["skill_id"] for x in real["skill_array"]}
            ok, n = ok + (same and ours["playing_state"] == real["playing_state"]), n + 1
    check("skill screen: playing_state and skills after a purchase", ok, n)


def commands():
    """A Slacker who does not show up, and commands no screen offers."""
    s.conditions.skips_training = lambda ci: True
    ok = n = strange = sent = 0
    for fam in FAMS:
        for _, _, req, d in talk(fam, "exec_command"):
            if not d.get("chara_info") or not req:
                continue
            sent, strange = sent + 1, strange + (req.get("command_type") not in (1, 3, 7, 8))
            if (d.get("command_result") or {}).get("result_state") == 10:
                before = {"data": {k: copy.deepcopy(d[k]) for k in ("chara_info", "home_info")}}
                ours = s._simulate_exec_command(before, req)["data"]
                ok, n = ok + (ours["command_result"] == d["command_result"] and
                              all(ours["chara_info"][k] == d["chara_info"][k] for k in ("vital", "speed", "stamina", "power", "guts", "wiz", "skill_point"))), n + 1
                assert s._simulate_exec_command(before, {"command_type": 9, "command_id": 999, "current_turn": 42}) is None
    if n:       # the one recorded no-show has since rolled out of api_library
        check("commands: Slacker's no-show costs nothing, result_state 10", ok, n)
    check("commands: only types 1, 3, 7, 8 are ever sent", sent - strange, sent)


def scenario_sparks():
    """How often a cleared career rolls its scenario's own spark. Carriers in the lineage (x1.1 each) are not
    looked up here, so the real count must lie between none (-3 sigma) and six of them (+3 sigma)."""
    s.random.random, keep, ok, n = lambda: s.odds, s.random.random, 0, 0
    for sid, fam in enumerate(FAMS[1:], 2):
        group = s._SCENARIO_SPARK_GROUP[sid]
        rolls = [d["single_mode_factor_select_common"]["factor_select_info_array"][0]["factor_info_array"]
                 for _, _, req, d in talk(fam, "factor_select") if d and req.get("current_turn") == 78]
        got, chance = sum(any(f["factor_id"] // 100 == group for f in r) for r in rolls), 0
        for odds in range(100):
            s.odds = odds / 100
            chara = {"scenario_id": sid, "state": 3, "turn": 78, "skill_array": []}
            chance += any(f["factor_id"] // 100 == group for f in s._roll_career_factors(chara, [{"result_rank": 1}])) / 100
        sigma = (len(rolls) * chance * (1 - chance)) ** .5
        ok, n = ok + (len(rolls) * chance - 3 * sigma <= got <= len(rolls) * chance * 1.1 ** 6 + 3 * sigma), n + 1
    s.random.random = keep
    check("sparks: how often the scenario's own one appears, by scenario", ok, n)


def jp_spark_screen():
    """The Japanese spark screen has every field a real reply has (their shapes: data/jp/response_schema.json)."""
    shapes = json.load(open(ROOT / "server/data/jp/response_schema.json", encoding="utf-8"))["endpoints"]
    state = {"career_factor_roll": {"rolls": [{"lottery_id": 1, "factors": [{"factor_id": 101, "level": 0}]}], "rank_score": 1, "rank": 1},
             s.STATE_KEY: {"data": {"chara_info": {"card_id": 100101, "speed": 300}}}, "coin_info_state": {"fcoin": 9999, "coin": 0}}
    s.state_store.get_state, s.state_store.save_state = lambda v: state, lambda v, new: None

    def missing(shape, got, at):
        if shape and shape["t"] == "map":
            return [m for k, v in shape["f"].items() for m in ([at + k] if k not in got else missing(v, got[k], at + k + "."))]
        if shape and shape["t"] == "array" and shape["e"]:
            return missing(shape["e"], got[0], at) if got else [at]
        return []
    lost = missing(shapes["single_mode_onsen/factor_select"], s._jp_factor_select(1, state, state["career_factor_roll"], {})["data"], "")
    again = s._jp_factor_lottery(1, state, state[s.STATE_KEY], state["career_factor_roll"], {"request_lottery_type": s._LOT_COIN})
    lost += missing(shapes["single_mode_onsen/factor_lottery"], again["data"], "") if again.get("data") else ["refused"]
    lost = {x for x in lost if not x.endswith(("effected_trainer_skill_id_array", "before_factor_id"))}   # added on the way out
    print("   ", lost) if lost else None
    check("sparks: fields of the Japanese screen", 2 - len(lost), 2)


rows = list(finishes())
retries()
rewards(rows)
epithets_in_career(rows)
epithet_awards(rows, race_facts())
veterans(rows)
skill_screen()
commands()
scenario_sparks()
jp_spark_screen()
done()
