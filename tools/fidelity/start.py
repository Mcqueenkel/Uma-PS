"""The start of a career and the shared turn events."""
import re, subprocess
from concurrent.futures import ThreadPoolExecutor
from common import *
from app.scenarios.venus import impl as venus

FAMILIES = "single_mode single_mode_team single_mode_live single_mode_free single_mode_venus".split()


def flow(family, *endpoints):
    """The recorded packets of a career family in time order: (endpoint, is_request, payload)."""
    out = []
    for ep in endpoints:
        for path in LIB.glob(f"{family}/{ep}*.jsonl"):
            for line in open(path, encoding="utf-8", errors="ignore"):
                try:
                    o = json.loads(line)
                    d = o["data"].get("payload" if o["direction"] == "REQ" else "data") or {}
                except (ValueError, AttributeError, KeyError):
                    continue
                out.append((o["ts"], ep, o["direction"] == "REQ", d))
    return [row[1:] for row in sorted(out, key=lambda row: row[0])]


def goal_pay():
    """A goal cleared without a race pays 3 to every stat and 20 SP, scaled like a race reward."""
    ok = n = on_time = 0
    for family in FAMILIES:
        prev, event_id, wisdom = None, 0, {}
        for ep, request, d in flow(family, "check_event", "exec_command"):
            if request:
                event_id = d.get("event_id") if ep == "check_event" else 0
                continue
            ci = d.get("chara_info")
            if not ci:
                continue
            head = ((prev or {}).get("unchecked_event_array") or [None])[0]
            if head and head["play_timing"] == 6 and head["event_id"] == event_id \
                    and head["event_contents_info"].get("show_clear") == 1:
                was = prev["chara_info"]
                paid = {ci[k] - was[k] for k in ("speed", "stamina", "power", "guts", "wiz")}
                fs = {venus.STATE_KEY: {"active": wisdom}}
                n += 1
                on_time += any(g[2] in (2, 3) and g[0] == was["turn"] for g in s._route_all_goals(tuple(was["route_race_id_array"])))
                ok += (paid, ci["skill_point"] - was["skill_point"]) == (
                    {s._scale_race_reward(s._GOAL_CLEAR_STATS, was | {"turn": wisdom.get("turn")}, fs)},
                    s._scale_race_reward(s._GOAL_CLEAR_SP, was | {"turn": wisdom.get("turn")}, fs))
                wisdom = {}
            for w in (d.get("venus_data_set") or {}).get("venus_spirit_active_effect_info_array") or ():
                wisdom = {"chara_id": w["chara_id"], "group": w["effect_group_id"], "turn": w["begin_turn"]}
            if wisdom and wisdom["turn"] < ci["turn"] - 1:
                wisdom = {}
            prev = d
    check("passive goals: +3 / 20 SP x race bonus, the real pay", ok, n)
    check("passive goals: announced on their deadline turn, after the command", on_time, n)


def hints():
    """The '!' of a deck card: 7% x (1 + its hint frequency) in every career. Unity Cup (no '!' on a
    card with a flame) and Grand Masters (Godolphin) add their own rule and are left out. Only boards
    first seen on a new turn count: the bot trains where a hint is, so later ones hold 18% more."""
    close = 0
    for family in ("single_mode", "single_mode_live", "single_mode_free"):
        want, real, asked, seen = 0, 0, None, set()
        for _ep, request, d in flow(family, "exec_command"):
            if request:
                asked = d.get("current_turn")
                continue
            ci = d.get("chara_info") or {}
            key = ci.get("start_time"), ci.get("turn")
            if not asked or key[1] != asked + 1 or key in seen:
                continue
            seen.add(key)
            levels = s._deck_support_card_levels(ci)
            for c in d["home_info"]["command_info_array"]:
                for pos in (c.get("training_partner_array") or ()) if c["command_type"] == 1 else ():
                    sid = s._card_id_at_position(ci, pos)
                    if sid:
                        want += s._skill_hint_chance(sid, levels.get(sid))
                        real += pos in (c.get("tips_event_partner_array") or ())
        print(f"     {family}: {real} hints real, {want:.0f} expected")
        close += abs(real - want) <= 3 * want ** 0.5
    check("skill hint '!' as often as real (3 sigma)", close, 3)


def secrets():
    """A trainee's secret story (other than an "After the X") plays right after the race that earns it."""
    wire = {r["b"] or r["a"]: r["a"] for r in master_data.query(
        "SELECT story_id a, short_story_id b FROM single_mode_story_data WHERE story_id BETWEEN 501000000 AND 501999999")}
    ok = n = 0
    s.CURRENT_ENDPOINT.set("single_mode/race_out")
    for family in FAMILIES:
        if family == "single_mode_free":        # no secret stories in Trackblazer
            continue
        chain, history = None, []
        for ep, request, d in flow(family, "race_end", "race_out", "exec_command", "check_event"):
            ci = d.get("chara_info")
            if request or not ci or not ci.get("card_id"):
                continue
            history = d.get("race_history") or history
            if ep in ("race_end", "exec_command"):
                chain = None
            elif ep == "race_out":
                chain = []
            events = d.get("unchecked_event_array") or []
            if chain is None:
                continue
            chain += events
            if events or not history or history[-1]["turn"] != ci["turn"]:
                continue        # the chain is complete at the first reply without an event
            stories = {sid: ev for sid, _t, ev in s._secret_events_for(ci["card_id"]) if s._after_race_title(sid) is None}
            before = s._secret_context({}, {"chara_info": {**ci, "turn": ci["turn"] - 1}, "race_history": history[:-1]})
            full = {s.event_engine.FIRED_EVENTS_KEY: [i for i, ev in stories.items() if s.secret_events.is_eligible(ev, before)]}
            real = [(wire.get(e["story_id"], e["story_id"]), e["event_id"], e["play_timing"]) for e in chain]
            real = [e for e in real if e[0] in stories]
            answer, chain = {"data": {}}, None
            if ci["turn"] <= 72:
                s._maybe_fire_secret_event(full, {"data": {"chara_info": ci, "race_history": history}}, answer)
            mine = [(wire.get(e["story_id"], e["story_id"]), e["event_id"], e["play_timing"])
                    for e in answer["data"].get("unchecked_event_array") or ()]
            if real or mine:
                n += 1
                ok += real == mine
                if real != mine:
                    print("    ", family, ci["turn"], "real", real, "here", mine)
    check("secret stories: after the race that earns them, id and timing", ok, n)


def loads():
    """load with no career running is refused with 102 in every career family; with one running, the
    other families' load is refused with 205."""
    codes = {}
    for family in FAMILIES:
        for path in LIB.glob(f"{family}/load*.jsonl"):
            for line in open(path, encoding="utf-8", errors="ignore"):
                if '"response_code": 102' in line or '"response_code": 205' in line:
                    code = json.loads(line)["data"]["response_code"]
                    codes[code] = codes.get(code, 0) + 1
    keep, answers = s.state_store.get_state, []
    for state in (None, {s.STATE_KEY: {"data": {"chara_info": {"scenario_id": 3}}}}):
        s.state_store.get_state = lambda viewer_id: state
        s.CURRENT_ENDPOINT.set("single_mode/load")
        try:
            answers.append(s.handle_load({"viewer_id": 0})["data_headers"].get("result_code"))
        except Exception:       # no answer
            answers.append(None)
    s.state_store.get_state = keep
    check("load without a career, or from another family: refused as real", sum(codes.get(a, 0) for a in answers), sum(codes.values()))


def shortening():
    """The event-shortening setting picks the short or the full story id."""
    pair = {}
    for r in master_data.query("SELECT story_id a, short_story_id b FROM single_mode_story_data "
                               "WHERE short_story_id>0 AND short_story_id<>story_id"):
        pair[r["a"]] = pair[r["b"]] = (r["a"], r["b"])
    ok, n = [0] * 4, [0] * 4
    # the older recordings beside api_library hold the settings 2 and 3
    for path in [p for ep in ("check_event", "exec_command", "*race_out")
                 for p in LIB.parent.glob(f"{LIB.name}*/single_mode*/{ep}*.jsonl")]:
        for line in open(path, encoding="utf-8", errors="ignore"):
            if '"unchecked_event_array": [{' not in line:
                continue
            try:
                d = json.loads(line)["data"].get("data") or {}
            except (ValueError, AttributeError, KeyError):
                continue
            state = (d.get("chara_info") or {}).get("short_cut_state")
            for e in d.get("unchecked_event_array") or ():
                sid = e["story_id"]
                if sid in pair and state is not None:
                    n[state] += 1
                    ok[state] += all(s._short_cut_story_id(x, state, e["event_id"]) == sid
                                     for x in {pair[sid][1], sid})
    for state, name in enumerate(("off", "all events", "scenario events", "trainee events")):
        if n[state] or state < 2:
            check(f"event shortening {state} ({name}): the served story id", ok[state], n[state])


def starts():
    """The turn-1 trainee built here for every recorded start, from the same card, deck and parents."""
    from app.fixtures import templates
    # the older recordings beside api_library hold the support cards between two level breakpoints
    both = f"../{LIB.name}*/"
    parents = {t["trained_chara_id"]: t for _ts, d in replies(both + "load/index*.jsonl") for t in d.get("trained_chara") or ()}
    template = templates.first("single_mode/start") or templates.first("single_mode_team/start")
    template = template.response_copy()["data"]["chara_info"]
    s._roster_by_trained_id = lambda v: parents
    exact = {"race_running_style": [0, 0], "support_card_array": [0, 0]}
    lineage, rented = [0, 0], [0, 0]
    tc, lent = s.trained_chara, {}
    for _ts, d in replies(both + "pre_single_mode/index*.jsonl"):
        for h in (d.get("succession_trained_chara_data") or {}).get("succession_trained_chara_array") or ():
            lent.setdefault(h["viewer_id"], {})[h["trained_chara_id"]] = h
    tc._load_starter_trained_chara = lambda v: list(lent.get(v, {}).values())
    tc._get_or_seed_roster = lambda v: []
    for path in LIB.parent.glob(f"{LIB.name}*/single_mode*/start*.jsonl"):
        ask = None
        for line in open(path, encoding="utf-8"):
            o = json.loads(line)
            if o["direction"] == "REQ":
                ask = (o["data"].get("payload") or {}).get("start_chara")
                continue
            got = ((o["data"] or {}).get("data") or {}).get("single_mode_start_common")
            if not (got and ask):
                continue
            ci = got["chara_info"]
            s._owned_card = lambda v, c: {k: ci[k] for k in ("rarity", "talent_level")}
            # the player (viewer 0 here) owns five of the cards, the lender the sixth
            s._owned_support = lambda v: {c["support_card_id"]: c for c in ci["support_card_array"]
                                          if c["owner_viewer_id"] == v}
            loan = ask.get("rental_succession_trained_chara") or {}
            borrowed = loan.get("trained_chara_id") and tc.rental_copy(0, loan)
            if borrowed:
                parents[borrowed["trained_chara_id"]] = borrowed
                ask["succession_trained_chara_id_2"] = borrowed["trained_chara_id"]
                borrower = ask, borrowed
            mine = s._build_start_chara_info(0, ask, template)
            for k, tally in exact.items():
                tally[0] += mine[k] == ci[k]
                tally[1] += 1
            if ask["succession_trained_chara_id_1"] in parents and ask["succession_trained_chara_id_2"] in parents:
                # the card's own hints (bought before the career) are not known here
                own = {master_data.skill_tip_key(r["skill_id"]) for r in master_data.query(
                    "SELECT skill_id FROM available_skill_set WHERE available_skill_set_id=?", (ci["card_id"],))}
                tips, real = ({(x["group_id"], x["rarity"], x["level"]) for x in c["skill_tips_array"]} for c in (mine, ci))
                stats = ("speed", "stamina", "power", "guts", "wiz")
                tally = rented if borrowed else lineage
                tally[0] += (all(mine[k] == ci[k] for k in (*stats, *("max_" + k for k in stats), *s._APTITUDE_FIELDS))
                             and tips <= real and {x[:2] for x in real - tips} <= own)
                tally[1] += 1
            ask = None
    for k, (ok, n) in exact.items():
        check(f"career start: {k}", ok, n)
    check("career start: stats, caps, aptitudes and hints from the parents", *lineage)
    rows = [tuple(r) for r in master_data.query("SELECT factor_type, value_1, value_2, add_point "
                                                "FROM succession_initial_factor WHERE factor_type<3")]
    check("career start: the server's spark tables are the game data's", sum(
        s._pink_steps(a) == s._pink_steps(min(b, 99)) == n if t == 2 else
        (s._CAP_INCREASE_BY_STAR if b else s._INHERIT_BLUE)[a] == n for t, a, b, n in rows), len(rows))
    check("career start: the same with a borrowed parent", *rented)
    # the client knows a borrowed parent from the start reply alone (the last recorded loan, played here)
    state = {tc.RENTAL_PARENT_KEY: borrower[1]}
    s.state_store.get_state, s.state_store.save_state = lambda v: state, lambda v, new: state.update(new)
    given = s._seed_dynamic_career(0, borrower[0])["data"]["add_trained_chara_array"]
    check("career start: the reply hands over the borrowed parent",
          [h["trained_chara_id"] for h in given] == [borrower[0]["succession_trained_chara_id_2"]], 1)


def failures():
    """A failed training plays the mild event under 20%, from 20% the worst one as often as the failure rate.
    Both libraries, 130 failures: the shared 7048/7049/7050 only at summer camp (69 of 69), the trainee's
    own 7043/7014/7015 at home (39 of 39); 7043 and 7048 at 4-17%, 7014 and 7049 at 21-61%."""
    ev = s.single_mode_events
    events = set(ev._FAIL_STORY_SUFFIX)
    ok = n = worst = expected = var = 0
    for family in FAMILIES:
        shown, ask = None, {}
        for ep, request, d in flow(family, "check_event", "exec_command"):
            if request:
                ask = d
                continue
            ci = d.get("chara_info")
            if not ci:
                continue
            if ep == "exec_command" and (d.get("command_result") or {}).get("result_state") == 1 and shown \
                    and (shown["turn"], shown["vital"]) == (ask.get("current_turn"), ask.get("current_vital")):
                cid = ask["command_id"]
                real = next((e for e in d["unchecked_event_array"] if e["event_id"] in events), None)
                rate = shown["rates"].get(cid)
                if real and rate is not None:
                    mine = {ev.roll_fail_event(rate, cid in s._CAMP_BASE_BY_ID, ci["scenario_id"]) for _ in range(500)}
                    entry = ev.failure_event_entry(real["event_id"], ci["card_id"] // 100, False)
                    n += 1
                    ok += real["event_id"] in mine and all(
                        entry[k] == real[k] for k in ("story_id", "chara_id", "play_timing"))
                    if 20 <= rate < 80:
                        worst += real["event_id"] in ev.WORST_FAIL_EVENTS
                        expected += rate / 100
                        var += rate / 100 * (1 - rate / 100)
            if d.get("home_info"):
                shown = {"turn": ci["turn"], "vital": ci["vital"],
                         "rates": {c["command_id"]: c["failure_rate"] for c in d["home_info"]["command_info_array"]
                                   if c["command_type"] == 1}}
    check("failed training: the event served", ok, n)
    check(f"failed training at 20-79%: {worst} worst events, {expected:.1f} expected",
          abs(worst - expected) <= 2 * var ** .5, 1)


def random_races():
    """The JBC race group of turns 45 and 69 is drawn per career, and the race lists show it."""
    drawn, lists = {}, []
    for path in LIB.glob("single_mode*/*.jsonl"):
        if path.name.startswith("race_end"):      # lists the whole slot on a goal turn too
            continue
        for line in open(path, encoding="utf-8", errors="ignore"):
            if '"race_random_program_array": [{' not in line and not (
                    '"race_condition_array": [{' in line and re.search(r'"turn": (45|69)\b', line)):
                continue
            try:
                d = json.loads(line)["data"].get("data") or {}
            except (ValueError, AttributeError, KeyError):
                continue
            c = d.get("single_mode_start_common") or d
            ci = c.get("chara_info")
            if not ci:
                continue
            if c.get("race_random_program_array"):
                drawn[ci["start_time"]] = [{k: r[k] for k in ("program_id", "turn")} for r in c["race_random_program_array"]]
            if c.get("race_condition_array") and ci["turn"] in (45, 69):
                lists.append((ci, c["race_condition_array"]))
    pairs = {json.dumps(v) for v in drawn.values()}
    keep = s._random_races
    s._debut_retry_active = lambda *a: False      # the replies do not carry the race history
    mine = {json.dumps(keep({"scenario_id": 1, "start_time": str(i)})) for i in range(500)}
    check("random races: every real draw is one we make", len(pairs & mine), len(pairs | mine))
    ok = n = 0
    for ci, real in lists:
        if ci["start_time"] in drawn and len(real) > 1:
            s._random_races = lambda c: drawn[c["start_time"]]
            n += 1
            ok += [r["program_id"] for r in s._build_race_condition_array(ci, ci["turn"])] == [r["program_id"] for r in real]
    check("random races: the race list of turns 45 and 69", ok, n)
    ok = n = 0
    for family in FAMILIES:
        ci = None
        for ep, request, d in flow(family, "check_event", "exec_command", "race_entry"):
            if not request:
                ci = d.get("chara_info") or ci
            elif ep == "race_entry" and ci and ci["start_time"] in drawn \
                    and d["program_id"] in {r["program_id"] for v in drawn.values() for r in v}:
                n += 1
                ok += (s._race_for_turn(ci, d["current_turn"]) or {}).get("program_id") == d["program_id"]
    s._random_races = keep
    check("random races: the goal race of turn 69", ok, n)


def branches():
    """The goal list of turn 1, the story played after a goal race, and the stories where the server picks the goal."""
    from app import career_branches, event_engine
    ok = n = 0
    seen = {}
    for _ts, d in replies(f"../{LIB.name}*/single_mode*/start*.jsonl"):
        ci = (d.get("single_mode_start_common") or d).get("chara_info")
        if ci and ci.get("route_race_id_array"):
            seen[ci["start_time"]] = ci
    for ci in seen.values():
        n += 1
        # the route is picked before the parents' sparks: 100402 in Trackblazer (older recordings) is
        # long C on her card and B or A once inherited, and real keeps her on the middle route
        card = s._card_rarity_row(ci["card_id"], ci["rarity"])
        own = {**ci, **{k: card[k] for k in s._APTITUDE_FIELDS if k in card}}
        ok += s._career_route(ci["scenario_id"], ci["card_id"] // 100, own)[1] == ci["route_race_id_array"]
    check("goal list of turn 1", ok, n)

    ok = n = secret_ok = secret_n = drawn_ok = drawn_n = 0
    for family in FAMILIES:
        if family == "single_mode_free":        # no goal races of the trainee's own there
            continue
        careers = {}
        now = None
        for ep, request, d in flow(family, "start", "load", "race_entry", "race_end", "race_out", "check_event", "exec_command"):
            if request:
                if ep == "race_entry" and now:
                    now["race"] = d
                continue
            d = d.get("single_mode_start_common") or d.get("single_mode_load_common") or d
            ci = d.get("chara_info")
            if ci:
                now = careers.setdefault(ci["start_time"], {"history": [], "played": [], "race": None, "rank": None})
            if not now:
                continue
            if ep == "race_end" and now["race"]:
                now["rank"] = (d.get("race_reward_info") or {}).get("result_rank")
                if now["rank"]:
                    now["history"].append({"program_id": now["race"]["program_id"], "turn": now["race"]["current_turn"],
                                           "result_rank": now["rank"]})
            events = d.get("unchecked_event_array") or []
            first = s._reference_story_id(events[0]["story_id"]) if events and 501000000 <= events[0]["story_id"] < 502000000 else 0
            if ep == "race_out" and ci and now["rank"] and now["race"] and 303 <= first % 1000 <= 399:
                pid, rank, turn = now["race"]["program_id"], now["rank"], now["race"]["current_turn"]
                career = {"chara_info": ci, "race_history": now["history"], s.PLAYED_STORIES_KEY: list(now["played"])}
                name, state = (s._race_info_for_program(pid) or {}).get("story_name"), {}
                mine = s._post_race_event_entry(ci, name, won=rank == 1, choices=1, rank=rank, turn=turn, career_data=career)
                base = s._goal_race_reward(ci, pid, None, rank)
                ev = s._take_race_secret(state, career, name, mine, base) if mine else base
                hit = bool(mine) and s._reference_story_id(mine["story_id"]) == first
                n += 1
                ok += hit
                if first in s._secret_story_ids(ci["card_id"]) or state:
                    secret_n += 1
                    secret_ok += hit
                if hit and first in career_branches.DRAWN_ROOTS:
                    want = events[0]["event_contents_info"]["choice_array"]
                    got = []
                    for _ in range(40):
                        trial = json.loads(json.dumps(mine))
                        s._branch_post_race({}, ci, trial, ev)
                        got.append(trial["event_contents_info"]["choice_array"])
                    drawn_n += 1
                    drawn_ok += want in got
                now["rank"] = None
            for e in events:
                if 501000000 <= e["story_id"] < 502000000:
                    now["played"].append(s._reference_story_id(e["story_id"]))
    check("story played after a goal race", ok, n, 97.5)
    check("... the secret ones, served once as the race's own story", secret_ok, secret_n, 95)
    check("... with the goal the server picked, as we serve it", drawn_ok, drawn_n)


def race_ends():
    """chara_info.state on the result screen: a lost finals round completes the career, a missed goal fails it."""
    ok = n = lost_ok = lost_n = 0
    for family in FAMILIES:
        ci = race = None
        for ep, request, d in flow(family, "race_entry", "race_end"):
            if request:
                race = d if ep == "race_entry" else race
                continue
            ci = d.get("chara_info")
            rank = (d.get("race_reward_info") or {}).get("result_rank")
            if ep != "race_end" or not (ci and rank and race) or race["current_turn"] != ci["turn"]:
                continue
            pid, history = race["program_id"], d.get("race_history") or []
            race = None
            if venus.M.is_special_program(pid):     # the Grand Masters final: the scenario's own ending
                continue
            fr = s._finals_round_for_program(pid)
            ctx = {"finals_round": fr, "turn": ci["turn"], "program_id": pid,
                   "is_goal": s._is_goal_race(ci, pid, ci["turn"], history)}
            hit = s._race_end_state({**ci, "state": 0}, ctx, rank, history) == ci["state"]
            n += 1
            ok += hit
            if fr and rank != 1:
                lost_n += 1
                lost_ok += hit
    check("result screen: career goes on / failed / completed", ok, n, 99.9)
    check("... after a lost finals round", lost_ok, lost_n)


def evolutions():
    """skill_upgrade_info_array: which evolution conditions a career lists, and how far each one is."""
    from app import skill_evolution as evo
    rows_ok = rows_n = ok = n = 0
    for ts, d in replies("single_mode*/*.jsonl", '"race_history"', '"skill_upgrade_info_array": [{'):
        d = d.get("single_mode_start_common") or d.get("single_mode_load_common") or d
        ci = d.get("chara_info") or {}
        real = ci.get("skill_upgrade_info_array")
        if real is None:
            continue
        mine = evo.progress(ci, d.get("race_history"), now=ts) if ci.get("card_id") else []
        rows_n += 1
        rows_ok += [r["condition_id"] for r in mine] == [r["condition_id"] for r in real]
        if not isinstance(d.get("race_history"), list):
            continue
        for a, b in zip(real, mine):
            if not re.search("Career event|in Career|recreation|Recreation|^Rest", evo._text(290, a["condition_id"])):
                n += 1
                ok += a == b
    check("skill evolution: the conditions listed", rows_ok, rows_n)
    check("skill evolution: progress (stats, skills, fans, races)", ok, n)
    listed = picks = 0
    for family in FAMILIES:
        ci = {}
        for ep, request, d in flow(family, "check_event", "gain_skills", "race_out", "factor_select"):
            if not request:
                ci = d.get("chara_info") or ci
            elif ep == "factor_select" and ci and d.get("skill_id_array"):   # 29 more came before any recorded career
                base = {e["skill_id"]: e["base_skill_id"] for e in evo._evolutions(ci)}
                owned = {x["skill_id"] for x in ci.get("skill_array") or ()}
                picks, listed = picks + 1, listed + all(base.get(i) in owned for i in d["skill_id_array"])
    check("skill evolution: every pick is one we offer, its base skill learned", listed, picks)


def trainee_events():
    """The trainee's own stories that open a turn: which ones may, and how often. Read off the
    exec_command replies that already stand on the next turn (they show its first event)."""
    import random
    real, mine, served, bad, turns = {}, {}, {}, [], 0
    random.seed(1)
    ROLLS = 20
    for family in FAMILIES:
        asked = None
        for ep, request, d in flow(family, "exec_command", "check_event"):
            if request:
                asked = d.get("current_turn") if ep == "exec_command" else None
                continue
            ci = d.get("chara_info") or {}
            turn, events = ci.get("turn") or 0, d.get("unchecked_event_array") or []
            card = ci.get("card_id") or 0
            head = events[0] if events else {}
            suffix = head.get("story_id", 0) % 1000
            own = bool(head.get("chara_id")) and suffix >= 500 and suffix // 100 in (5, 8) \
                and suffix not in (508, 509, 521, 522)
            key = (ci.get("card_id"), ci.get("start_time"))
            fired = served.setdefault(key, set())
            if asked and turn == asked + 1 and (not events or own or head["event_id"] in (10002, 20000)):
                fixed = s._FIXED_UNSCHEDULED_STORIES.get(head.get("story_id")) == turn
                calendar = fixed or turn in s._CALENDAR_TURNS.get(ci["scenario_id"], ())
                turns += 1
                group = lambda sid: "outfit" if sid in s._outfit_stories(card // 100) else \
                    s._SHARED_BEAT_EVENT_IDS.get(sid % 1000, 10000)
                if own and not fixed:
                    g = group(head["story_id"])
                    real[g] = real.get(g, 0) + 1
                    random_ok = not s._is_camp_turn(turn) and (not calendar or g == 7000) and (
                        head["story_id"] not in fired or suffix in s._CHARA_RANDOM_REPEATS)
                    if not random_ok:
                        bad.append((turn, suffix))
                for _ in range(ROLLS):
                    for hit in s._roll_chara_random(ci, fired, calendar):
                        if hit:
                            g = group(hit[0][0])
                            mine[g] = mine.get(g, 0) + 1 / ROLLS
            if own:
                fired.add(head["story_id"])
            asked = None
    print("     turns", turns, {g: (n, round(mine.get(g, 0), 1)) for g, n in sorted(real.items(), key=str)}, bad)
    total = sum(real.values())
    check("trainee stories: on a turn and in a state that allows them", total - len(bad), total, 98)
    fits = [abs(n - mine.get(g, 0)) <= 3 * max(n, 1) ** 0.5 for g, n in real.items()]
    check("trainee stories: each group as often as real (3 sigma)", sum(fits), len(fits))


def coincidences():
    """Which turns a coincidence (the trainee's random story, a support card's 10002 / 20000) may open, per career, and
    which stories the trainee has for it (both libraries): every outfit has the shared ones, Trackblazer no 524-526."""
    import random
    random.seed(1)
    opened, played = set(), set()
    ids = {10000, 10001, 10012, 7019, 7000, 10002, 20000}
    for ep in ("check_event", "exec_command", "race_out"):
        for _ts, d in replies(f"../{LIB.name}*/single_mode*/{ep}*.jsonl", '"unchecked_event_array": [{'):
            ci = d.get("chara_info") or {}
            for e in d.get("unchecked_event_array") or ():
                if e["event_id"] not in ids or e["play_timing"] != 1 or not ci.get("card_id"):
                    continue
                if e["event_id"] != 7000:       # 523 plays on a closed turn too
                    opened.add((ci["scenario_id"], ci["turn"]))
                if e["chara_id"] == ci["card_id"] // 100:
                    played.add((ci["card_id"], ci["scenario_id"], e["story_id"]))
    turns = [(c, t) for c in range(1, 6) for t in range(2, 72) if not s._is_camp_turn(t)]
    check("coincidences: the turns they open, per career",
          sum((t not in s._CALENDAR_TURNS.get(c, ())) == ((c, t) in opened) for c, t in turns), len(turns), 98)
    pool = {(card, c): {x[0] for _ in range(2000) for hit in s._roll_chara_random(
        {"card_id": card, "scenario_id": c, "turn": 20}, ()) for x in hit} for card, c in {x[:2] for x in played}}
    check("coincidences: every trainee story real plays is in our pool", sum(x[2] in pool[x[:2]] for x in played), len(played))
    shared = [{sid % 1000 for sid in sids if sid % 1000 < 800 and sid % 1000 not in (513, 514, 515)} for sids in (
        {x[2] for x in played if x[1] == 4}, set().union(*(v for k, v in pool.items() if k[1] == 4)))]
    check("coincidences: Trackblazer's shared trainee stories", len(shared[0] & shared[1]), len(shared[0] | shared[1]))
    told = lambda card, sid: s._serve_chara_random({}, {"card_id": card, "scenario_id": 1, "turn": 20}, {"data": {}},
                                                   [(sid, s.event_engine.event_title(sid))])
    alike = [told(r["id"], sid) == told(r["id"] // 100 * 100 + 1, sid)
             for r in master_data.query("SELECT id FROM card_data WHERE id<200000 AND id%100>1")
             for sid in (500000000 + r["id"] // 100 * 1000 + x for x in (500, 510, 511, 516, 517, 518, 520, 523))]
    check("coincidences: the shared stories have event data for every outfit", sum(alike), len(alike))


def outings():
    """A plain recreation plays the trainee's outing (6000) or the claw machine (6002), except on
    the turns that end with the career's own story."""
    ok = n = 0
    drawn, prayed, prayers = {}, 0, 0
    for family in FAMILIES:
        turn, seen, vital = None, set(), None
        for ep, request, d in flow(family, "exec_command", "check_event"):
            if request and ep == "exec_command":
                plain = d.get("command_type") == 3 and d.get("command_group_id") == 301
                turn, seen = d.get("current_turn") if plain and not s._is_camp_turn(d.get("current_turn")) else None, set()
            ci = d.get("chara_info")
            if request or not turn or not ci:
                vital = ci["vital"] if ci else vital
                continue
            events = d.get("unchecked_event_array") or []
            result = d.get("command_result") or {}
            if ep == "exec_command" and result.get("command_id") in (301, 302, 303):
                if vital is not None and ci["vital"] < ci["max_vital"]:
                    drawn.setdefault((result["command_id"], result["sub_id"]), []).append(ci["vital"] - vital)
                if result["command_id"] == 303:
                    prayers += 1
                    prayed += any(e["event_id"] == 7012 for e in events) == s.conditions.any_negative(ci)
            seen |= {e["event_id"] for e in events}
            if events and events[0]["play_timing"] == 6 and not seen & {6000, 6002}:
                continue        # another event of the outing comes first
            mine = [s._maybe_fire_outing_event({}, {"data": {"chara_info": dict(ci)}}, {"data": {}}, turn)
                    for _ in range(5)]
            n += 1
            ok += mine == [bool(seen & {6000, 6002})] * 5
            turn = None
    check("recreation: a story follows, or not, as real", ok, n, 97)
    check("recreation: a shrine visit with a bad condition starts with the prayer", prayed, prayers)
    usual = {k: max(set(v), key=v.count) for k, v in drawn.items()}
    for _ in range(300):
        ci = {"vital": 10, "max_vital": 100, "motivation": 3, "scenario_id": 1}
        place, _capped, draw = s._apply_recreation(ci, 10)
        usual[(place, draw)] = usual.get((place, draw)) == ci["vital"] - 10 and ci["vital"] - 10
    check("recreation: outing, paper drawn and energy belong together", sum(v is not False for v in usual.values()), 5)


def event_ids():
    """Every trainee story goes out under the event_id the real server gives it (both recording libraries)."""
    wire = {}
    for r in master_data.query("SELECT story_id a, short_story_id b FROM single_mode_story_data "
                               "WHERE story_id BETWEEN 501000000 AND 501999999 ORDER BY id DESC"):
        wire[r["a"]] = wire[r["b"] or r["a"]] = r["a"]
    seen, wrong = set(), {}
    for _, d in replies(f"../{LIB.name}*/single_mode*/*.jsonl", '"unchecked_event_array": [{'):
        d = d.get("single_mode_start_common") or d.get("single_mode_load_common") or d
        for e in d.get("unchecked_event_array") or ():
            story, turn = wire.get(e["story_id"]), (d.get("chara_info") or {}).get("turn") or 0
            # 713 follows the failed training's own rule (failures); 508 is 7003 or 7051, open
            if not story or story % 1000 in (713, 508) or story % 1000 >= 900:      # 9xx: a career's own
                continue
            seen.add((story, e["event_id"]))
            mine = s._global_event_id(story)
            if story % 1000 in s._SHARED_BEAT_EVENT_IDS_YEAR3:
                mine = s._shared_beat_event_id(story % 1000, turn)
            if mine != e["event_id"]:
                wrong[story, e["event_id"]] = mine
    print("     wrong:", dict(list(wrong.items())[:8]))
    check("trainee stories: the real event_id", len(seen) - len(wrong), len(seen))


def friend_ids():
    """A friend or group card's story goes out under the event_id and at the timing the real server gives it."""
    from app.handlers import pal_cards
    cards = {}
    for r in master_data.query("SELECT id FROM support_card_data WHERE support_card_type IN (2, 3)"):
        cards.setdefault(pal_cards.story_base(r["id"]), []).append(r["id"])
    ok = n = 0
    wrong = {}
    for _, d in replies("single_mode*/*.jsonl", '"unchecked_event_array": [{'):
        deck = {c["support_card_id"] for c in (d.get("chara_info") or {}).get("support_card_array") or ()}
        for e in d.get("unchecked_event_array") or ():
            sid = e["story_id"] or 0
            card = next((c for c in cards.get(sid // 1000 * 1000, ()) if c in deck), None)
            # 20000: the random event every card has; the goddess card's repeat and ending are Grand Masters' own (venus.py)
            if not card or e["event_id"] == 20000 or sid in (830137003, 830137030):
                continue
            got, mine = (e["event_id"], e["play_timing"]), (s._FRIEND_ENDING[sid][0], 3) if sid in s._FRIEND_ENDING else pal_cards.wire_ids(card, sid) or (10002, 1)
            n += 1
            ok += got == mine
            if got != mine:
                wrong[sid, got] = wrong.get((sid, got), 0) + 1
    print("     other id or timing:", wrong)
    check("friend card stories: the real event_id and timing", ok, n, 97)      # two unlock stories go out under either of two ids


def tp_cost():
    """What a career start costs: the real balance before and after, against the server's own price at that moment."""
    from app.handlers import stamina
    ok = n = half = 0
    for family in FAMILIES:
        for path in LIB.glob(f"{family}/start*.jsonl"):
            asked = {}
            for line in open(path, encoding="utf-8", errors="ignore"):
                o = json.loads(line)
                if o["direction"] == "REQ":
                    asked[o["req_id"]] = o["ts"], (o["data"].get("payload") or {})
                    continue
                ts, ask = asked.pop(o["req_id"], (0, {}))
                after = re.search(r'"tp_info": (\{[^{}]*\})', json.dumps(o["data"]))
                before = re.search(r'"tp_info": (\{[^{}]*\})', json.dumps(ask))
                if not (after and before):
                    continue
                was = max(json.loads(before[1])["max_recovery_time"], ts)
                paid = round((json.loads(after[1])["max_recovery_time"] - was) / 600)
                n += 1
                ok += paid == stamina.career_tp_cost(ask.get("start_chara") or {}, ts)
                half += paid == 15
    print(f"     {half} of {n} real starts cost 15 TP, the half-TP campaigns of the game data")
    check("career start: the TP it costs", ok, n)


def npc_bonds():
    """Training beside an NPC: her bond +2 (teammates and Happy Meek: nothing), as the server's own training pays it."""
    was = s._roll_training_failure, s._refresh_command_info
    s._roll_training_failure, s._refresh_command_info = lambda *a, **k: (False, 0), lambda *a, **k: None
    ok = n = 0
    for family in FAMILIES:
        board, ask = None, {}
        for ep, request, d in flow(family, "exec_command", "check_event"):
            if request:
                ask = d if ep == "exec_command" else {}
                continue
            ci = d.get("chara_info")
            if not ci:
                continue
            if board and ask.get("command_type") == 1 and board["chara_info"]["turn"] == ask["current_turn"] \
                    and (d.get("command_result") or {}).get("result_state") != 1:
                others = [p for p in s._partners_in_command({"data": board}, ask["command_id"]) if p > 6]
                if others:
                    mine = s._simulate_exec_command({"data": board}, ask, full_state={})["data"]["chara_info"]
                    a, b = ({e["target_id"]: e["evaluation"] for e in c["evaluation_info_array"]} for c in (mine, ci))
                    n += len(others)
                    ok += sum(a.get(p) == b.get(p) for p in others)
            if d.get("home_info"):
                board = {"chara_info": ci, "home_info": d["home_info"]}
    s._roll_training_failure, s._refresh_command_info = was
    check("bond of the NPCs and teammates in a trained facility", ok, n, 99)


def finals():
    """The course of a finals round: any of the trainee's ground and distance, not the last round's again."""
    seen, ok, n, repeats, mine_repeats = set(), 0, 0, 0, 0
    for family in ("single_mode", "single_mode_free"):
        for ep, request, d in flow(family, "race_end"):
            history = d.get("race_history") or []
            now = history[-1] if history else {}
            ci = d.get("chara_info") or {}
            turn = now.get("turn") or 0
            if request or turn not in (74, 76, 78) or (ci["start_time"], turn) in seen:
                continue
            seen.add((ci["start_time"], turn))
            group = master_data.query_one("SELECT race_group_id g FROM single_mode_race_group WHERE race_program_id=?",
                                          (now["program_id"],))
            if not group:
                continue
            before = history[:-1]
            picks = [s._group_race_for_turn(ci | {"start_time": f"try {i}"}, group["g"], turn, before)["program_id"]
                     for i in range(60)]
            n += 1
            ok += now["program_id"] in picks
            last = {s._program_course_set(h["program_id"]) for h in before if h["turn"] == turn - 2}
            repeats += s._program_course_set(now["program_id"]) in last
            mine_repeats += any(s._program_course_set(p) in last for p in picks)
    print(f"     same course twice in a row: real {repeats}, here {mine_repeats} of {n}")
    check("finals: the real course is one this career could draw", ok, n, 95)


CHECKS = "goal_pay shortening starts failures random_races branches race_ends evolutions trainee_events coincidences event_ids friend_ids tp_cost npc_bonds finals outings loads secrets hints"
if len(sys.argv) > 1:
    for name in sys.argv[1:]:
        globals()[name]()
    done()
# each check reads the recordings again: four minutes in a row, about one with four side by side
with ThreadPoolExecutor(4) as pool:
    runs = pool.map(lambda name: subprocess.run([sys.executable, "-X", "utf8", __file__, name], capture_output=True,
                                                text=True, encoding="utf-8"), CHECKS.split())
    for name, run in zip(CHECKS.split(), runs):
        print(run.stdout + (run.stderr[-600:] if run.returncode else ""), end="", flush=True)
        bad += [name] if run.returncode else []
done()
