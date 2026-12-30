"""Career 1 (URA) and the race fields all careers share, against the real recordings."""
import collections as C
import copy
import subprocess
from functools import cache
from concurrent.futures import ThreadPoolExecutor
from common import *
from app.handlers import single_mode_events as events
sys.path.insert(0, str(ROOT / "tools"))
import gen_career_field_rules as fields


class _Edge:
    """The lowest (0) or highest (-1) roll of everything _apply_field_rules draws."""
    def __init__(self, at): self.at = at
    def randint(self, a, b): return (a, b)[self.at]
    def choice(self, seq): return seq[self.at]
    def sample(self, seq, n): return list(seq)[:n]


def race_fields():
    """Every recorded opponent's five stats, skill count and mood are ones the server can roll for that race."""
    stats = skills = mood = n = 0
    for p, turn, row, h in fields.runners():
        rules = s._field_rules(p["id"], turn)
        lo, hi = (s._apply_field_rules({"skill_array": s._npc_skills(row)}, row, rules, _Edge(at), trim_skills=True)
                  for at in (0, -1))
        n += 1
        stats += all(lo[k] <= h[w] <= hi[k] for k, w in zip(("speed", "stamina", "power", "guts", "wiz"), fields.COLS))
        mood += (row["motivation_min"] or 1) <= h["motivation"] <= (row["motivation_max"] or 1)
        skills += len(hi["skill_array"]) <= len(h["skill_array"]) <= len(lo["skill_array"])
    check("race fields: five stats of every opponent, all careers", stats, n)
    check("race fields: skills left to every opponent", skills, n)
    check("race fields: mood of every opponent", mood, n)


def happy_meek():
    """Every recorded final of careers 1 and 3 has her, on a stat line this server can roll; 7 named runners in all."""
    npc = {r["id"]: r for r in master_data.query("SELECT * FROM single_mode_npc")}
    seen, there, stats, named = set(), 0, 0, 0
    for family in ("single_mode", "single_mode_live"):
        for _ts, d in replies(f"{family}/race_entry*.jsonl", '"turn": 78', '"turn":78'):
            ci, info = d.get("chara_info") or {}, d.get("race_start_info") or {}
            if ci.get("turn") != 78 or not info.get("race_horse_data") or ci["start_time"] in seen:
                continue
            seen.add(ci["start_time"])
            field = [h for h in info["race_horse_data"] if not h["viewer_id"]]
            meek = [h for h in field if h["trained_chara_id"] == 2001900]
            there += len(meek) == 1 and s._meek_in_finals({}, ci, 3)
            rolls = [s._happy_meek_opponent({**ci, "start_time": str(i)}, info["program_id"]) for i in range(300)]
            stats += bool(meek) and all(
                min(r[k] for r in rolls) - 1 <= meek[0][w] <= max(r[k] for r in rolls) + 1
                for k, w in zip(("speed", "stamina", "power", "guts", "wiz", "motivation", "running_style"),
                                fields.COLS + ("motivation", "running_style")))
            ours = s._mob_opponents(ci, len(field) - 1, program_id=info["program_id"], named_taken=1)
            named += (sorted(npc[h["trained_chara_id"]]["mob_id"] == 0 for h in field)
                      == sorted([True] + [not o["mob_id"] for o in ours]))
    check("the final: Happy Meek runs in it", there, len(seen))
    check("the final: her stats, mood and style can be rolled here", stats, len(seen))
    check("the final: as many named runners as real", named, len(seen))


KEEP = ("chara_info", "unchecked_event_array", "select_index", "ura_data_set", "command_result", "choice_reward_array", "home_info")


@cache
def log(family):
    """[(ts, endpoint, payload or None, reply data or None)] of the recorded career screens, in order."""
    out = []
    for name in ("check_event", "exec_command", "race_entry", "race_out", "get_choice_reward"):
        for path in glob.glob(str(LIB / family / f"{name}*.jsonl")):
            for line in open(path, encoding="utf-8", errors="ignore"):
                try:
                    o = json.loads(line)
                    d = o.get("data") or {}
                except (ValueError, AttributeError):
                    continue
                req = o.get("direction") == "REQ"
                body = d.get("payload") if req else d.get("data")
                if isinstance(body, dict):
                    if not req:   # the race replays alone would fill the memory
                        body = {k: v for k, v in body.items() if k in KEEP}
                    out.append((float(o["ts"]), name, body if req else None, None if req else body))
    return sorted(out, key=lambda r: r[0])


@cache
def resolved(family):
    """[(event entry, choice_number, reply data before, reply data after)] of every recorded event commit."""
    out, last, sent = [], None, None
    for _ts, name, req, d in log(family):
        if req:
            sent = req if name == "check_event" else None
        elif d.get("chara_info"):
            if sent and last and last["chara_info"]["start_time"] == d["chara_info"]["start_time"] and name == "check_event":
                e = next((e for e in last.get("unchecked_event_array") or () if e["event_id"] == sent.get("event_id")), None)
                if e:
                    out.append((e, sent.get("choice_number"), last, d))
            last, sent = {**d, "after": name}, None
    return out


def choices(e):
    return e["event_contents_info"]["choice_array"]


STATS = ("speed", "stamina", "power", "guts", "wiz")
FACILITY = {101: "speed", 105: "stamina", 102: "power", 103: "guts", 106: "wiz"}


def duels():
    """Happy Meek's duel: what is offered, its odds icons, the reward preview and what a result pays."""
    seen, layout, icons, n_icons, cmd = set(), 0, 0, 0, None
    previews = shown = 0
    asked = None
    for _ts, name, req, d in log("single_mode"):
        if req:
            cmd = req.get("command_id") if name == "exec_command" else cmd
            asked = req.get("event_id") if name == "get_choice_reward" else None
            continue
        if name == "get_choice_reward" and asked == events.DUEL_EVENT_ID:
            real = d["choice_reward_array"]
            arms = {r["select_index"]: sum(x["select_index"] == r["select_index"] for x in real) for r in real}
            win = next(g["effect_value_1"] for g in real[0]["gain_param_array"] if g["effect_value_0"] not in (11, 51, 52, 53, 54, 55))
            level = {10: 1, 12: 2, 15: 3, 18: 4, 20: 5}[win]
            shown += 1
            previews += events.duel_preview({"versus_level": level, "options": list(arms.items())}) == real   # one arm: icon 1
        ci = d.get("chara_info")
        for e in (d.get("unchecked_event_array") or ()) if ci else ():
            if e["event_id"] != events.DUEL_EVENT_ID or (ci["start_time"], ci["turn"]) in seen:
                continue
            seen.add((ci["start_time"], ci["turn"]))
            ids = [c["gain_select_id_index"] for c in choices(e)]
            level = d["ura_data_set"]["versus_level"]
            layout += any(events.duel_options(FACILITY[cmd]) == ids for _ in range(2000))
            n_icons += 3
            icons += sum(c["select_icon"] == events.duel_icon(ci, c["gain_select_id_index"], level) for c in choices(e))
    check("duel: the three choices can be offered for that facility", layout, len(seen))
    check("duel: odds icon of every choice", icons, n_icons)
    check("duel: reward preview, wins and losses at levels 1-5", previews, shown)
    ok = n = 0
    for e, pick, before, after in resolved("single_mode"):
        if e["event_id"] == events.DUEL_EVENT_ID:
            ci, real = copy.deepcopy(before["chara_info"]), after["chara_info"]
            level, won = before["ura_data_set"]["versus_level"], after["select_index"] == 1
            events.random.seed(5)
            events.resolve_duel(ci, pick, level, won)
            keys = ("skill_point", "max_vital") + STATS + tuple("max_" + k for k in STATS)
            tips = lambda c: sorted((t["group_id"], t["rarity"], t["level"]) for t in c["skill_tips_array"])
            got, want = [ci[k] for k in keys], [real[k] for k in keys]
            n += 1
            ok += ((sum(got) if pick == 6 else got) == (sum(want) if pick == 6 else want) and tips(ci) == tips(real)
                   and after["ura_data_set"]["versus_level"] == level + won)
    check("duel: what the picked choice paid, and her level", ok, n)


def finals():
    """The three finals rounds: goal number of a won round, and every event of the endings after a lost and a won last race."""
    seen, sort, n = set(), 0, 0
    for family in ("single_mode", "single_mode_team", "single_mode_live", "single_mode_free"):
        for _ts, name, req, d in log(family):
            ci = (d or {}).get("chara_info") or {}
            for e in d.get("unchecked_event_array") or () if ci.get("turn") in (74, 76, 78) else ():
                if not e["event_contents_info"]["show_clear"] or (ci["start_time"], e["event_id"]) in seen:
                    continue
                seen.add((ci["start_time"], e["event_id"]))
                ours = s._finals_event_entry((ci["turn"] - 72) // 2, "post", ci)
                n += 1
                sort += (ours["event_id"], ours["event_contents_info"]["show_clear"], ours["event_contents_info"]["show_clear_sort_id"]) == (
                    e["event_id"], e["event_contents_info"]["show_clear"], e["event_contents_info"]["show_clear_sort_id"])
    check("finals: event and goal number of a won round, careers 1-4", sort, n)

    issue, issues, pay, pays, runs = 0, 0, 0, 0, {}
    for family in ("single_mode", "single_mode_team", "single_mode_live"):
        for e, _pick, before, after in resolved(family):
            a, b = before["chara_info"], after["chara_info"]
            if a["turn"] < 74:
                continue
            got = [b[k] - a[k] for k in STATS] + [b["skill_point"] - a["skill_point"]]
            if e["event_id"] in (2, 10):
                ours = s._reporter_issue_entry(a)
                st, sp = s.reporter_issue_pay(a)
                issues += 1
                issue += (ours["event_id"], choices(ours)) == (e["event_id"], choices(e)) and max(got[:5]) == st and got[5] == sp
            if family == "single_mode" and e["event_id"] in (2, 3, 4, 5, 6, 10):
                runs.setdefault(a["start_time"], (a, []))[1].append(((e["event_id"], str(choices(e))), got))
    check("endings: the Reporter's issue, id, story arm and pay", issue, issues)
    same = 0
    for ci, real in runs.values():
        lost = any(ev[0] == 5 for ev, _ in real)
        want = []
        for seed in range(200):   # the Director's three stats are drawn: some seed draws the real ones
            want = _ending(ci, lost, seed)
            if want == real:
                break
        same += want == real
    check("endings: whole chain and what each event pays, lost and won", same, len(runs))


FAMILIES = ("single_mode", "single_mode_team", "single_mode_live", "single_mode_free", "single_mode_venus")
# Goal stories that always teach one skill of their own: event, skill group.
TAUGHT = {(event, skill // 10) for event, skill in s._GOAL_LESSONS.items()}


def race_results():
    """After a race: how often it gives a hint and for what, the Reporter's coverage, and the result previews."""
    from app import event_engine, negative_race_skills
    n, hit, known, lost, lost_hit, covered, cov_n = C.Counter(), C.Counter(), 0, 0, 0, 0, 0
    taught = n_taught = 0
    for family in FAMILIES:
        races = {}
        for _ts, d in replies(f"{family}/race_entry*.jsonl"):
            info = d.get("race_start_info") or {}
            if d.get("chara_info") and info.get("race_horse_data"):
                races[d["chara_info"]["start_time"], d["chara_info"]["turn"]] = {
                    "program_id": info["program_id"], **{k: info[k] for k in ("season", "weather", "ground_condition")},
                    "race_horse_data": sorted(({k: h[k] for k in ("viewer_id", "running_style", "popularity", "frame_order")}
                                               for h in info["race_horse_data"]), key=lambda h: not h["viewer_id"])}
        for e, pick, before, after in resolved(family):
            a, b, eid = before["chara_info"], after["chara_info"], e["event_id"]
            info = races.get((a["start_time"], a["turn"]))
            goal = e["story_id"] >= 500000000 and 11000 < eid < 20000
            won = goal or eid in (7005, 1011, 11003, 11004, 11005, 101002, 101004, 101006)
            if before["after"] != "race_out" or not info or not (won or eid in (7006, 7007, 1012)):
                continue
            state = {s.RACE_CTX_KEY: {"program_id": info["program_id"], "race_start_info": info}}
            had = {(t["group_id"], t["rarity"]): t["level"] for t in a["skill_tips_array"]}
            new = [t["group_id"] for t in b["skill_tips_array"] if t["level"] > had.get((t["group_id"], t["rarity"]), 0)]
            if eid in (1011, 1012):
                story, ev = s._etsuko_coverage(a, info["program_id"], 1 if won else 9, state)
                arms = event_engine._choice_effect_groups(ev["choices"][max(1, pick) - 1])
                want = {x["type"]: int(x["value"]) for x in arms[after["select_index"] - 1 if len(arms) > 1 else 0]
                        if x["type"] in ("fans", "energy", "mood")}
                cov_n += 1
                covered += (eid == s._ETSUKO_EVENT_IDS[won] and story == e["story_id"]
                            and b["fans"] - a["fans"] == want.get("fans", 0)
                            and b["motivation"] == min(5, max(1, a["motivation"] + want.get("mood", 0)))
                            and b["vital"] == max(0, a["vital"] + want["energy"]))
            if not won:
                lost, lost_hit = lost + 1, lost_hit + bool(new)
                continue
            kind = "goal" if goal else {7005: "voluntary", 1011: "Reporter"}.get(eid, "finals")
            n[kind] += 1
            if eid in s._GOAL_LESSONS:
                n_taught += 1
                taught += any((eid, group) in TAUGHT for group in new)
            for group in new:
                if (eid, group) not in TAUGHT:
                    hit[kind] += 1
                    known += group in {i // 10 for i in negative_race_skills.hint_pool({}, info["program_id"], state)}
    print("     hints per won race:", ", ".join(f"{k} {hit[k]}/{n[k]}" for k in n))
    p = s._RACE_HINT_CHANCE
    check("race result: a goal that teaches a skill of its own does so", taught, n_taught, 95)
    check("race result: a won race's hint is one its conditions call for", known, sum(hit.values()))
    check("race result: hint rate within 2 standard errors, per kind of race",
          sum(abs(hit[k] - p * n[k]) <= 2 * (p * (1 - p) * n[k]) ** 0.5 for k in n), len(n))
    check("race result: no hint after a solid showing or a defeat", lost - lost_hit, lost, 99)
    check("race result: the Reporter's ids, energy, mood and fans", covered, cov_n, 98)
    ok = n = 0
    asked, ci = None, None
    for _ts, name, req, d in log("single_mode"):
        if req:
            asked = req.get("event_id") if name == "get_choice_reward" else None
        elif d.get("chara_info"):
            ci = d["chara_info"]
        elif asked in (7005, 7006, 7007, 1012) and ci:
            ev = (s._etsuko_coverage(ci, 104, 9)[1] if asked == 1012
                  else s._post_race_choices(ci, 104, {7005: 1, 7006: 3, 7007: 9}[asked]))
            rows = lambda arr: sorted((r["select_index"], sorted(tuple(g.values()) for g in r["gain_param_array"])) for r in arr)
            n += 1
            ok += rows(event_engine.choice_reward_array(ev, ci)) == rows(d["choice_reward_array"])
    check("race result: the reward preview of every result event", ok, n, 97)


CAMP = {37, 38, 39, 40, 61, 62, 63, 64}


@cache
def turns(family):
    """Every turn all of whose replies are kept: what was done, the turn it led to, the deck, the events in
    order. (Each endpoint's log keeps a fixed size, so the check_event one reaches back least: counting
    events per exec_command over the whole library finds far too few.)"""
    ends = ("check_event", "exec_command", "race_entry", "race_out")
    rows = [r for r in log(family) if r[1] in ends]
    start = max(min(r[0] for r in rows if r[1] == e) for e in ends)
    out = []
    for ts, name, req, d in rows:
        if ts < start:
            continue
        if req:
            if name == "race_entry" or req.get("command_type") is not None and name == "exec_command":
                out.append({"did": "race" if name == "race_entry" else {1: "train", 7: "rest", 3: "outing", 8: "infirmary"}
                            .get(req["command_type"]), "events": [], "career": None})
        elif out and d.get("chara_info"):
            t, ci = out[-1], d["chara_info"]
            if t["career"] is None:
                t["career"], t["ci"] = ci["start_time"], ci
                t["deck"] = [c["support_card_id"] for c in ci["support_card_array"]]
            if t["career"] == ci["start_time"]:
                t["turn"] = ci["turn"]
                t["events"] += [e for e in d.get("unchecked_event_array") or ()
                                if all((e["event_id"], e["story_id"]) != (x["event_id"], x["story_id"]) for x in t["events"])]
    return [t for t in out if t["career"]]


def turn_stories():
    """The one story a turn can hold: how often it is the trainee's own or a support card's, from which cards."""
    import random
    from app import event_engine, state
    real, got, n, bad_turn, unknown, guests, stranger, extra = C.Counter(), C.Counter(), 0, 0, 0, 0, 0, [0, 0, 0, 0]
    ours_bad, chains, open_turns = 0, C.Counter(), C.Counter()
    random.seed(7)
    fs = {}
    state_get, s.state_store.get_state = s.state_store.get_state, lambda *_a: fs
    for family in FAMILIES:
        fired, career = [], None
        for t in turns(family):
            ci, chara = t["ci"], t["ci"]["card_id"] // 100
            pool = {x[0] for x in s._chara_random_stories(chara, ci["card_id"], False)
                    if s._outfit_stories(chara).get(x[0], ci["card_id"]) == ci["card_id"]}
            sup = [e for e in t["events"] if e["event_id"] in (10002, 20000)]
            own = [e for e in t["events"] if e["story_id"] in pool and not 7000 <= e["event_id"] <= 7010]
            bad_turn += bool(sup or own) and (t["turn"] in CAMP | s._CALENDAR_TURNS[ci["scenario_id"]] or t["turn"] > 71)
            here = {chara} | {event_engine.card_chara_id(c) for c in t["deck"]}
            for e in sup:
                card = e["event_contents_info"]["support_card_id"]
                known = [x[0] for x in sum(event_engine.support_events(card), [])]
                if card not in t["deck"]:
                    guests += 1
                    stranger += (event_engine.card_chara_id(card) not in here and (card < 20000) == (e["event_id"] == 20000)
                                 and card in s._guest_support_cards(ci, card < 20000) and e["story_id"] in known)
            if t["did"] == "train" and not any(e["event_id"] in (7014, 7015) for e in t["events"]) and t["turn"] not in CAMP:
                more = any(e["event_id"] == 7017 for e in t["events"])
                extra[more] += 1
                extra[2 + more] += bool(sup)
            if career != t["career"]:
                fired, career = [], t["career"]
            seen = {e["story_id"] for e in t["events"]}
            if 2 < t["turn"] <= 71 and t["turn"] not in CAMP:
                kinds = {"own": bool(own), "URA's": any(e["story_id"] in s._URA_STORIES for e in t["events"]), "deck chain": any(e["event_id"] == 10002 and e["event_contents_info"]["support_card_id"] in t["deck"] for e in sup),
                         "deck generic": any(e["event_id"] == 20000 and e["event_contents_info"]["support_card_id"] in t["deck"] for e in sup),
                         "guest": any(e["event_contents_info"]["support_card_id"] not in t["deck"] for e in sup)}
                n += 1
                real.update(k for k, v in kinds.items() if v)
                shut = t["turn"] in s._CALENDAR_TURNS[ci["scenario_id"]]
                if not (shut or kinds["own"] or kinds["URA's"] or any(e["story_id"] // 10**8 == 5 and e["story_id"] not in pool and s._opens_next_turn(e) for e in t["events"])):
                    left = sum(any(x[0] not in fired for x in event_engine.support_events(c)[0]) for c in t["deck"])
                    open_turns[left] += 1
                    chains[left] += kinds["deck chain"]
                # The server's own roll on the same turn, with the trainee's fixed stories of that turn queued.
                fixed = [e for e in t["events"] if e["story_id"] // 10**8 == 5 and e["story_id"] not in pool]
                for _ in range(20):
                    fs.clear()
                    fs[event_engine.FIRED_EVENTS_KEY] = list(fired)
                    r = {"data": {"unchecked_event_array": [{"event_id": 1}]}}
                    fs[s.single_mode_events.EXTRA_EVENTS_KEY] = list(fixed)
                    now = {**ci, "turn": t["turn"]}
                    s._maybe_fire_turn_story(fs, {"data": {"chara_info": now}}, r)
                    for e in fs[s.single_mode_events.EXTRA_EVENTS_KEY][len(fixed):]:
                        card = e["event_contents_info"]["support_card_id"]
                        ours_bad += shut and bool(card)
                        if not card and (e["story_id"] not in pool | set(s._URA_STORIES) or 7000 <= e["event_id"] <= 7010):
                            continue        # the acupuncturist and the good-condition story, not counted in the real ones either
                        got["URA's" if e["story_id"] in s._URA_STORIES else "own" if not card else "guest" if card not in t["deck"] else
                            "deck chain" if e["event_id"] == 10002 else "deck generic"] += 1 / 20
            fired += seen
    s.state_store.get_state = state_get
    print(f"     per turn, real / ours ({n} turns):", ", ".join(f"{k} {100 * real[k] / n:.1f} / {100 * got[k] / n:.1f}%" for k in real))
    check("turn story: none on camp turns, the career's calendar turns and after 71", 1 - bool(bad_turn), 1)
    check("  and no support event of ours on a calendar turn", 1 - bool(ours_bad), 1)
    print("     a chain goes on, by cards with a step left:", {k: f"{chains[k]} of {open_turns[k]}, here {s._global_chain_chance(k):.0%}" for k in sorted(open_turns)})
    check("turn story: a chain goes on as often as real, by cards left (3 sigma)", sum(abs(chains[k] - v * s._global_chain_chance(k)) <= 3 * (v * 0.35 * 0.65) ** 0.5
                                                                                      for k, v in open_turns.items()), len(open_turns))
    # The trainee's own come 2.7 sigma more often in these 48 careers than here: their odds are those of the
    # bot's 3,649 logged careers (start.py, trainee_events, with the same 3 sigma).
    check("turn story: each kind as often as real (3 sigma)",
          sum(abs(real[k] - got[k]) <= 3 * real[k] ** 0.5 for k in real), len(real))
    check("turn story: a card from outside the deck is one we could pick", stranger, guests, 98)
    a, b = extra[2] / extra[0], extra[3] / extra[1]
    print(f"     a support event follows {100 * b:.0f}% of {extra[1]} Extra Trainings, {100 * a:.0f}% of the other {extra[0]} trainings")


BEATS = (1001, 1013, 1014, 1015, 102005, 1016, 1017, 1018, 1019, 1020, 1021, 1022, 1027, 1028, 102004, 102006, 1029)


def _beat(e, before, after):
    """Turn, play_timing, choices and pay of one story beat. Stats, points, energy and mood only when not at a limit."""
    a, b = before["chara_info"], after["chara_info"]
    pay = {k: b[k] - a[k] for k in (*STATS, "skill_point") if b[k] != a[k]}
    for t in (102, 103):
        x, y = ([r["evaluation"] for r in ci["evaluation_info_array"] if r["target_id"] == t] for ci in (a, b))
        full = y == [100] and t == 102 and {1016: 5, 1019: 5, 1022: 10}.get(e["event_id"])   # clipped at the top
        if x and y and (y != x or full):
            pay[t] = full or y[0] - x[0] - 2 * (9 in a["chara_effect_id_array"])   # Hot Topic
    if b["vital"] > a["vital"]:
        pay["vital"] = 30 if b["vital"] == b["max_vital"] else b["vital"] - a["vital"]   # clipped at the top
    return a["turn"], e["story_id"], len(choices(e)), str(sorted(pay.items(), key=str))


@cache
def career(scenario=1, seed=1):
    """[(endpoint, reply data)] of a whole career played here. In a process of its own: play() needs
    its throwaway data folder set before the server is imported, or it writes to the real one."""
    out = subprocess.run([sys.executable, "-X", "utf8", "-c", f"""
import json, sys
sys.path.insert(0, "tools")
import ps_playthrough as p
def spy(name, r):
    d = r.get("data") or {{}}
    if d.get("chara_info"):
        print("@" + json.dumps([name.split("/")[-1], {{k: d[k] for k in {KEEP} if k in d}}]))
p.SPY = spy
print("#", *p.play(({scenario}, {seed}))[2:4])"""], cwd=ROOT, capture_output=True, encoding="utf-8").stdout
    print("     played here: turn", *[x[2:] for x in out.splitlines() if x[0:1] == "#"])
    return [json.loads(x[1:]) for x in out.splitlines() if x[0:1] == "@"]


def beats():
    """URA's fixed story beats, played in a whole career here against the recorded ones: when, how and what for."""
    real, timing = {}, C.defaultdict(set)
    for e, _pick, before, after in resolved("single_mode"):
        if e["event_id"] in BEATS:
            real.setdefault(e["event_id"], C.Counter())[_beat(e, before, after)] += 1
            timing[e["event_id"]].add(e["play_timing"])
    seen, ok, played, origin = {}, 0, career(), None
    for (came, before), (name, after) in zip(played, played[1:]):
        origin = came if came in ("exec_command", "race_out") else origin
        for e in before.get("unchecked_event_array") or ():
            if name == "check_event" and e["event_id"] in BEATS:
                seen[e["event_id"]] = (_beat(e, before, after), e["play_timing"], origin)
    for eid in BEATS:
        want = real[eid].most_common(1)[0][0] if eid in real else None
        got = seen.get(eid)
        if eid == 1029 and got:   # its turn is the race that passes 50,000 fans
            want, got = want[1:], (got[0][1:], *got[1:])
        # 1 opens a turn; what closes one carries its race's 3 or its command's 6.
        good = bool(got) and got[0] == want and got[1] == (1 if timing[eid] == {1} else 3 if got[2] == "race_out" else 6)
        ok += good
        if not good:
            print(f"     {eid}: real {want} timing {timing[eid]}, here {got}")
    check("URA's story beats: turn, story, choices, pay and timing", ok, len(BEATS))


def _rows(d):
    """The bond rows of a URA screen that are not the deck's: ids, who has appeared, and ura_data_set's copy of rows and commands."""
    rows = d["chara_info"]["evaluation_info_array"]
    own = (d.get("ura_data_set") or {}).get("evaluation_info_array")
    ids = [r["target_id"] for r in rows]
    shown, marks = ((x.get("command_info_array") or [] for x in (d.get("home_info") or {}, d.get("ura_data_set") or {})))
    # the duel mark is 2001 on Happy Meek's facility and null on the others, never 0 (97,556 null of 99,965 real rows)
    same = ([(c["command_type"], c["command_id"]) for c in shown] == [(c["command_type"], c["command_id"]) for c in marks]
            and all(c.get("versus_event_partner_id", 0) in (None, 2001) for c in marks))
    return (tuple((r["target_id"], r["is_appear"]) for r in rows if r["target_id"] > 6), ids == sorted(ids), same,
            own and ([r["target_id"] for r in own] == ids, str([tuple(sorted(r.items())) for r in own if r["target_id"] > 6])))


def npc_rows():
    """The bond rows of URA's NPCs, and how often the Director and the Reporter are away."""
    real = {_rows(d) for _t, _n, req, d in log("single_mode") if not req and d.get("chara_info") and d.get("ura_data_set")}
    ours = [_rows(d) for name, d in career() if d.get("ura_data_set")]
    check("URA's NPC bond rows and ura_data_set on every screen", sum(r in real for r in ours), len(ours))
    away, turns_ = C.Counter(), {}
    for family in FAMILIES:
        for _t, _n, req, d in log(family):
            ci = d.get("chara_info") if not req else None
            cmds = (d.get("home_info") or {}).get("command_info_array") if ci else None
            if cmds and ci["playing_state"] == 1 and ci["turn"] not in CAMP and any(
                    c["command_id"] == 105 and c["is_enable"] for c in cmds):
                turns_[family, ci["start_time"], ci["turn"]] = (
                    [r["target_id"] for r in ci["evaluation_info_array"] if r["is_appear"] and r["target_id"] in (102, 103)],
                    {p for c in cmds for p in c.get("training_partner_array") or ()})
    for appear, there in turns_.values():
        away.update(p in there for p in appear)
    n = away.total()
    ours = sum(2 - len(events.npc_placements(t, [102, 103], seed)) for seed in range(100) for t in range(1, 73)) / 14400
    print(f"     Director and Reporter away: real {away[False]} of {n} = {away[False] / n:.1%}, here {ours:.1%}")
    check("how often the Director and the Reporter are away (within 2.5 SE)",
          abs(away[False] / n - ours) < 2.5 * (ours * (1 - ours) / n) ** .5, 1)


def levelups():
    """The event that announces a facility's new level, by facility."""
    real, cmd = C.Counter(), None
    for _t, name, req, d in log("single_mode"):
        if req:
            cmd = req.get("command_id") if name == "exec_command" else cmd
            continue
        for e in d.get("unchecked_event_array") or ():
            if e["story_id"] == 400000005:
                real[cmd, e["event_id"]] += 1
    scenario = s.scenarios.get(1)
    check("URA's level-up event per facility", sum(v for (c, e), v in real.items() if scenario.facility_levelup_event(c)[0] == e),
          real.total())


def _chain_events(rows):
    """[(event kind, timing, what opened its chain, the timing before it in the chain)] of career screens in order."""
    out, opener, last, seen = [], None, None, None
    for name, d in rows:
        if name in ("exec_command", "race_out", "race_entry"):
            opener, last = name, None
        for e in (d.get("unchecked_event_array") or ()):
            i, story, key = e["event_id"], e["story_id"], (d["chara_info"]["start_time"], e["event_id"], e["story_id"], d["chara_info"]["turn"])
            if key != seen:
                kind = ("support" if i in (10002, 20000) else "hint" if 20001 <= i <= 20079 else "pal" if 21000 <= i < 22000
                        else f"own {story % 1000 // 100}xx" if story // 100000000 == 5 and not 7000 < i < 7100 else i)
                out.append((kind, e["play_timing"], opener, last))
            seen, last = key, e["play_timing"]
        if not d.get("unchecked_event_array"):
            last = None
    return out


def ura_stories():
    """URA's own random stories: envelope, preview and result of each (their rate is in turn_stories)."""
    from app import event_engine
    shown, asked, where, n, good, paid = {}, None, C.Counter(), 0, 0, []
    for _t, name, req, d in log("single_mode"):
        if req:
            asked = req.get("event_id") if name == "get_choice_reward" and not req.get("chara_id") else None
        elif d.get("chara_info"):
            shown = {e["event_id"]: (e, d["chara_info"]) for e in d.get("unchecked_event_array") or ()}
            for e, _ci in shown.values():
                if e["story_id"] in s._URA_STORIES:
                    ours = event_engine.career_event_entry({"choices": [{"effects": x} for x in s._URA_STORIES[e["story_id"]]]}, s._URA_STORY_EVENT_ID, e["story_id"])
                    n, good = n + 1, good + (ours == {k: e.get(k) for k in ours})
        elif asked in shown and shown[asked][0]["story_id"] in s._URA_STORIES:
            e, ci = shown[asked]
            ours = event_engine.choice_reward_array({"choices": [{"effects": x} for x in s._URA_STORIES[e["story_id"]]]}, ci)
            paid.append(("preview", ours == d["choice_reward_array"]))
    check("URA's own stories: the event", good, n)
    for e, pick, before, after in resolved("single_mode"):
        if e["story_id"] in s._URA_STORIES:
            a, b = json.loads(json.dumps(before["chara_info"])), after["chara_info"]
            event_engine.apply_choice(a, {"choices": [{"effects": x} for x in s._URA_STORIES[e["story_id"]]]}, max(pick, 1))
            paid.append(("result", all(a[k] == b[k] for k in ("speed", "stamina", "power", "guts", "wiz", "motivation", "vital", "skill_point"))
                         and all((x["target_id"], x["evaluation"]) == (y["target_id"], y["evaluation"])
                                 for x, y in zip(a["evaluation_info_array"], b["evaluation_info_array"]))))
    with ThreadPoolExecutor(4) as pool:     # three careers were too few: some had none of her stories
        played = list(pool.map(lambda seed: career(1, seed), range(1, 9)))
    late = {who: [next(r["is_appear"] for r in d["chara_info"]["evaluation_info_array"] if r["target_id"] == 103)
                  for d in rows if d.get("chara_info") for e in d.get("unchecked_event_array") or ()
                  if s._REPORTER_BOND in s._URA_STORIES.get(e["story_id"], [[]])[0]]
            for who, rows in (("real", [d for _t, _n, req, d in log("single_mode") if not req]),
                              ("here", [d for replies_ in played for _n, d in replies_]))}
    for who, rows in late.items():
        check(f"URA's own stories: the Reporter's three wait for her arrival, {who}", sum(rows), len(rows))
    for kind in ("preview", "result"):
        check(f"URA's own stories: the {kind}", sum(g for k, g in paid if k == kind), sum(k == kind for k, _g in paid))


def chains():
    """Every event's timing, and that what closes the played turn (3 / 6) never follows what opens the next (1)."""
    real, back, n = C.defaultdict(set), 0, 0
    for family in ("single_mode", "single_mode_live"):
        for kind, timing, _o, last in _chain_events((x, d) for _t, x, req, d in log(family) if not req and d.get("chara_info")):
            real[kind].add(timing)
            n += last is not None
            back += last == 1 and timing in (3, 6)
    print(f"     real: {back} of {n} chained events go back to the played turn")
    ours = [e for played in (career(1, 1), career(1, 3), career(3, 1)) for e in _chain_events(played)]
    known = [(k, t, o) for k, t, o, _l in ours if k in real]
    good = [t in real[k] or t == {"race_out": 3, "exec_command": 6}[o] and bool(real[k] & {3, 6}) for k, t, o in known]
    print("     off:", C.Counter(x for x, g in zip(known, good) if not g).most_common(6))
    check("the timing of every event", sum(good), len(good))
    check("no event of the played turn after one of the next", sum(not (l == 1 and t in (3, 6)) for _k, t, _o, l in ours), len(ours))


def npc_bond():
    """What events pay the Director and the Reporter (+2 under Hot Topic), and Extra Training's preview."""
    from app import event_engine
    paid, asked, previews = [], None, []
    ours = event_engine.shared_event(715, 100101, {"stat": "speed", "scenario_id": 1})
    ours = [event_engine.choice_reward_array(ours, {"scenario_id": 1, "chara_effect_id_array": hot}) for hot in ([], [9])]
    for family in FAMILIES:
        for e, _pick, before, after in resolved(family):
            a, eid = before["chara_info"], e["event_id"]
            tid, base = ((102, 10 if eid == 1022 else 5) if eid in (1002, 1003, 1004, 1005, 1016, 1019, 1022)
                         else (103, events.appraisal_bond_gain(103)) if 1007 <= eid <= 1010 else (0, 0))
            old, new = (next((r["evaluation"] for r in c["evaluation_info_array"] if r["target_id"] == tid), 100)
                        for c in (a, after["chara_info"]))
            if tid and old < 85:
                paid.append(new - old == s.conditions.event_npc_bond(a, tid, base))
        for _t, name, req, d in log(family):
            if req:
                asked = req.get("event_id") if name == "get_choice_reward" else None
            elif asked == 7017 and "choice_reward_array" in d:
                previews.append(d["choice_reward_array"] in ours)
    check("bond an event pays the Director or the Reporter", sum(paid), len(paid))
    check("Extra Training's preview", sum(previews), len(previews))


def guest_pay():
    """A story of a support card outside the deck pays its base amounts: the card's own event bonus is not applied."""
    import random
    from app import event_engine
    keys, boost, ok, base, n = STATS + ("skill_point", "vital", "max_vital"), event_engine.event_boost, 0, 0, 0

    def pays(a, ev, pick, card, branch):
        """What this server pays, over the seeds (a random stat among the effects: some seed draws the real one)."""
        got = []
        for seed in range(8):
            ci = copy.deepcopy(a)
            random.seed(seed)
            event_engine.apply_choice(ci, ev, max(pick, 1), event_engine.source_default_chara("support", card),
                                      source_card_id=card, branch=branch)
            got.append([ci[k] for k in keys])
        return got

    for family in FAMILIES:
        for e, pick, before, after in resolved(family):
            card, sid, a, b = e["event_contents_info"]["support_card_id"], e["story_id"], before["chara_info"], after["chara_info"]
            if (not card or not 800000000 <= sid < 900000000 or card in {c["support_card_id"] for c in a["support_card_array"]}
                    or boost(card) == (0, 0)):
                continue
            ev = event_engine.event_by_story_id(card, sid)[1]
            if not ev:
                continue
            real = [b[k] for k in keys]
            n += 1
            served = real in pays(a, ev, pick, card, after["select_index"])
            event_engine.event_boost = lambda *_a: (0, 0)     # the base amounts, whatever the server does
            plain = real in pays(a, ev, pick, card, after["select_index"])
            event_engine.event_boost = boost
            base += plain
            ok += plain and served
    print(f"     stories of cards outside the deck: {base} of {n} pay the base amounts (the rest differ in their data)")
    check("a card outside the deck pays its story with no card bonus", ok, base)


def extra_training():
    """Extra Training after a training: its rate, and never at camp, after a failure or after turn 72.
    A reply carries ONE event, and half of the Extra Trainings wait behind another event of the same
    training (a hint, the Director, a duel) and come in a check_event reply: counting exec_command
    replies alone finds 3%. So the rate is taken over the turns whose check_event replies are kept."""
    n, win = C.Counter(), C.Counter()
    for family in FAMILIES:
        rows = [r for r in log(family) if r[1] in ("exec_command", "check_event", "race_entry")]
        start = max(min(r[0] for r in rows if r[1] == e) for e in ("exec_command", "check_event"))
        played = []
        for ts, name, req, d in rows:
            if req and name != "check_event":
                played.append({"req": req if name == "exec_command" else {}, "whole": ts >= start, "events": set()})
            elif not req and played and d.get("chara_info"):
                if name == "exec_command":
                    played[-1].setdefault("state", (d.get("command_result") or {}).get("result_state"))
                played[-1]["events"] |= {e["event_id"] for e in d.get("unchecked_event_array") or ()}
        for t in played:
            if t["req"].get("command_type") == 1 and "state" in t:
                turn, cmd = t["req"].get("current_turn") or 0, t["req"].get("command_id") or 0
                kind = ("failed" if t["state"] != 2 else "camp" if 601 <= cmd <= 605
                        else "late" if turn > s._EXTRA_TRAINING_LAST_TURN else "ok")
                n[kind, 7017 in t["events"]] += 1
                win[kind, 7017 in t["events"]] += t["whole"]
    p, hit, all_ = s._EXTRA_TRAINING_CHANCE, win["ok", True], win["ok", True] + win["ok", False]
    print(f"     Extra Training: real {hit} of {all_} successful non-camp trainings through 72 = {100 * hit / all_:.2f}%, here {100 * p:.2f}%")
    check("Extra Training's rate (within 2 standard errors)", abs(hit - p * all_) <= 2 * (p * (1 - p) * all_) ** .5, 1)
    check("Extra Training: none at camp, after a failure or after turn 72",
          sum(v for (k, more), v in n.items() if k != "ok" and not more), sum(v for (k, _m), v in n.items() if k != "ok"))


def _ending(ci, lost, seed):
    """The events this server plays after ci's last race, with what each one paid, from race_out on."""
    ci = {**copy.deepcopy(ci), "state": 1, "playing_state": 1, "disable_skill_id_array": ci.get("disable_skill_id_array") or []}
    mem = {s.STATE_KEY: {"data": {"chara_info": ci, "race_history": []}},
           s.RACE_CTX_KEY: {"finals_round": (ci["turn"] - 72) // 2, "won": not lost, "player_finish_order": 1 + lost}}
    store, goals = s.state_store, s._all_route_goals_cleared
    keep = store.get_state, store.save_state
    store.get_state, store.save_state, s._all_route_goals_cleared = lambda v: mem, lambda v, st: None, lambda *a: True
    out = []
    try:
        s.random.seed(seed)
        d = s.handle_ura_race_out({"viewer_id": 1})["data"]
        while d["unchecked_event_array"]:
            e, before = d["unchecked_event_array"][0], copy.deepcopy(d["chara_info"])
            d = s.handle_ura_check_event({"viewer_id": 1, "event_id": e["event_id"], "choice_number": 0, "current_turn": ci["turn"]})["data"]
            after = d["chara_info"]
            if e["event_id"] < 11:
                out.append(((e["event_id"], str(choices(e))), [after[k] - before[k] for k in STATS + ("skill_point",)]))
    finally:
        store.get_state, store.save_state = keep
        s._all_route_goals_cleared = goals
    return out


def lost_goals():
    """A lost goal (race, or points still short after the turn's last race): the whole career-over event of our race_out."""
    same = n = 0
    for family in FAMILIES:
        for _ts, name, _req, d in log(family):
            real = next((e for e in (d or {}).get("unchecked_event_array") or () if e["story_id"] == 400000090), None)
            if name != "race_out" or not real:
                continue
            ci = {**copy.deepcopy(d["chara_info"]), "state": 1, "playing_state": 1}
            _turn, _sort, kind, program, *_ = next(g for g in s._route_all_goals(tuple(ci["route_race_id_array"])) if g[0] == ci["turn"])
            mem = {s.STATE_KEY: {"data": {"chara_info": ci, "race_history": []}},
                   s.RACE_CTX_KEY: {"turn": ci["turn"], "is_goal": kind == 1, "program_id": program if kind == 1 else 0, "player_finish_order": 17}}
            store = s.state_store
            keep = store.get_state, store.save_state
            store.get_state, store.save_state = lambda v: mem, lambda v, st: None
            try:
                ours = s.handle_ura_race_out({"viewer_id": 1})["data"]["unchecked_event_array"]
            finally:
                store.get_state, store.save_state = keep
            n += 1
            same += ours == [real]
    check("lost goal: the career-over event, field by field, all careers", same, n)


def appraisals():
    """Every recorded appraisal of the Director, the Reporter and a scenario's own NPC: the story, timing and choice we send."""
    same, seen = 0, set()
    for scenario, family in enumerate(FAMILIES, 1):
        ids = {tier[1] for tiers in (s.scenarios.get(scenario).appraisal_events() or events.APPRAISAL_EVENTS).values() for tier in tiers}
        for _t, _n, req, d in log(family):
            for e in (d.get("unchecked_event_array") or ()) if not req and d.get("chara_info") else ():
                key = d["chara_info"]["start_time"], d["chara_info"]["turn"], e["event_id"]
                if e["event_id"] in ids and key not in seen:
                    seen.add(key)
                    ours = events.event_entry(e["event_id"], d["chara_info"]["card_id"] // 100)
                    same += (all(ours[k] == e[k] for k in ("story_id", "chara_id", "play_timing"))
                             and choices(ours) == choices(e))
    check("appraisal: story, timing and choice of every one, all careers", same, len(seen))


for f in [globals()[x] for x in sys.argv[1:]] or (race_fields, happy_meek, duels, finals, race_results, turn_stories, beats, ura_stories, chains, npc_bond, guest_pay, extra_training, npc_rows, levelups, lost_goals, appraisals):
    f()
done()
