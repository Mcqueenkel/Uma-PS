"""Grand Masters (scenario 5) against the real server's recordings: the special races' fields, the
bonus line, the fragment offers, the facility levels and the race numbers."""
from common import *
import collections as C, copy, math, random
from app import event_engine as E
from app.handlers import pal_cards
from app.scenarios.venus import formula, impl, master as M, producers

GROUP = {p: g for g in (50001, 50002, 50003, 50004) for p, _ground, _distance in M.group_programs(g)}
NPC = {r["id"]: dict(r) for r in master_data.query("SELECT * FROM single_mode_npc")}


# ------------------------------------------------- the special races' fields --
def fields():
    """(chara_info, race_start_info) of every recorded special race, once per career and program."""
    seen = set()
    for pattern in ("venus_race_entry*", "venus_race_start*", "race_entry*", "race_start*"):
        for _ts, d in replies(f"single_mode_venus/{pattern}.jsonl", '"race_horse_data"'):
            ci = d.get("chara_info") or {}
            info = (d.get("venus_data_set") or {}).get("race_start_info") or d.get("race_start_info") or {}
            key = (ci.get("card_id"), ci.get("start_time"), ci.get("single_mode_chara_id"), info.get("program_id"))
            if info.get("program_id") in GROUP and info.get("race_horse_data") and key not in seen:
                seen.add(key)
                yield ci, info


def kinds(runners):
    """What a field is made of: rival and boss rows, named runners, mobs, card ids, GUR's plain dress."""
    named = [h for h in runners if not h.get("mob_id")]
    return (sorted(h["single_mode_chara_id"] for h in named if h["chara_id"] >= 2000), len(named), len(runners),
            {repr(h["card_id"]) for h in named}, {h["race_dress_id"] == 1 for h in named})


ok, n, pool = C.Counter(), C.Counter(), C.Counter()
stable = 0
for ci, info in fields():
    program, group = info["program_id"], GROUP[info["program_id"]]
    real = [h for h in info["race_horse_data"] if not h.get("viewer_id")]
    full = {"venus": {}}
    ours = impl.race_field(full, ci, program, len(real))
    stable += [o["single_mode_chara_id"] for o in ours] == [
        o["single_mode_chara_id"] for o in impl.race_field(full, ci, program, len(real))]
    n["field"] += 1
    ok["field"] += kinds(real) == kinds(ours)
    base, width = impl.FIELD_FACTOR[group]
    for h in real:
        row = NPC[h["single_mode_chara_id"]]
        n["stat"] += 1
        ok["stat"] += all(math.ceil(row[k] * b - 1e-9) <= h[k] <= math.ceil(row[k] * (b + width))
                          for k, b in zip(("speed", "stamina", "pow", "guts", "wiz"), base))
        style = {i: row["proper_running_style_" + x] for i, x in enumerate(("nige", "senko", "sashi", "oikomi"), 1)}
        ok["style"] += style[h["running_style"]] == max(style.values())
        lost = len(s._npc_skills(row)) - len(h["skill_array"])
        ok["skills"] += (lost in (1, 2, 3) or not h["skill_array"]) if group == 50001 else lost == 0
    rows = {r["id"] for r in impl.named_pool(group, program, ci)}
    for h in real:
        if not h["mob_id"] and h["chara_id"] < 2000:
            n["pool"] += 1
            ok["pool"] += h["single_mode_chara_id"] in rows
check("special races: rivals, bosses, named and mob counts, card id, dress", ok["field"], n["field"])
check("special races: the same career gets the same field", stable, n["field"])
check("special races: every runner's five stats are its row x the factor", ok["stat"], n["stat"])
check("special races: running style is the row's best", ok["style"], n["stat"])
check("special races: GUR takes 1-3 skills, the others none", ok["skills"], n["stat"])
check("special races: a named runner comes from our pool", ok["pool"], n["pool"])


# ------------------------------------------ offers, facility levels, race numbers --
def careers():
    """Every recorded career as its replies in order: (endpoint, the request of an exec_command or a
    check_event or {}, data)."""
    asked, got = {}, {}
    for ep in ("exec_command", "check_event", "load", "gain_skills", "spirit_use", "race_entry", "race_end",
               "race_out", "venus_race_end", "venus_race_out", "continue"):
        for path in sorted(glob.glob(str(LIB / f"single_mode_venus/{ep}*.jsonl"))):
            for line in open(path, encoding="utf-8", errors="ignore"):
                if '"REQ"' in line[:200] and ep not in ("exec_command", "check_event"):
                    continue
                try:
                    p = json.loads(line)
                except ValueError:
                    continue
                d = p.get("data") or {}
                if p.get("direction") == "REQ":
                    asked[p.get("req_id")] = d.get("payload") or d
                    continue
                d = d.get("data")
                if not isinstance(d, dict):
                    continue
                d = {**(d.get("single_mode_load_common") or {}), **{k: v for k, v in d.items() if v is not None}}
                ci = d.get("chara_info") or {}
                if ci.get("start_time") and isinstance(d.get("venus_data_set"), dict):
                    key = (ci["card_id"], ci["start_time"], ci["single_mode_chara_id"])
                    got.setdefault(key, {})[p["ts"], str(p.get("req_id")), ep] = d
    for replies_ in got.values():
        yield [(ep, asked.get(rid) or {} if ep in ("exec_command", "check_event") else {}, d)
               for (_ts, rid, ep), d in sorted(replies_.items())]


def bonus_rows(d):
    """(real, ours) of every value of the scenario's bonus line on one training screen."""
    ci, venus = d["chara_info"], d["venus_data_set"]
    if 30112 in [c["support_card_id"] for c in ci["support_card_array"]]:
        return                              # Twin Turbo's stack count is not on the wire
    st, turn = impl.state({}), ci["turn"]
    st["slots"] = {str(x["spirit_num"]): [x["spirit_id"], x["effect_group_id"]] for x in venus.get("spirit_info_array") or ()}
    st["levels"].update({str(x["chara_id"]): x["venus_level"] for x in venus.get("venus_chara_info_array") or ()})
    for x in venus.get("venus_spirit_active_effect_info_array") or ():
        st["active"] = {"chara_id": x["chara_id"], "group": x["effect_group_id"], "turn": turn}
    bonus = {c["command_id"]: {p["target_type"]: p["value"] for p in c.get("params_inc_dec_info_array") or ()}
             for c in venus["command_info_array"]}
    impl.refresh_preview({"venus": st}, ci, d["home_info"], s._deck_support_card_levels(ci))
    ours = {c["command_id"]: {p["target_type"]: p["value"] for p in c["params_inc_dec_info_array"]}
            for c in impl.command_info_array(st, ci, d["home_info"], turn)}
    for c in d["home_info"]["command_info_array"]:
        if c["command_type"] == 1 and c["is_enable"]:
            a, b = bonus[c["command_id"]], ours[c["command_id"]]
            for k in {*a, *b}:
                yield a.get(k, 0), b.get(k, 0)


def base_id(command):
    return formula.SUMMER_TO_BASE.get(int(command), int(command))


def fragments(d):
    return {x["spirit_num"]: x["spirit_id"] for x in d["venus_data_set"].get("spirit_info_array") or ()
            if x["spirit_num"] in M.FRAGMENT_SLOTS}


def level_rows(career):
    """(real level, ours) of the five facilities on every training of a career recorded whole: the
    points are replayed with the server's own numbers, from the replies before that training."""
    execs = [q for ep, q, _d in career if ep == "exec_command" and q]
    if len(execs) < 20 or execs[0]["current_turn"] > 2:
        return
    st, table, raced, offers = impl.state({}), {}, set(), {}
    points = st["level_points"]

    def gain(slots, now):
        for slot in slots:
            fac = M.TYPE_FACILITY.get(M.type_of(now[slot]))
            if fac:
                points[str(fac)] += impl.POINTS_FRAGMENT

    for ep, q, d in career:
        now = fragments(d)
        if table and any(now.get(k) != v for k, v in table.items()):
            if len(table) < 8:
                return                      # a reply is missing
            table = {}
        new = [k for k in sorted(now) if k not in table]
        turn, mine = q.get("current_turn", 0), 0
        row = offers.get((turn, base_id(q["command_id"]))) if q.get("command_type") == 1 else None
        won = (d.get("command_result") or {}).get("result_state") == 2
        if row and won:
            mine = min(len(new), 1 + row["is_boost"])
        elif q.get("command_type") == 1 and won and new:
            return                          # the screen she trained from is missing
        table = now
        gain(new[:len(new) - mine], now)
        for race in d["venus_data_set"].get("venus_race_history_array") or ():
            if race["turn"] not in raced:
                raced.add(race["turn"])
                for k in points:
                    points[k] += impl.POINTS_RACE_WIN if race["result_rank"] == 1 else impl.POINTS_RACE_LOSS
        if ep == "exec_command" and turn and turn not in impl.SUMMER_TURNS:
            for x in d["chara_info"].get("training_level_info_array") or ():
                if str(x["command_id"]) in points:
                    yield x["level"], min(impl.MAX_LEVEL, 1 + points[str(x["command_id"])] // impl.POINTS_PER_LEVEL)
        gain(new[len(new) - mine:], now)
        if q.get("command_type") == 1 and won and turn not in impl.SUMMER_TURNS:
            points[str(base_id(q["command_id"]))] += impl.POINTS_TRAINING
        for x in d["venus_data_set"].get("venus_chara_command_info_array") or ():
            if x["command_type"] == 1:
                offers[d["chara_info"]["turn"], base_id(x["command_id"])] = x


ok, n = C.Counter(), C.Counter()
favoured = expected = plain = 0
for career in careers():
    seen, retries = set(), 0
    for real, ours in level_rows(career):
        n["level"] += 1
        ok["level"] += real == ours
    for ep, _q, d in career:
        ci, venus = d["chara_info"], d["venus_data_set"]
        turn, rows = ci["turn"], venus.get("venus_chara_command_info_array") or []
        home = (d.get("home_info") or {}).get("command_info_array")
        retries += ep == "continue"
        if ep == "venus_race_end" and isinstance(d.get("race_history"), list):
            n["race"] += 1
            ok["race"] += venus["venus_race_history_array"][-1]["race_num"] == len(d["race_history"]) + 1 + retries
        if not home:
            continue
        for real, ours in bonus_rows(d):
            n["bonus"] += 1
            ok["bonus"] += real == ours
        if turn < impl.FIRST_OFFER_TURN:
            n["early"] += 1
            ok["early"] += venus["venus_chara_info_array"] == impl.data_set({}, ci, d["home_info"])["venus_chara_info_array"]
        if not (rows or turn == M.FINAL_TURN):
            continue
        st = impl.state({})
        st["slots"] = {str(k): [v, 0] for k, v in fragments(d).items()}
        st["offers"] = {"turn": turn, "rows": [] if impl.offers_blocked(st, turn) else [
            [c, i, 0, 1] for c, i in [(1, b) for b in (101, 102, 103, 105, 106)] + [(3, 0), (4, 401), (7, 701)]]}
        ours = impl.command_info_rows(st, turn, {"command_info_array": home})
        n["rows"] += 1
        ok["rows"] += sorted((x["command_type"], x["command_id"]) for x in rows) == [
            (x["command_type"], x["command_id"]) for x in ours]
        n["boost"] += len(rows)
        ok["boost"] += sum(not x["is_boost"] or any(o["is_boost"] for o in ours) for x in rows)
        if turn in seen:
            continue
        seen.add(turn)
        all_friend = any(x["chara_id"] == M.BYERLEY for x in venus.get("venus_spirit_active_effect_info_array") or ())
        partners = {c["command_id"]: c.get("training_partner_array") or () for c in home}
        for x in rows:
            fav = impl.FAVOURED_TYPES.get(base_id(x["command_id"])) if x["command_type"] == 1 else None
            if not fav:
                continue
            hit = M.type_of(x["spirit_id"]) in fav
            if formula.is_friendship_training(ci, x["command_id"], partners[x["command_id"]], all_friend):
                n["friend"] += 1
                ok["friend"] += hit
            else:
                plain += 1
                favoured += hit
                w = impl.FAVOURED_WEIGHT * len(fav)
                expected += w / (w + 6 - len(fav))
check("bonus line: fragments, goddess levels and the energy given back", ok["bonus"], n["bonus"])
check("goddess levels: an empty list before turn 3", ok["early"], n["early"])
check("offers: one row per enabled command, under its own id, none on turn 78", ok["rows"], n["rows"])
check("offers: no x2 with seven fragments held", ok["boost"], n["boost"])
check("offers: a friendship training offers a type of its facility", ok["friend"], n["friend"], 99)
check(f"offers: other trainings do {100 * favoured / plain:.1f}%, by our weight {100 * expected / plain:.1f}%, within 1 point",
      int(abs(favoured - expected) < plain / 100), 1)
check("facility levels: whole careers replayed with our points", ok["level"], n["level"], 99.9)
check("special races: race_num counts the career's races, retries included", ok["race"], n["race"])


# ------------------------------------------------ what a support card's event pays --
PAID = ("speed", "stamina", "power", "guts", "wiz", "skill_point", "vital", "max_vital", "motivation")
OTHER_CODE = {830137003, 830137030, 830137031}      # the goddess card's training story and the two finales


def event_rows(career):
    """(the goddess card's own story?, agrees?) of every support-card story a recorded career answered:
    the five stats, SP, energy and mood of the reply after it against the server's own apply_choice on
    the reply before, at the goddesses' levels of that moment (16 seeds for what a story leaves open)."""
    prev = None
    for ep, q, d in career:
        ev = ((prev or {}).get("unchecked_event_array") or [{}])[0]
        sid, card = ev.get("story_id") or 0, (ev.get("event_contents_info") or {}).get("support_card_id") or 0
        if ep == "check_event" and card and ev.get("event_id") == q.get("event_id") and sid not in OTHER_CODE \
                and sid // 1000 == 800000 + card:
            event = E.event_by_story_id(card, sid)[1] or E.resolve(sid, E.event_title(sid))
            st = impl.state({})
            st["levels"].update({str(x["chara_id"]): x["venus_level"]
                                 for x in prev["venus_data_set"].get("venus_chara_info_array") or ()})
            ours = set()
            for seed in range(16 if event else 0):
                random.seed(seed)
                ci = copy.deepcopy(prev["chara_info"])
                E.apply_choice(ci, event, q.get("choice_number") or 0, E.source_default_chara("support", card),
                               card, {"venus": copy.deepcopy(st)})
                ours.add(tuple(ci.get(k) or 0 for k in PAID))
            yield card == M.LINK_CARD, tuple(d["chara_info"].get(k) or 0 for k in PAID) in ours
        prev = d


for career in careers():
    for own, same in event_rows(career):
        n["own" if own else "deck"] += 1
        ok["own" if own else "deck"] += same
# Before: 9 of the goddess card's stories (the kit named the Japanese site's event ids) and 63 of the
# others (no level passive). Left of the goddess card: 4 x 1 SP of "Goddess See, Goddess Do" at a Byerley
# level. Left of the others: two of the 22 stories of cards that were not in the deck: 20048's (its second
# choice cost no energy, the page says -10) and 30081's (the page says speed and power +6, real power +5).
# Seven of those 22 pay the level passive on the base amounts, so a guest without it fails here.
check("support events: the goddess card's own stories pay the real numbers", ok["own"], n["own"], 90)
check("support events: the other cards' pay them with Byerley's level", ok["deck"], n["deck"], 97)


# ------------------------------------------- the goddess card's own training story --
def card_story_rows(career):
    """(first meeting / passion / plain, another event that turn?, her training story played that turn?) of
    every successful training with the goddess card in a career recorded from its start."""
    story = 800000000 + M.LINK_CARD * 1000 + 3
    if career[0][2]["chara_info"]["turn"] > 2:
        return
    prev = row = met = None
    for ep, q, d in career:
        events = {e["story_id"] for e in d.get("unchecked_event_array") or ()}
        if ep == "exec_command":
            if row:
                yield tuple(row)
            ci, row = (prev or d)["chara_info"], None
            board = {c["command_id"]: c.get("training_partner_array") or () for c in
                     ((prev or {}).get("home_info") or {}).get("command_info_array") or () if c["command_type"] == 1}
            pos = next((c["position"] for c in ci["support_card_array"] if c["support_card_id"] == M.LINK_CARD), 0)
            if q.get("command_type") == 1 and pos in board.get(q.get("command_id"), ()) and ci["turn"] == q["current_turn"] \
                    and (d.get("command_result") or {}).get("result_state") == 2:
                bond = next(x["evaluation"] for x in ci["evaluation_info_array"] if x["target_id"] == pos)
                first = not met and bond < 30      # a higher bond: a reply is missing, she was met before
                row = ["first" if first else "passion" if M.PURE_PASSION in ci["chara_effect_id_array"] else "plain",
                       False, False]
                met = True
        if row:
            row[1] |= bool(events - {story})
            row[2] |= story in events
        prev = d
    if row:
        yield tuple(row)


for career in careers():
    for kind, other, played in card_story_rows(career):
        if kind == "first":
            n["first"] += 1
            ok["first"] += not played
        elif kind == "passion" and not other:
            n["passion"] += 1
            ok["passion"] += played
        elif kind == "plain":
            n["plain"] += 1
            ok["plain"] += played
check("goddess card: no training story on the first meeting", ok["first"], n["first"])
check("goddess card: under Pure Passion her training story always plays", ok["passion"], n["passion"])
check(f"goddess card: otherwise {100 * ok['plain'] / n['plain']:.0f}% of trainings, ours "
      f"{100 * producers.CARD_TRAINING_CHANCE:.0f}%, within 8 points",
      int(abs(ok["plain"] / n["plain"] - producers.CARD_TRAINING_CHANCE) < 0.08), 1)


def passion_windows(career):
    """How many turns Pure Passion lasted per grant: the commands given with it up, one less for the unlock's
    own grant (her unlock story opens a turn, the other two grants close one)."""
    up, unlock, prev = {}, None, None
    for ep, q, d in career:
        if prev and ep in ("exec_command", "race_entry"):
            up.setdefault(prev["chara_info"]["turn"], M.PURE_PASSION in (prev["chara_info"].get("chara_effect_id_array") or ()))
        if any(e["story_id"] == 800000000 + M.LINK_CARD * 1000 + 2 for e in d.get("unchecked_event_array") or ()):
            unlock = d["chara_info"]["turn"]
        prev = d
    start = None
    for t in sorted(up):
        if up[t] and up.get(t - 1) is False:
            start = t
        if start and up.get(t + 1) is None and t + 1 in range(start, max(up)):
            start = None                      # a missing reply
        if start and up[t] and up.get(t + 1) is False:
            yield t - start + 1 - (start == unlock)
            start = None


lasted = C.Counter(x for career in careers() for x in passion_windows(career))
real, ours = (sum(k * v for k, v in w.items()) / sum(w.values()) for w in
              (lasted, pal_cards.group_kit(M.LINK_CARD)["passion_weights"]))
check(f"goddess card: Pure Passion lasts 2-5 turns ({sum(lasted.values())} windows)", sum(lasted[k] for k in (2, 3, 4, 5)), sum(lasted.values()), 95)
check(f"goddess card: Pure Passion lasts {real:.1f} turns on average, ours {ours:.1f}, within 0.4", int(abs(real - ours) < 0.4), 1)


# ------------------------------------------------- Godolphin's wisdom: the hint payout --
def godolphin_rows(career):
    """(real, ours) of what the wisdom's training story paid, as {stat or "sp": gain}: ours is the server's
    own event for the partners of the screen she trained from, 20 times over for the part it rolls."""
    names = {"speed": "speed", "stamina": "stamina", "power": "power", "guts": "guts", "wiz": "wiz", "skill_points": "sp"}
    board = prev = None
    for ep, q, d in career:
        if ep == "exec_command" and q.get("command_type") == 1 and prev and prev.get("home_info"):
            board = next(((prev["chara_info"], c["command_id"], c.get("training_partner_array") or ())
                          for c in prev["home_info"]["command_info_array"] if c["command_id"] == q["command_id"]), None)
        elif ep == "check_event" and q.get("event_id") == producers.GODOLPHIN[0] and board and prev:
            ci, command, partners = board
            ours = C.Counter()
            for k in range(20):
                event = producers.godolphin_event({}, ci, command, partners, ci["turn"] + 100 * k)
                for e in event.choices[0].effects if event else ():
                    if e["type"] in names:
                        ours[names[e["type"]]] += int(e["value"]) / 20
            real = {k: d["chara_info"][c] - prev["chara_info"][c] for k, c in
                    (*((k, k) for k in ("speed", "stamina", "power", "guts", "wiz")), ("sp", "skill_point"))}
            yield {k: v for k, v in real.items() if v > 0}, ours
        prev = d


paid = [0, 0, 0]
for career in careers():
    for real, ours in godolphin_rows(career):
        n["godolphin"] += 1
        ok["godolphin"] += set(real) == set(ours)
        if "wiz" not in real:               # a wit card's own SP line gets the same random extra as a stat line
            n["godolphin sp"] += 1
            ok["godolphin sp"] += real["sp"] == ours["sp"]
        for k in set(real) & set(ours) - {"sp"}:
            paid = [paid[0] + 1, paid[1] + real[k], paid[2] + ours[k]]
check("Godolphin's wisdom: the stats of the cards that stood there", ok["godolphin"], n["godolphin"])
check("Godolphin's wisdom: SP +20 for each of them", ok["godolphin sp"], n["godolphin sp"])
check(f"Godolphin's wisdom: a stat line pays {paid[1] / paid[0]:.1f}, ours {paid[2] / paid[0]:.1f}, within 1.5",
      int(abs(paid[1] - paid[2]) < 1.5 * paid[0]), 1)

# Rules no replay above touches.
def race_button(scenario, turn):
    """Our race button on a turn, for the last recorded trainee."""
    rows = s._build_training_command_info({**ci, "scenario_id": scenario, "turn": turn}, None, {}, turn=turn)
    return next(c["is_enable"] for c in rows if c["command_id"] == 401)


state = {"venus": {"points": {"101": 24}}}      # a save from before: 12 points a level, now 30
rules = [impl.state(state)["level_points"]["101"] == 60,
         len(producers.levelup_events(state, 41)) == 2, producers.levelup_events(state, 40) == [],   # none in camp
         race_button(5, 71) == 1, race_button(5, 73) == 0, race_button(1, 75) == 0, race_button(6, 75) == 1]
check("one-line rules", sum(rules), len(rules))

done()
