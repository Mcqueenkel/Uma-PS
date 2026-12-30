"""Career events: what each real event paid against what this server pays for it.

A real resolution is a check_event reply; the state before it is the reply that served the event
(same career, same event id). The server matches when the real state after is one of the outcomes
its own commit produces for that story and choice (stats, skill points, energy, max energy, mood,
bond, hints, conditions). An event the server has no data for is a miss."""
from common import *
import collections, copy, itertools, random, re
from app import event_engine as E
from app.scenarios.venus import impl as venus

FAMS = ("single_mode", "single_mode_team", "single_mode_live", "single_mode_free", "single_mode_venus")
TS = re.compile(r'"ts": ([0-9.]+)')
BIG = {"finish", "factor_select", "race_start", "load", "team_race_start", "venus_race_start", "opponent_list", "team_race_analyze"}
KEEP = ("card_id", "turn", "scenario_id", "start_time", "speed", "stamina", "power", "guts", "wiz", "max_speed", "max_stamina",
        "max_power", "max_guts", "max_wiz", "vital", "max_vital", "motivation", "fans", "skill_point", "rarity", "talent_level",
        "proper_ground_turf", "proper_ground_dirt", "skill_array", "skill_tips_array", "support_card_array",
        "evaluation_info_array", "chara_effect_id_array")
STATS = ("speed", "stamina", "power", "guts", "wiz")
LONG = {r["short_story_id"]: r["story_id"] for r in master_data.query(
    "SELECT story_id, short_story_id FROM single_mode_story_data WHERE short_story_id>0")}


def family(fam, lib):
    """Slim replies of one career family inside the time its check_event recordings span, oldest first."""
    files = sorted(glob.glob(str(lib / fam / "*.jsonl")))
    span = [float(m.group(1)) for p in files if Path(p).name.startswith("check_event")
            for line in open(p, encoding="utf-8", errors="ignore") for m in [TS.search(line[:80])] if m]
    out = []
    for p in files if span else ():
        ep = Path(p).name.split(".")[0]
        if ep in BIG:
            continue
        req = None
        for line in open(p, encoding="utf-8", errors="ignore"):
            m = TS.search(line[:80])
            if not m or not min(span) - 1800 <= float(m.group(1)) <= max(span) + 120:
                req = None
                continue
            try:
                packet = json.loads(line)
            except ValueError:
                continue
            body = packet.get("data") or {}
            if packet.get("direction") == "REQ":
                req = body.get("payload") or {}
                req = {k: req.get(k) for k in ("event_id", "choice_number", "command_type", "command_id")}
                continue
            d = body.get("data") or {}
            ci, ev = d.get("chara_info") or {}, [e for e in d.get("unchecked_event_array") or () if isinstance(e, dict)]
            levels = {str(x["chara_id"]): x["venus_level"] for x in (d.get("venus_data_set") or {}).get("venus_chara_info_array") or ()}
            if ep == "check_event" and req:
                req["played"] = d.get("select_index")       # the branch of the story the choice led to
            if ep == "get_choice_reward" and req:
                out.append((float(m.group(1)), ep, req, None, d.get("choice_reward_array")))
            elif ci or ep == "check_event":
                out.append((float(m.group(1)), ep, req, {**{k: ci.get(k) for k in KEEP}, "goddesses": levels} if ci else None, ev[0] if ev else None))
            req = None
    return sorted(out, key=lambda r: r[0])


def resolutions():
    """(family, event entry, state before, state after, choice, previews asked in between) of every real event resolution,
    in api_library and in the older recordings beside it (July 2026, careers 1-4)."""
    for lib, fam in itertools.product((LIB, *sorted(LIB.parent.glob(LIB.name + "_until_*"))), FAMS):
        careers = collections.defaultdict(list)
        key = None
        for row in family(fam, lib):
            if row[3] and row[3].get("start_time"):
                key = row[3]["start_time"], row[3]["card_id"]
            if key and (row[3] or row[1] == "get_choice_reward"):
                careers[key if row[3] is None or not row[3].get("start_time") else (row[3]["start_time"], row[3]["card_id"])].append(row)
        for rows in careers.values():
            prev, seen = None, []
            for _ts, ep, req, ci, ev in rows:
                if ep == "get_choice_reward":
                    if prev and prev[1] and prev[1].get("event_id") == req.get("event_id") and ev:
                        seen.append(ev)
                    continue
                if ep == "check_event" and req and prev and prev[1] and prev[1].get("event_id") == req.get("event_id"):
                    served = [c["select_index"] for c in (prev[1].get("event_contents_info") or {}).get("choice_array") or ()]
                    # until October 2026 only the entry named the branch of each choice
                    played = req["played"] or (served[max(1, int(req.get("choice_number") or 1)) - 1:] or [None])[0]
                    yield fam, {**prev[1], "played": played}, prev[0], ci, req.get("choice_number"), seen
                prev, seen = (ci, ev), []


def view(ci):
    return (tuple(ci.get(k) or 0 for k in STATS), ci.get("skill_point") or 0, ci.get("vital") or 0, ci.get("max_vital") or 0,
            ci.get("motivation") or 0,
            tuple(sorted((e["target_id"], e["evaluation"]) for e in ci.get("evaluation_info_array") or ())),
            tuple(sorted((t["group_id"], t["rarity"], t["level"]) for t in ci.get("skill_tips_array") or ())),
            tuple(sorted(ci.get("chara_effect_id_array") or ())),
            tuple(sorted((k["skill_id"], k["level"]) for k in ci.get("skill_array") or ())))


def outcomes(ev, choice, before, default_chara=None, card=None):
    """Every state the server's commit can leave for this event and choice: each branch it can serve, ten rolls each."""
    choices = ev.get("choices") or [{}]
    number = max(1, int(choice or 1))
    one = choices[number - 1] if number <= len(choices) else choices[0]
    first = E._branch_offset(one, before) + 1
    state, found = {}, []
    venus.state(state)["levels"].update(before["goddesses"])    # Byerley's raises what a support card's story pays
    for branch in range(first, first + len(E._choice_effect_groups(E.resolve_segments(one, before)))):
        for seed in range(10):
            random.seed(seed * 7919 + 13)
            ci = copy.deepcopy(before)
            E.apply_choice(ci, ev, number, default_chara, source_card_id=card, full_state=copy.deepcopy(state), branch=branch)
            if view(ci) not in found:
                found.append(view(ci))
    return found


def support_event(card, sid):
    """The event the server serves for a support story, found the way its commit finds it."""
    ev = (E.event_by_story_id(card, sid) or (None, None))[1] if card else None
    return ev or E.resolve(sid, E.event_title(sid))


def trainee_event(sid, card):
    kind = {101: "new_year", 102: "new_year_2", 104: "summer_camp"}.get(sid % 1000)
    if kind:
        return E.seasonal_event(kind, card)
    return E.resolve(sid, E.event_title(sid), card) or (E.shared_event(sid % 1000, card) if sid % 1000 != 715 else None)


def rewards(rows):
    """Per class of event: how many real resolutions the server's commit reproduces, and how many it has an event for."""
    ok, known, n = collections.Counter(), collections.Counter(), collections.Counter()
    for fam, entry, before, after, choice, _seen in rows:
        sid = LONG.get(entry.get("story_id") or 0, entry.get("story_id") or 0)
        card = (entry.get("event_contents_info") or {}).get("support_card_id") or 0
        suffix = sid % 1000
        if 800000000 <= sid < 900000000:
            if sid in (830137003, 830137030, 830137031, 800001001) or sid < 809000000 and suffix == 3:
                continue        # the goddess card's scenario stories; 'A Hint for Growth' is the hint rule below
            kind = ("support chain" if sid >= 810000000 else "support random") + (", goddess card 30137" if card == 30137 else "")
            ev, default = support_event(card, sid), E.source_default_chara("support", card)
            if ev and sid >= 810000000 and card != 30137:   # the commit finds the event again by the title it was served under
                title = E.event_by_story_id(card, sid)[0]
                ev = ev if E.resolve_source("support", card, title) == ev else None
        elif 500000000 <= sid < 600000000 and (702 <= suffix <= 707 or 500 <= suffix < 600 or 800 <= suffix < 900 or 113 <= suffix < 200
                                             or suffix in (101, 102, 104, 719, 720, 722)):
            if entry.get("event_id") in RULE_PAID:
                continue
            kind = ("trainee story that may give Slacker or Migraine" if suffix in (719, 722) else
                    "trainee outing" if 702 <= suffix <= 707 else "trainee random" if suffix >= 500 else "trainee own story"
                    if suffix >= 113 else "trainee new year and camp")
            ev, default, card = trainee_event(sid, before["card_id"]), before["card_id"] // 100, None
            if ev and "secret" in (ev.get("section") or "") and entry.get("play_timing") == 3:
                ev = s._race_scaled(ev, before)     # behind a race it pays like the race, see secret_stories
        else:
            continue
        n[kind] += 1
        known[kind] += bool(ev)
        # a trainee's own story without an event is played as a plain story that pays nothing
        ok[kind] += (view(after) in outcomes(ev, choice, before, default, card) if ev
                     else kind == "trainee own story" and view(after) == view(before))
    return ok, known, n


def gains(preview):
    return [(c.get("select_index"), sorted((g["display_id"], g["effect_value_0"], g["effect_value_1"], g["effect_value_2"])
                                           for g in c.get("gain_param_array") or ())) for c in preview or ()]


def previews(rows):
    """What the buttons of an event list before the choice (get_choice_reward, recorded in URA careers only). Race
    stories, a failed training and Extra Training have previews of their own rules."""
    ok = n = 0
    for fam, entry, before, after, _choice, seen in rows:
        sid = LONG.get(entry.get("story_id") or 0, entry.get("story_id") or 0)
        card = (entry.get("event_contents_info") or {}).get("support_card_id") or 0
        if 800000000 <= sid < 900000000:
            ev, default = support_event(card, sid), E.source_default_chara("support", card)
        elif 500000000 <= sid < 600000000 and sid % 1000 not in (708, 709, 710, 713, 715):
            ev, default, card = trainee_event(sid, before["card_id"]), before["card_id"] // 100, None
        else:
            continue
        for real in seen:
            n += 1
            ok += gains(real) == gains(E.choice_reward_array(ev or {}, before, default, source_card_id=card))
    return ok, n


def conditions(rows):
    """A good condition (Fast Learner, Charming, Hot Topic, Practice Perfect) listed on a plain choice of a trainee's
    event is a chance: the grant is played as branch 2, and the preview lists both outcomes of each choice."""
    ok, n = collections.Counter(), collections.Counter()
    for fam, entry, before, after, choice, seen in rows:
        sid = LONG.get(entry.get("story_id") or 0, entry.get("story_id") or 0)
        ev = trainee_event(sid, before["card_id"]) if 500000000 <= sid < 600000000 and entry.get("event_id") not in RULE_PAID else None
        if not ev or "secret" in (ev.get("section") or "") or not any(
                e.get("type") == "condition" and e.get("condition_id") in (7, 8, 9, 10)
                for c in ev["choices"] for e in c.get("effects") or ()):
            continue
        ci = copy.deepcopy(before)
        E.apply_choice(ci, ev, max(1, int(choice or 1)), before["card_id"] // 100, branch=entry["played"])
        n["grant"] += 1
        ok["grant"] += view(ci)[7] == view(after)[7]
        for real in seen:
            n["preview"] += 1
            ok["preview"] += gains(real) == gains(E.choice_reward_array(ev, before, before["card_id"] // 100))
    return ok, n


def unique_level(rows):
    """Valentine's Day, Fan Fest and Holiday Season: the unique skill's level, what else the story pays, and the branch
    it is served on (2 with the level, 1 without)."""
    ok, n = collections.Counter(), collections.Counter()
    for fam, entry, before, after, _choice, _seen in rows:
        turn = {3007: 51, 3008: 55, 3009: 72}.get(entry.get("event_id"))
        ci, state, reply = copy.deepcopy(before), {}, {"data": {}}
        if not turn or not s._maybe_queue_unique_level(reply, state, {"data": {"chara_info": ci}}, turn):
            continue
        branch = reply["data"]["unchecked_event_array"][0]["event_contents_info"]["choice_array"][0]["select_index"]
        E.apply_choice(ci, state[E.CAREER_EVENT_CTX_KEY]["event"], 1, branch=branch)
        kind = "Valentine's Day and Holiday Season" if turn != 55 else "Fan Fest, Unity Cup" if fam == "single_mode_team" else "Fan Fest"
        n[kind] += 1
        ok[kind] += (view(ci) == view(after) and branch == entry["event_contents_info"]["choice_array"][0]["select_index"]
                     and sorted((k["skill_id"], k["level"]) for k in ci["skill_array"])
                     == sorted((k["skill_id"], k["level"]) for k in after["skill_array"]))
    return ok, n


def hints(rows):
    """The skill hint of a one-outcome choice: its level after the event, and that a learned skill gets none."""
    ok, n = collections.Counter(), collections.Counter()
    for fam, entry, before, after, choice, _seen in rows:
        sid = LONG.get(entry.get("story_id") or 0, entry.get("story_id") or 0)
        card = (entry.get("event_contents_info") or {}).get("support_card_id") or 0
        if card == 30137 or not 500000000 <= sid < 900000000 or entry.get("event_id") in RULE_PAID:
            continue
        ev = support_event(card, sid) if sid >= 800000000 else trainee_event(sid, before["card_id"])
        choices = (ev or {}).get("choices") or [{}]
        number = max(1, int(choice or 1))
        groups = E._choice_effect_groups(E.resolve_segments(choices[number - 1] if number <= len(choices) else choices[0], before))
        learned = {k["skill_id"] for k in before.get("skill_array") or ()}
        for e in groups[0] if len(groups) == 1 else ():
            if e.get("type") != "skill_hint" or "/" in str(e.get("value")):
                continue
            key = master_data.skill_tip_key(e["skill_id"])
            mine = copy.deepcopy(before)
            E._apply_skill_hint(mine, e["skill_id"], E._parse_value(e.get("value"), 1))
            kind = "learned" if any(k == e["skill_id"] or master_data.skill_tip_key(k) == (key[0], key[1] + 1) for k in learned) else "new"
            n[kind] += 1
            ok[kind] += [t["level"] for t in mine.get("skill_tips_array") or () if (t["group_id"], t["rarity"]) == key] == [
                t["level"] for t in after.get("skill_tips_array") or () if (t["group_id"], t["rarity"]) == key]
    return ok, n


def branches(rows):
    """A choice with several outcomes, of a support card's or a trainee's story: the branch the real server played names
    the outcome it paid. (Misses left: another card's bonus on top of the payout.)"""
    ok = n = 0
    for fam, entry, before, after, choice, _seen in rows:
        sid = LONG.get(entry.get("story_id") or 0, entry.get("story_id") or 0)
        card = (entry.get("event_contents_info") or {}).get("support_card_id") or 0
        if 800000000 <= sid < 900000000 and card != 30137:
            ev, default = support_event(card, sid), E.source_default_chara("support", card)
        elif 500000000 <= sid < 600000000 and sid % 1000 >= 500 and sid % 1000 not in (708, 709, 710, 713, 715):
            ev, default, card = trainee_event(sid, before["card_id"]), before["card_id"] // 100, None
        else:
            continue
        choices, number = (ev or {}).get("choices") or [{}], max(1, int(choice or 1))
        one = choices[number - 1] if number <= len(choices) else choices[0]
        if entry.get("event_id") in RULE_PAID or len(E._choice_effect_groups(E.resolve_segments(one, before))) < 2:
            continue
        n += 1
        for seed in range(10):
            random.seed(seed)
            ci = copy.deepcopy(before)
            E.apply_choice(ci, ev, number, default, source_card_id=card, branch=entry["played"])
            if view(ci) == view(after):
                ok += 1
                break
    return ok, n


def charming(rows):
    """What a support event really adds to its card's bond while the trainee is Charming: two more than it lists."""
    ok = n = 0
    for fam, entry, before, after, choice, _seen in rows:
        sid = LONG.get(entry.get("story_id") or 0, entry.get("story_id") or 0)
        card = (entry.get("event_contents_info") or {}).get("support_card_id") or 0
        ev = support_event(card, sid) if 8 in (before["chara_effect_id_array"] or ()) and 800000000 <= sid < 900000000 else None
        if ev and card != 30137 and sid % 1000 != 3 and view(before)[5] != view(after)[5]:
            n += 1
            ok += view(after)[5] in [o[5] for o in outcomes(ev, choice, before, E.source_default_chara("support", card), card)]
    return ok, n


def story_only(rows):
    """Stories that pay nothing on the real server (the server reaches them with no reward of its own), and the
    camp-end story, which pays +5 to three stats."""
    ok, n = collections.Counter(), collections.Counter()
    for fam, entry, before, after, _choice, _seen in rows:
        event = entry.get("event_id")
        if event in (1001, 1013, 1014, 1015, 102005, 3003, 3005, 201146, 201147, 201148, 101008):
            ci = copy.deepcopy(before)
            s.single_mode_events.apply_effect(ci, event)
            n["nothing"] += 1
            ok["nothing"] += view(ci)[:5] == view(after)[:5]     # stats, skill points, energy, mood; a new bond row is no pay
        elif event in (3010, 3011):
            n["camp"] += 1
            for seed in range(120):
                random.seed(seed)
                ci, state = copy.deepcopy(before), {}
                s._maybe_queue_chara_story({"data": {}}, state, {"data": {"chara_info": ci}}, 41 if event == 3010 else 65)
                ctx = [c for c in state.get(s.CAREER_CTX_QUEUE_KEY) or () if c["event_id"] == event]
                if not ctx:
                    break
                E.apply_choice(ci, ctx[0]["event"], 1)
                if view(ci) == view(after):
                    ok["camp"] += 1
                    break
    return ok, n


def secret_stories(rows):
    """A trainee's secret story played behind a race: it pays like a race reward, scaled by the deck's Race Bonus, and
    is served on the real branch."""
    ok = n = 0
    for fam, entry, before, after, choice, _seen in rows:
        sid = LONG.get(entry.get("story_id") or 0, entry.get("story_id") or 0)
        ev = E.resolve(sid, E.event_title(sid), before["card_id"]) if 500000000 <= sid < 600000000 else None
        if ev and "secret" in (ev.get("section") or "") and entry.get("play_timing") == 3:
            n += 1
            ok += (view(after) in outcomes(s._race_scaled(ev, before), choice, before, before["card_id"] // 100)
                   and E.choice_array(ev, chara_info=before)[0]["select_index"]
                   == entry["event_contents_info"]["choice_array"][0]["select_index"])
    return ok, n


def condition_stories(rows):
    """The story a held condition plays on its own (Night Owl, Skin Troubles): what it costs."""
    ok = n = 0
    for fam, entry, before, after, choice, _seen in rows:
        held = {7001: 1, 7002: 3}.get(entry.get("event_id"))
        if not held:
            continue
        s.conditions.rolled_conditions = lambda _ci: [held]
        found = []
        for seed in range(40):      # a mood step more is a chance
            random.seed(seed)
            ci, state = copy.deepcopy(before), {}
            s._maybe_fire_condition_event(state, {"data": {"chara_info": ci}}, {"data": {}})
            E.apply_choice(ci, state[E.CAREER_EVENT_CTX_KEY]["event"], 1)
            found.append(view(ci))
        n += 1
        ok += view(after) in found
    return ok, n


def raffle(rows):
    """The year-end raffle: what the drawn prize, which is also the branch it is served on, pays."""
    ok = n = 0
    prizes = {item: effects for item, _weight, effects in s._RAFFLE_PRIZES}
    for fam, entry, before, after, _choice, _seen in rows:
        if entry.get("event_id") == s._RAFFLE_EVENT_ID:
            ci = copy.deepcopy(before)
            E._apply_effects(ci, prizes[entry["event_contents_info"]["choice_array"][0]["select_index"]])
            n += 1
            ok += view(ci) == view(after)
    return ok, n


def own_stories():
    """Every trainee card's own stories that pay on every page (three shared kinds, nine of her own, five outings,
    her outfit's three): how many the server has an event for. Not a recording: a page whose titles are still
    Japanese left 11 trainees and 9 more outfits with none of them."""
    ok = n = 0
    for (card,) in master_data.query("SELECT id FROM card_data WHERE id<900000"):
        outfit = {1: 513}.get(card % 100, 800 + 3 * (card % 100 - 2))
        for suffix in (500, 510, 511, 516, 517, 518, 519, 520, 523, 702, 703, 704, 705, 706, 719, outfit, outfit + 1, outfit + 2):
            sid = 500000000 + card // 100 * 1000 + suffix
            if E.event_title(sid):
                n += 1
                ok += bool(E.resolve(sid, E.event_title(sid), card))
    return ok, n


# Race fatigue and the condition events are paid by their own rules, not by event data.
RULE_PAID = {7001, 7002, 7003, 7004, 7051}
# Floors in percent: what the server reproduces today. Raise them with every fix. The trainee random miss is
# 501041524 on branch 2, an outcome its page does not list (one recording).
# The goddess card's random stories (809040001-809042002) have no reward data yet; what else is left are guest cards whose
# page lists other amounts (830137001 among them), 830067003's Pure Passion and 830137002, whose SP takes Byerley's
# level (4 x 1 SP).
FLOOR = {"support chain": 99, "support chain, goddess card 30137": 93, "support random": 97,
         "support random, goddess card 30137": 0, "trainee new year and camp": 100, "trainee outing": 97,
         "trainee own story": 99, "trainee random": 99.8, "trainee story that may give Slacker or Migraine": 100}

if __name__ == "__main__":
    rows = list(resolutions())
    ok, known, n = rewards(rows)
    for kind in sorted(n):
        check(f"rewards: {kind}", ok[kind], n[kind], FLOOR[kind])
    # 28 newer Global cards have a Japanese-titled page: their chain steps pair with the master stories by id order.
    check("the server has the event of a real support chain story", known["support chain"], n["support chain"])
    check("the preview of an event's choices", *previews(rows))
    ok, n = conditions(rows)
    check("trainee story with a listed condition: it comes with branch 2 only", ok["grant"], n["grant"])
    check("... and its preview lists both outcomes of each choice", ok["preview"], n["preview"])
    ok, n = unique_level(rows)
    for kind in sorted(n):
        check(f"unique skill level story: {kind}", ok[kind], n[kind])
    ok, n = hints(rows)
    check("event hint for a skill not learned yet: its level", ok["new"], n["new"], 99)
    check("event hint for a skill already learned (itself or its gold version): none", ok["learned"], n["learned"])
    check("choice with several outcomes: the branch played is the one paid", *branches(rows), 96)
    check("support event with Charming: the card's bond gains two more", *charming(rows))
    ok, n = story_only(rows)
    check("a story the server has no reward for pays nothing", ok["nothing"], n["nothing"])
    check("leaving summer camp pays +5 to three stats", ok["camp"], n["camp"])
    # the misses: the one career with ten G1 wins got the middle arm of 501031117 (which wins count is not known), and
    # one reply to 501041316 also carries the Director's bond of the race itself
    check("secret story behind a race: scaled by the deck's race bonus", *secret_stories(rows), 89)
    check("Night Owl and Skin Troubles stories: energy and mood they cost", *condition_stories(rows))
    check("year-end raffle: what the drawn prize pays", *raffle(rows))
    # the one left is 106601's 'Frozen Out': no page and no recording says which stat it takes
    check("a trainee card's own stories have an event", *own_stories(), 99.9)
    done()
