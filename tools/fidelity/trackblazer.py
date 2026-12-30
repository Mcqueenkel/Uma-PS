"""Career 4 Trackblazer: its own rules against the single_mode_free recordings (226 careers, all turf-long)."""
from common import *
import collections as C, functools, random
from app import career_events as CE, scenarios
from app.handlers import conditions, race_fatigue
from app.scenarios.trackblazer import impl as tb, producers as beats, shop

SC = scenarios.get(4)
STATS = tb.STATS
random.seed(4)                    # career_salt: the same careers on every run


def load():
    """[(career, endpoint, reply, the request it answers)] in time order."""
    rows = []
    for path in glob.glob(str(LIB / "single_mode_free/*.jsonl")):
        ep = Path(path).name.split(".")[0]
        for line in open(path, encoding="utf-8", errors="ignore"):
            try:
                p = json.loads(line)
            except ValueError:
                continue
            d = p.get("data") or {}
            if p["direction"] == "REQ":
                q = d.get("payload") or d
                rows.append((p["ts"], q.get("viewer_id"), ep, None, q))
            elif isinstance(d.get("data"), dict):
                rows.append((p["ts"], (d.get("data_headers") or {}).get("viewer_id"), ep, d["data"], None))
    rows.sort(key=lambda r: r[0])
    out, ask, career = [], {}, {}
    for _ts, who, ep, d, q in rows:      # `ask` pairs a reply with the request it answers
        if q is not None:
            ask[who, ep] = q
            continue
        ci = d.get("chara_info")
        if ci:
            career[who] = (who, ci["card_id"], ci["start_time"])
        out.append((career.get(who), ep, d, ask.pop((who, ep), {})))
    return out


def by_career(rows):
    out = C.defaultdict(list)
    for career, ep, d, q in rows:
        if career:
            out[career].append((ep, d, q))
    return out


def full(d, **more):
    """A career state holding what this real reply shows, enough for the scenario's hooks."""
    st = {tb.STATE_KEY: {"effects": d["free_data_set"].get("item_effect_array") or [], **more},
          s.STATE_KEY: {"data": {"chara_info": d["chara_info"], "home_info": d.get("home_info") or {}}}}
    return st


def item_share():
    """home_info holds the plain numbers, the overlay an item's own share, and the training pays both once."""
    ok = n = ids = m = 0
    for _c, _ep, d, _q in ROWS:
        f, cmds = d.get("free_data_set"), (d.get("home_info") or {}).get("command_info_array")
        if not f or not cmds or "chara_info" not in d:
            continue
        got, _ = SC.command_info(full(d), {**d["chara_info"], "scenario_id": 0}, cmds)
        m, ids = m + 1, ids + ([c["command_id"] for c in got] == [c["command_id"] for c in f["command_info_array"]])
        real = {c["command_id"]: c["params_inc_dec_info_array"] for c in f["command_info_array"]}
        if any(real.values()):
            n += len(real)
            ok += sum(real.get(c["command_id"]) == c["params_inc_dec_info_array"] for c in got)
    check("overlay: same facilities as the screen (601-605 at camp)", ids, m)
    check("overlay: the item's share of every number", ok, n)
    ok = n = 0
    for rows in CAREERS.values():
        for (_e, was, _q), (ep, now, q) in zip(rows, rows[1:]):
            if ep != "exec_command" or q.get("command_type") != 1 or "home_info" not in was or \
                    not was["free_data_set"].get("item_effect_array") or was["chara_info"]["turn"] != q["current_turn"]:
                continue
            st, ci = full(was), {**was["chara_info"]}
            shown = s._preview_gains_for(st[s.STATE_KEY], q["command_id"])
            s._apply_preview_gains(ci, s._merge_preview_params(shown, SC.training_award_bonus(st, ci, q["command_id"])), {})
            keys, after = (*STATS, "skill_point", "vital"), now["chara_info"]
            if now["command_result"]["result_state"] == 1:
                continue        # a failed training
            n, ok = n + 1, ok + all(ci[k] == after[k] for k in keys)
    check("training: pays the plain number plus the item's share, once", ok, n, 99)


def rival_turns():
    """{(career, turn): (chara_info, race programs, {flagged program: rival})}, one sample per career turn 14-78."""
    out = {}
    for career, _ep, d, _q in ROWS:
        rc, ci, f = d.get("race_condition_array"), d.get("chara_info"), d.get("free_data_set")
        if rc and ci and f and ci["turn"] >= 14:
            out[career, ci["turn"]] = (ci, [x["program_id"] for x in rc],
                                       {x["program_id"]: x["chara_id"] for x in f["rival_race_info_array"] or []})
    return out


def eligible(ci, program):
    c = tb._program_course(program)
    return tb.grade_of(program) in tb._GRADED and min(
        ci["proper_ground_turf" if c["ground"] == 1 else "proper_ground_dirt"], ci[tb.distance_field(c["distance"])]) >= 5


def write_rivals():
    """server/data/trackblazer_rivals.json: per race and turn, how often it could be flagged and which rival it drew."""
    races = {}
    for (_c, turn), (ci, programs, flagged) in rival_turns().items():
        for p in programs if turn <= 72 else ():
            if eligible(ci, p):
                r = races.setdefault((p, turn), {"n": 0, "charas": C.Counter()})
                r["n"] += 1
                r["charas"].update([flagged[p]] if p in flagged else [])
    if not races:
        return "no recordings found: nothing written"
    lines = [f' "{p},{t}": ' + json.dumps({"n": r["n"], "charas": {str(k): v for k, v in sorted(r["charas"].items())}})
             for (p, t), r in sorted(races.items(), key=lambda x: (x[0][1], x[0][0]))]
    tb._RIVALS_PATH.write_text('{"note": "real Rival Races, program,turn: careers that could be flagged, rivals drawn '
                               '(tools/fidelity/trackblazer.py --write-rivals)", "races": {\n'
                               + ",\n".join(lines) + "\n}}\n", encoding="utf-8")


def rival_races():
    """Which races of the turn are Rival Races, against whom, and the rival running in them."""
    real, ours, n = C.Counter(), C.Counter(), C.Counter()
    pools, seen, same, twice, late, turns = C.defaultdict(set), 0, 0, 0, 0, rival_turns()
    was = tb._turn_race_programs
    for (career, turn), (ci, programs, flagged) in turns.items():
        tb._turn_race_programs = lambda *_a: programs
        got = {x["program_id"]: x["chara_id"] for x in tb.rival_for_turn({}, ci, turn)}
        twice += len(set(got.values())) < len(got) or ci["card_id"] // 100 in got.values()
        late += turn > 72 and bool(got)
        for p in programs if turn <= 72 else ():
            if eligible(ci, p):
                g = tb.grade_of(p)
                n[g], real[g], ours[g] = n[g] + 1, real[g] + (p in flagged), ours[g] + (p in got)
                pools[p, turn].add(flagged.get(p))
        for p, chara in got.items():
            seen, same = seen + 1, same + (chara in pools[p, turn] or (p, turn, chara) in REAL_RIVALS)
    tb._turn_race_programs = was
    for g, name in ((100, "G1"), (200, "G2"), (300, "G3")):     # agreement = 100% less the gap between the two rates
        check(f"rival races: how often a {name} is flagged ({100 * real[g] / n[g]:.1f}% real)",
              n[g] - abs(real[g] - ours[g]), n[g], 97)
    check("rival races: the rival comes from the race's own pool", same, seen)
    check("rival races: distinct, never the trainee, none in the Climax", len(turns) - twice - late, len(turns))
    # the same turn through the server's own race list: a debut won in the race history must open the graded races
    played = found = 0
    for (career, turn), (ci, programs, flagged) in turns.items():
        if turn <= 72 and any(eligible(ci, p) and tb.grade_of(p) == 100 for p in programs):
            st = {s.STATE_KEY: {"data": {"race_history": [{"turn": 12, "program_id": p, "result_rank": 1} for p in s._debut_program_ids()]}}}
            played, found = played + 1, found + bool(tb.rival_for_turn(st, ci, turn))
    check("rival races: a turn with an open G1 has one in play too", found, played, 99)
    keys = (("speed", "speed"), ("stamina", "stamina"), ("pow", "pow"), ("guts", "guts"), ("wiz", "wiz"))

    def runs(horses, chara, turn):
        """The rival runs, at the year's multiple of the factor the other named runners show."""
        share = lambda h: [h.get(k, h.get("power")) / tb.master_data.query_one(
            "SELECT * FROM single_mode_npc WHERE id=?", (h["chara_id"] * 10,))[c] for k, c in keys]
        named = [h for h in horses if h["chara_id"] > 1 and not h.get("mob_id")]
        rival, rest = [h for h in named if h["chara_id"] == chara], [share(h) for h in named if h["chara_id"] != chara]
        if len(rival) != 1 or not rest:
            return bool(rival)
        year = tb.RIVAL_FACTOR[(turn - 1) // 24]
        return all(max(r[i] for r in rest) - .056 <= x / year <= min(r[i] for r in rest) + .056
                   for i, x in enumerate(share(rival[0])))

    ok = mine = m = none = fields = 0
    for _c, _ep, d, _q in ROWS:
        rsi, f, ci = d.get("race_start_info"), d.get("free_data_set"), d.get("chara_info")
        if rsi and f and ci:
            fields, none = fields + 1, none + (not s._scripted_rivals(ci, rsi["program_id"], 18))
        chara = f and rsi and ci and {x["program_id"]: x["chara_id"] for x in f["rival_race_info_array"] or []}.get(rsi["program_id"])
        if not chara:
            continue
        horses = [h for h in rsi["race_horse_data"] if h["card_id"] != ci["card_id"]]
        m, ok = m + 1, ok + runs(horses, chara, ci["turn"])
        st = full(d, rival={"turn": ci["turn"], "array": f["rival_race_info_array"]})
        field = tb.race_field(st, ci, rsi["program_id"], len(horses))
        for h in field:         # a filler's chara is on her entry only once the wire is built
            h.setdefault("chara_id", h["single_mode_chara_id"])
        mine += len(field) == len(horses) and runs(field, chara, ci["turn"])
    check("rival races: she runs, base row x race factor x year (real)", ok, m, 99.5)
    check("rival races: she runs, base row x race factor x year (ours)", mine, m, 99.5)
    check("race fields: master's scripted rivals stay out", none, fields)


def gains(a, b):
    """({stat: change}, [(hint group, rarity, levels)]) between two chara_info."""
    tips = lambda ci: C.Counter({(x["group_id"], x["rarity"]): x["level"] for x in ci["skill_tips_array"] or []})
    return ({k: b[k] - a[k] for k in (*STATS, "skill_point", "vital", "motivation") if b[k] != a[k]},
            [(*k, n) for k, n in (tips(b) - tips(a)).items()])


def rival_win():
    """203025 "Rival Bested!" pays, when it is resolved, one hint of the race's distance or style, or +5 to two stats."""
    n = shape = hint = hints = pool = ours = mine = 0
    for rows in CAREERS.values():
        races = {h["turn"]: h for _e, d, _q in rows for h in d.get("race_history") or []}
        for (ep, was, _q), (_e, now, _q2) in zip(rows, rows[1:]):
            if ep != "check_event" or [e["event_id"] for e in was.get("unchecked_event_array") or []][:1] != [203025] or \
                    not (was.get("chara_info") and now.get("chara_info")):
                continue
            ci, race = was["chara_info"], races.get(was["chara_info"]["turn"])
            stats, tips = gains(ci, now["chara_info"])
            n, hint = n + 1, hint + bool(tips)
            shape += ([t[1:] for t in tips] == [(1, 1)] and not stats) or (not tips and list(stats.values()) == [5, 5])
            if tips and race:
                hints += 1
                pool += tips[0][0] in {tb.master_data.skill_tip_key(i)[0]
                                       for i in tb.rival_hints(ci, race["program_id"], race["running_style"])}
            for _ in range(20 if race else 0):
                pays = tb.rival_win_reward({}, ci, ci["turn"], race["program_id"], race["running_style"])
                ours, mine = ours + 1, mine + (pays[0]["type"] == "skill_hint")
    check("rival win: one hint level or +5 to two stats, on 203025 (real)", shape, n)
    check("rival win: the real hint is in our pool", pool, hints)
    check(f"rival win: how often it is a hint ({100 * hint / n:.0f}% real)", round(100 - 100 * abs(hint / n - mine / ours), 1), 100, 95)

def post_race_sp():
    """SP of the voluntary race's result event 7005 / 7006 / 7007: the grade's base, the debut's own, Defeat's own."""
    ok, n = C.Counter(), C.Counter()
    for rows in CAREERS.values():
        end = None
        for (ep, was, _q), (e2, now, q2) in zip(rows, rows[1:]):
            if ep == "race_end":
                end = was
            ids = [e["event_id"] for e in was.get("unchecked_event_array") or []][:1]
            if not end or not ids or ids[0] not in (7005, 7006, 7007) or not (was.get("chara_info") and now.get("chara_info")):
                continue
            ci, turn = end["chara_info"], was["chara_info"]["turn"]
            race = next((h for h in end.get("race_history") or [] if h["turn"] == turn), None)
            if not race or ci["turn"] != turn or e2 != "check_event" or q2.get("event_id") != ids[0]:
                continue
            what = "debut" if tb.grade_of(race["program_id"]) == 900 else {7005: "win", 7006: "placing", 7007: "defeat"}[ids[0]]
            _stat, sp = s._post_race_amounts(ci, race["program_id"], s._placement_bucket(race["result_rank"]), full(end), race["result_rank"])
            n[what] += 1
            ok[what] += sp == now["chara_info"]["skill_point"] - was["chara_info"]["skill_point"]
    for what in n:
        check(f"result event: SP of a {what}", ok[what], n[what])


def climax():
    """The Climax field: who is in it, when it is served, how it grows, and that the legs are run against it."""
    row = functools.cache(lambda i: tb.master_data.query_one("SELECT * FROM single_mode_npc WHERE id=?", (i,)))

    def grown(ci, npcs):
        base = (1.8, 2.05, 2.2)[max(0, ci["turn"] - 73) // 2]
        return all(row(x["npc_id"])["pow" if k == "power" else k] * base <= x[k] + 1e-6
                   < row(x["npc_id"])["pow" if k == "power" else k] * (base + .05) + 1 for x in npcs for k in STATS)

    field = lambda ci, hs: {(h["chara_id"], h["speed"], h["wiz"]) for h in hs if h["card_id"] != ci["card_id"]}
    shown = lambda xs: {(x["chara_id"], x["speed"], x["wiz"]) for x in xs}
    n = served = real = mine = legs = real_run = our_run = 0
    drawn, fields, ours, run = C.Counter(), set(), set(), None
    for rows in CAREERS.values():
        # the legs' own programs stand in for the race history that picks turf / middle
        history = [r for _ep, d, _q in rows for r in (d.get("free_data_set") or {}).get("twinkle_race_npc_result_array") or []]
        st, new = {}, True
        for _ep, d, _q in rows if history else ():
            f, ci, rsi = d.get("free_data_set"), d.get("chara_info"), d.get("race_start_info")
            if not f or not ci or ci["turn"] < 72:
                continue
            st[s.STATE_KEY] = {"data": {"race_history": history}}
            tb.tick(st, ci)
            npcs = f["twinkle_race_npc_info_array"] or []
            got = tb.build_free_data_set(st, ci)["twinkle_race_npc_info_array"]
            order = lambda xs: [x["npc_id"] for x in xs] == sorted(x["npc_id"] for x in xs)
            n, served = n + 1, served + ((len(npcs), order(npcs)) == (len(got), order(got)))
            real, mine = real + grown(ci, npcs), mine + grown(ci, got)
            if npcs and new:
                new = False
                fields.add(tuple(x["npc_id"] for x in npcs))
                ours.add(tuple(x["npc_id"] for x in got))
                drawn.update(x["npc_id"] for x in npcs)
                drawn.subtract(x["npc_id"] for x in got)
            if rsi and ci["turn"] in tb.CLIMAX_TURNS:
                run = run or ci
                legs, real_run = legs + 1, real_run + (field(ci, rsi["race_horse_data"]) == shown(npcs))
                our_run += field(ci, tb.race_field(st, ci, rsi["program_id"], 15)) == shown(got)
    check("climax: 15 npcs from turn 73, in id order", served, n)
    check("climax: npc row x 1.8 / 2.05 / 2.2 per leg (real)", real, n)
    check("climax: npc row x 1.8 / 2.05 / 2.2 per leg (ours)", mine, n)
    check("climax: every career has a field of its own", len(ours), len(fields))
    far = max(drawn, key=lambda i: abs(drawn[i]))           # floor: 4 sigma between two samples of a 1-in-4 draw
    check(f"climax: npcs come as often as in the real fields (worst {far})", len(fields) - abs(drawn[far]), len(fields),
          100 - 400 * (2 * .25 * .75 / len(fields)) ** .5)
    check("climax: a leg is run by the 15 of the standings (real)", real_run, legs)
    check("climax: a leg is run by the 15 of the standings (ours)", our_run, legs)
    st, was = full({"free_data_set": {}, "chara_info": run}), s.state_store.get_state                   # one leg end to end
    s.state_store.get_state = lambda _viewer: st
    program = SC.group_race_program(st, run, 40001, 74, [])
    sim = s._simulate_career_race(run, 1, s._race_info_for_program(program)["race_instance_id"], program_id=program)
    s.state_store.get_state = was
    tb.record_climax_leg(st, run, 74, program, sim["player_finish_order"], sim["rival_finish_orders"])
    check("climax: result_rank is the finish in the race that was shown", sum(
        sim["rival_finish_orders"].get(r["npc_id"] // 1000) == r["result_rank"]
        for r in tb.state(st)["climax"]["results"][0]["race_result_array"]), 15)


def year_end():
    """The turn 24 / 48 / 72 announcement and its follow-up: the ids of the route's own set."""
    ok = n = 0
    for _c, _ep, d, _q in ROWS:
        ci, ids = d.get("chara_info"), [e["event_id"] for e in d.get("unchecked_event_array") or []]
        first, kind = next(((i, k) for i in ids[:1] for k in (203001, 203028, 203050) if 0 <= i - k < 18), (0, 0))
        if not ci or not first:
            continue
        turn = tb.OBJECTIVE_TURNS[(first - kind) % 3]
        st = {tb.STATE_KEY: {"win_points": 9999}}
        ours = [e.event_id for e in beats.trackblazer_goal_beats(CE.Ctx(
            None, st, {}, {**ci, "scenario_id": 4}, turn))]
        n, ok = n + 1, ok + (first in ours)
    check("year end: announcement and follow-up ids of the route", ok, n)


def pool_events():
    """A pool story pays what its entry in server/data/trackblazer_event_pool.json says (a hint: one level)."""
    pool, ok, n = beats._pool()["events"], 0, 0
    kind = {"wisdom": "wiz", "energy": "vital", "mood": "motivation", "skill_points": "skill_point"}
    for rows in CAREERS.values():
        for (_e, was, _q), (ep, now, q) in zip(rows, rows[1:]):
            ids = [e["event_id"] for e in was.get("unchecked_event_array") or []][:1]
            if ep != "check_event" or not ids or ids[0] not in pool or q.get("event_id") != ids[0] or \
                    not (was.get("chara_info") and now.get("chara_info")):
                continue
            a, b = was["chara_info"], now["chara_info"]
            pays = pool[ids[0]]["choices"][max(0, q["choice_number"] - 1)]
            n, ok = n + 1, ok + (set(gains(a, b)[0]) <= {kind.get(x["type"], x["type"]) for x in pays})
            for pay in pays:
                n += 1
                if pay["type"] == "skill_hint":
                    group = tb.master_data.skill_tip_key(pay["skill_id"])[0]
                    ok += [(t[0], t[2]) for t in gains(a, b)[1]] == [(group, 1)]
                else:
                    k = kind.get(pay["type"], pay["type"])
                    cap = b.get(f"max_{k}", 5 if k == "motivation" else 10 ** 9)
                    ok += b[k] == min(a[k] + int(pay["value"]), cap)
    check("pool events: every payout, and nothing else", ok, n)


def fatigue():
    """7003 / 7004: after how many races in a row, and what they take."""
    ours, n, ok = {}, 0, 0
    for streak in range(1, 6):
        ours[streak] = {(race_fatigue.FATIGUE_SUFFIX == r["suffix"], tuple(sorted(int(e["value"]) for e in r["effects"] if "value" in e)), r["skin_outbreak"])
                        for r in (race_fatigue.roll(streak, 1) for _ in range(500)) if r}
    for rows in CAREERS.values():
        raced = set()
        for (_e, was, _q), (ep, now, q) in zip(rows, rows[1:]):
            raced |= {h["turn"] for h in was.get("race_history") or []}
            ids = [e["event_id"] for e in was.get("unchecked_event_array") or []][:1]
            if ep != "check_event" or not ids or ids[0] not in (7003, 7004) or q.get("event_id") != ids[0]:
                continue
            a, b = was["chara_info"], now["chara_info"]
            streak = next(k for k in range(1, 80) if a["turn"] - k not in raced)
            skin = conditions.SKIN_OUTBREAK in set(b["chara_effect_id_array"]) - set(a["chara_effect_id_array"])
            n, ok = n + 1, ok + ((ids[0] == 7003, tuple(sorted(gains(a, b)[0].values())), skin) in ours[min(streak, 5)])
    check("race fatigue: only from the third race in a row, what it takes", ok, n)


def win_energy():
    """The bottom option of a win costs 25 two times in three (real: 85 of 132, and 132 of 192 in Grand Masters)."""
    real, n = C.Counter(), 6000
    for rows in CAREERS.values():
        for (_e, was, _q), (ep, now, q) in zip(rows, rows[1:]):
            if ep == "check_event" and (q.get("event_id"), q.get("choice_number")) == (7005, 2) and was.get("chara_info") and now.get("chara_info"):
                if was["chara_info"]["vital"] >= 25:
                    real[now["chara_info"]["vital"] - was["chara_info"]["vital"]] += 1
    bottom = s._post_race_choices({"scenario_id": 4, "card_id": 100601}, None, 1)["choices"][1]
    ours = C.Counter(s.event_engine._roll_branch(bottom["probs"], 2) for _ in range(n))
    check("result event: a win's bottom option costs 25 or 10 (real)", real[-25] + real[-10], sum(real.values()))
    check("result event: a win's bottom option costs 25 as often as real", round(100 - 100 * abs(real[-25] / sum(real.values()) - ours[1] / n), 1), 100, 92)


def offers():
    """Limited offers (limit_turn = race turn + 3): how often a race leaves some, and which."""
    real = C.defaultdict(list)
    for rows in CAREERS.values():
        races, seen, left = {}, set(), C.defaultdict(dict)
        for _ep, d, _q in rows:
            races.update({h["turn"]: h for h in d.get("race_history") or []})
            f = d.get("free_data_set")
            if f and d.get("chara_info"):
                seen |= {d["chara_info"]["turn"]} if f.get("pick_up_item_info_array") else set()
                for o in f.get("pick_up_item_info_array") or []:
                    left[o["limit_turn"]][o["shop_item_id"]] = o["item_id"]
        for t, h in races.items():
            if t <= 72 and seen & {t + 1, t + 2, t + 3}:
                kind = shop.offer_kind(h["result_rank"], tb.grade_of(h["program_id"]))
                real[kind].append([left[t + 3][i] for i in sorted(left[t + 3])])

    def fits(items, slots):
        """Whether the items come out of these slots, in their order."""
        return not items or any(items[0] in slots[i][1] and fits(items[1:], slots[i + 1:]) for i in range(len(slots)))

    check("shop: no offer after a defeat or a debut", sum(not x for x in real[None]), len(real[None]))
    for kind in ("win", "placing", "op win"):
        got, ours = real[kind], []
        for _ in range(8000):
            st = {"shop_id": 2}
            shop.maybe_add_limited_offer({tb.STATE_KEY: st}, 20, 2 if kind == "placing" else 1, 400 if kind[:2] == "op" else 100)
            ours.append([o["item_id"] for o in st.get(shop.PENDING_KEY) or []])
        check(f"shop: the offers of a {kind} come from its slots, in order", sum(fits(x, shop._OFFERS[kind][1]) for x in got), len(got))
        size = [C.Counter(map(len, x)) for x in (got, ours)]
        each = [C.Counter(i for b in x for i in b) for x in (got, ours)]
        for what, (a, b) in (("how many", size), ("which", each)):
            off = sum(abs(a[k] / sum(a.values()) - b[k] / sum(b.values())) for k in a | b) / 2
            check(f"shop: the offers of a {kind}, {what}", round(100 - 100 * off, 1), 100, 90 if kind == "op win" else 93)


def base_stock():
    """Each window's base stock against trackblazer_shop_model.json: every item as often as its slots say."""
    lineups, ok, n = {}, 0, 0
    for career, rows in CAREERS.items():
        for _ep, d, _q in rows:
            f = d.get("free_data_set") or {}
            if f.get("pick_up_item_info_array"):
                lineups.setdefault((career, f["shop_id"]), [o["item_id"] for o in f["pick_up_item_info_array"] if not o["limit_turn"]])
    for window, reset in shop.model()["resets"].items():
        seen = [x for (_c, w), x in lineups.items() if w == int(window)]
        got, want, var = C.Counter(i for x in seen for i in x), C.Counter(), C.Counter()
        for slot in reset["slots"]:
            for i, w in slot["items"].items():
                p = slot["fill_p"] * w / sum(slot["items"].values())
                want[int(i)] += p * len(seen)
                var[int(i)] += p * (1 - p) * len(seen)
        n, ok = n + len(got | want), ok + sum(abs(got[i] - want[i]) <= 3 * var[i] ** .5 for i in got | want)
    check(f"shop: base stock items as often as the model says, {len(lineups)} real windows", ok, n, 98)


def items_used():
    """multi_item_use: what each item does to the trainee, on the screen before it."""
    keys = (*STATS, "vital", "max_vital", "motivation", "skill_point", "chara_effect_id_array", "evaluation_info_array", "training_level_info_array")
    n = ok = effects = bond = bonds = 0
    for rows in CAREERS.values():
        for (_e, was, _q), (ep, now, q) in zip(rows, rows[1:]):
            used = q.get("use_item_info_array") or []
            if ep != "multi_item_use" or not used or was.get("unchecked_event_array") or not was.get("chara_info") or \
                    was["chara_info"]["turn"] != now["chara_info"]["turn"]:
                continue
            ci, career = json.loads(json.dumps(was["chara_info"])), {}
            st = full(was, items={str(i["item_id"]): 99 for i in used})
            for i in used:
                shop.use(st, ci, career, i["item_id"], ci["turn"], i["use_num"])
            same = [ci[k] == now["chara_info"][k] for k in keys]
            n, ok = n + 1, ok + all(same)
            active = [sorted((e["item_id"], e["effect_type"], e["effect_value_1"], e["effect_value_2"], e["begin_turn"], e["end_turn"]) for e in x or [])
                      for x in (tb.build_free_data_set(st, ci)["item_effect_array"], now["free_data_set"]["item_effect_array"])]
            effects += active[0] == active[1]
            if any(i["item_id"] == 3101 for i in used) and conditions.CHARMING in ci["chara_effect_id_array"]:
                bonds, bond = bonds + 1, bond + same[-2]
    check("items: the trainee after using them", ok, n, 99.9)
    check("items: what stays active, and until when", effects, n)
    check("items: the bond item under Charming", bond, bonds)


def shop_sale():
    """One sale per shop window (none / 10% / 20%), off the base stock only."""
    real, prices, n = {}, 0, 0
    for career, _ep, d, _q in ROWS:
        f = d.get("free_data_set") or {}
        if f.get("shop_id"):
            real[career, f["shop_id"]] = f["sale_value"]
            for o in f["pick_up_item_info_array"] or []:
                off = 0 if o["limit_turn"] else f["sale_value"]
                n, prices = n + 1, prices + (o["coin_num"] == o["original_coin_num"] * (100 - off) // 100)
    ours, right = C.Counter(), 0
    for _career, shop_id in real:
        opens = tb.master_data.query_one("SELECT start_turn FROM single_mode_free_shop WHERE id=?", (shop_id,))["start_turn"]
        f = tb.build_free_data_set({}, {"turn": opens, "card_id": 0})
        ours[1 < shop_id < 11, f["sale_value"]] += 1
        right += all(o["coin_num"] == o["original_coin_num"] * (100 - f["sale_value"]) // 100 for o in f["pick_up_item_info_array"])
    check("shop: the sale is off the base stock, rounded down (real)", prices, n)
    check("shop: the sale is off the base stock, rounded down (ours)", right, len(real))
    seen = C.Counter((1 < w < 11, v) for (_c, w), v in real.items())
    check("shop: windows without / at 10% / at 20% off as often as real", len(real) - sum(
        abs(seen[k] - ours[k]) for k in seen | ours) // 2, len(real), 95)


ROWS = load()
CAREERS = by_career(ROWS)
if "--write-rivals" in sys.argv:
    sys.exit(write_rivals())
REAL_RIVALS = {(p, t, c) for (_career, t), (_ci, _p, flagged) in rival_turns().items() for p, c in flagged.items()}
item_share()
rival_races()
rival_win()
post_race_sp()
climax()
year_end()
pool_events()
fatigue()
win_energy()
offers()
base_stock()
items_used()
shop_sale()
done()
