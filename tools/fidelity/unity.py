"""Unity Cup: the team layer against the recordings and the fixture career (another trainee, another deck)."""
import collections as C
import random
from common import *
from app.scenarios.unity_cup import endpoints, impl, preview

FIXTURE = ROOT / "server/fixtures/capture_06d26c"
STATS = impl.STATS


def pairs(*endpoints):
    """(career, request, reply data) of these endpoints in play order: the recordings and the fixture career."""
    def packets():
        for endpoint in endpoints:
            for path in sorted(glob.glob(str(LIB / f"single_mode_team/{endpoint}.*jsonl")), key=os.path.getmtime):
                yield from open(path, encoding="utf-8", errors="ignore")
            for path in sorted(FIXTURE.glob(f"*_single_mode_team_{endpoint}_*.json")):
                yield path.read_text(encoding="utf-8")
    asked, out = {}, []
    for line in packets():
        try:
            p = json.loads(line)
        except ValueError:
            continue
        data = p.get("data") or {}
        if p.get("direction") == "REQ":
            asked[p.get("req_id")] = data.get("payload") or data
        elif isinstance(data.get("data"), dict):
            d = data["data"]
            ci = d.get("chara_info") or {}
            out.append((float(p["ts"]), (ci.get("card_id"), ci.get("start_time")), asked.get(p.get("req_id")) or {}, d))
    return [r[1:] for r in sorted(out, key=lambda r: r[0])]


def opponents():
    """The other team in a team race: stats, name and viewer id."""
    stats = names = named = n = 0
    mood, moods = C.Counter(), C.Counter()
    for _c, _q, d in pairs("team_race_start"):
        tds, ci = d["team_data_set"], d["chara_info"]
        for race in tds.get("race_result_array") or ():
            row = impl.team_race_set(tds["opponent_info_array"][0]["team_race_set_id"])
            for h in race["race_horse_data_array"]:
                if h["team_id"] == 1 and h["chara_id"] == ci["card_id"] // 100:
                    mood[ci["motivation"], h["motivation"]] += 1
                    moods.update((ci["motivation"], endpoints._trainee_motivation(seed, 24, ci["motivation"])) for seed in range(100))
                if h["team_id"] == 2:
                    # her npc id straight from the reply: a face this build cannot draw is swapped on the offer only
                    ours = endpoints._opponent_horse({"npc_id": h["single_mode_chara_id"]}, row)
                    n += 1
                    stats += all(ours[k] == h[k] for k in ("speed", "stamina", "pow", "guts", "wiz"))
                    if isinstance(h["viewer_id"], int):      # the fixture's are redacted
                        named += 1
                        names += (ours["viewer_id"], ours["trainer_name"]) == (h["viewer_id"], h["trainer_name"])
    check("team race opponents: stats", stats, n)
    check("team race opponents: name and viewer id", names, named)
    check("the trainee's mood in a team race (overlap)", round(sum(min(v, moods[k] / 100) for k, v in mood.items())), sum(mood.values()), 95)


def boards():
    """The offers on the opponent screen: tiers, ladder moves, the elite card, every team seat for seat."""
    n = tiers = elite = casts = seats = suited = swaps = offers = 0
    for _c, q, d in pairs("opponent_list"):
        tds = d["team_data_set"]
        info, real = tds["team_info"], tds["opponent_info_array"]
        turn = q["current_turn"]
        st = {"seed": 1, "team_rank": info["team_rank"], "power": info["team_power"], "members": [],
              "extreme_bursts": sum(e["soul_event_state"] == 2 for e in tds["evaluation_info_array"]),
              "beat_elite": any(impl.team_race_set(r["team_race_set_id"])["rank"] == 8 and r["result_state"] == 1
                                for r in tds["team_race_history_array"])}
        ours = endpoints._roll_opponents(st, turn)
        moves = ("team_power", "win_up_rank", "lose_down_rank", "draw_rank")
        n += 1
        tiers += [[o[k] for k in moves] for o in ours] == [[o[k] for k in moves] for o in real]
        elite += (len(ours) == 4) == (len(real) == 4)
        taken = {e["chara_id"] for e in tds["evaluation_info_array"] if e["member_state"] == 1}
        for o in real:
            offers += 1
            theirs = {(s["distance_type"], s["member_id"]): s for s in o["team_data_array"]}
            before = taken - {0}          # 0: mobs and bosses have no name
            mine = {(s["distance_type"], s["member_id"]): s
                    for s in endpoints._opponent_lineup(o["team_race_set_id"], random.Random(1), set(before))}
            face = impl.boss_art_substitute
            casts += {k: s["base_npc_id"] for k, s in mine.items()} == {k: face(s["base_npc_id"]) for k, s in theirs.items()}
            lo, hi = impl.OPPONENT_RANK_BAND[o["team_power"]]
            seats += lo <= o["team_rank"] <= hi and all(
                (s["npc_id"] != s["base_npc_id"]) == (endpoints._named(s["base_npc_id"]) in before)
                and s["running_style"] in impl.npc_running_styles(s["npc_id"]) for s in theirs.values())
            for (distance, _m), s in theirs.items():
                if s["npc_id"] != s["base_npc_id"]:
                    swaps += 1
                    suited += impl.npc_row(s["npc_id"])[impl._DISTANCE_APTITUDE[distance]] >= 6
                taken.add(endpoints._named(s["npc_id"]))
    check("opponent boards: tiers and ladder moves", tiers, n)
    check("opponent boards: the fourth, elite offer", elite, n)
    check("opponent teams: the set's fixed cast", casts, offers)
    check("opponent teams: rank band, styles, who is replaced", seats, offers)
    check("opponent teams: a replacement suits the distance", suited, swaps, 97)


R_ROW = {r["chara_id"]: i for i, r in impl.scout_pool().items() if r["support_card_id"] < 20000}


def member(ci, wire):
    """This server's member record for a team_chara_info_array row (a scout is her R card, like every real one)."""
    target = wire["training_partner_id"]
    card = next((c["support_card_id"] for c in ci["support_card_array"] if c["position"] == target), 0)
    return {**{k: wire[k] for k in wire if k.split("_")[0] in STATS}, "target_id": target, "support_card_id": card,
            "scout_id": impl.scout_rows_by_support_card().get(card) or R_ROW.get(target)}


def teammates():
    """A teammate's rank score on every screen, and her skills in the team race."""
    skills = runners = 0
    for _c, _q, d in pairs("team_race_start"):
        ci, tds = d["chara_info"], d["team_data_set"]
        by_chara = {e["chara_id"]: e["target_id"] for e in tds["evaluation_info_array"]}
        rows = {m["training_partner_id"]: m for m in tds["team_info"]["team_chara_info_array"]}
        for race in tds.get("race_result_array") or ():
            for h in race["race_horse_data_array"]:
                if h["team_id"] == 1 and h["chara_id"] != ci["card_id"] // 100:
                    runners += 1
                    skills += impl.member_race_skills(member(ci, rows[by_chara[h["chara_id"]]])) \
                        == [x["skill_id"] for x in h["skill_array"]]
    check("teammates: race skills", skills, runners)
    score = {}
    for _c, _q, d in pairs("exec_command"):
        for m in d["team_data_set"]["team_info"]["team_chara_info_array"]:
            ours = member(d["chara_info"], m)
            score[(ours["scout_id"], *(m[s] for s in STATS))] = impl.rank_score(ours) == m["rank_score"]
    check("teammates: rank score", sum(score.values()), len(score))


def screens():
    """(request, reply, reply before) of a career's screens, in play order."""
    last = {}
    for career, q, d in pairs("exec_command", "check_event", "gain_skills", "race_entry", "race_out", "team_edit", "team_race_out"):
        if (d.get("team_data_set") or {}).get("team_info"):
            before, last[career] = last.get(career), d
            if before:
                yield q, d, before


def steps():
    """The screens that one training separates."""
    return (x for x in screens() if x[0].get("command_type") == 1 and x[2]["chara_info"]["turn"] == x[0]["current_turn"])


def team_rows(d):
    """{target id: (stats row, evaluation row)} of one reply."""
    tds = d["team_data_set"]
    rows = {m["training_partner_id"]: m for m in tds["team_info"]["team_chara_info_array"]}
    return {e["target_id"]: (rows[e["target_id"]], e) for e in tds["evaluation_info_array"] if e["target_id"] in rows}


def bursts():
    """What a burst adds to a teammate's caps (the stats can be clipped, the caps never are)."""
    ok = n = 0
    for _q, d, before in steps():
        now, was = team_rows(d), team_rows(before)
        for target in now.keys() & was.keys():
            (row, ev), (old, old_ev) = now[target], was[target]
            ours = member(d["chara_info"], old)
            limits = [ours[s + "_limit"] for s in STATS]
            for tier in range(old_ev["soul_event_state"] + 1, ev["soul_event_state"] + 1):
                impl.fire_burst(ours, tier, impl.trainee_growth(d["chara_info"]))
            if limits != [ours[s + "_limit"] for s in STATS]:
                n += 1
                ok += all(ours[s + "_limit"] == row[s + "_limit"] for s in STATS)
    check("teammates: burst gains", ok, n)


def growth():
    """One training of a teammate who does not burst, and the guide counter. A roll's lowest, highest and middle value."""

    class Roll(random.Random):
        def randint(self, lo, hi):
            return lo + self.at if self.at < hi - lo else hi

    rolls = [Roll() for _ in range(11)]
    for at, r in enumerate(rolls):
        r.at = at
    ok = n = count = trainings = 0
    for q, d, before in steps():
        now, was, command = team_rows(d), team_rows(before), q["command_id"]
        flames = next((c["guide_event_partner_array"] for c in before["team_data_set"]["command_info_array"]
                       if c["command_id"] == command), [])
        won = d["command_result"]["result_state"] == 2
        trainings += 1
        count += d["team_data_set"]["team_info"]["guide_partner_count"] - before["team_data_set"]["team_info"]["guide_partner_count"] \
            == won * len(flames)
        level = 5 if command in impl.CAMP_BASE else next(
            (c["level"] for c in before["home_info"]["command_info_array"] if c["command_id"] == command), 1)
        for target in won * [t for t in flames if t in now and t in was]:
            (row, _), (old, _) = now[target], was[target]
            seen = []
            for r in rolls:
                ours = member(d["chara_info"], old)
                impl.grow_member(ours, command, level, impl.trainee_growth(d["chara_info"]), r)
                seen.append(ours)
            n += 5
            ok += sum(row[s] in {o[s] for o in seen} for s in STATS)
    check("teammates: growth in a training", ok, n, 99)
    check("teammates: guide_partner_count", count, trainings)


def finals_rival():
    """Who the scenario adds to the URA final, and how strong: a stat of hers is her row x 2.15-2.20."""
    keys = {"speed": "speed", "stamina": "stamina", "pow": "power", "guts": "guts", "wiz": "wiz"}
    ok = n = 0
    for _c, _q, d in pairs("race_entry"):
        if d["chara_info"]["turn"] != 78:
            continue
        real = [h for h in d["race_start_info"]["race_horse_data"] if 2001000 <= h["single_mode_chara_id"] < 2100000]
        ours = s._scenario_finals_rivals(d["chara_info"], 3)
        n += 1
        ok += [h["single_mode_chara_id"] for h in ours] == [h["single_mode_chara_id"] for h in real] and all(
            abs(h[k] / o[mine] - 1) < 0.03 and {h["motivation"], o["motivation"]} <= {4, 5}
            and {h["running_style"], o["running_style"]} <= {2, 3} and h["rarity"] == o["rarity"]
            for h, o in zip(real, ours) for k, mine in keys.items())
    check("URA final: Happy Meek and her strength", ok, n)


def compliments():
    """Riko Kashimoto on the training screen: "Kashimoto's Compliments", its tier by bond, and what it pays."""
    from app import scenarios
    from app.handlers import single_mode_events as sme
    table = scenarios.get(2).appraisal_events() or {}
    fires = trainings = tier = seen = pays = paid = 0
    for q, d, before in screens():
        if q.get("command_type") == 1:
            given = [e["event_id"] for e in d["unchecked_event_array"] or () if 201001 <= e["event_id"] <= 201004]
            bond = s._bond_of(d["chara_info"], 106)
            seen += len(given)
            tier += bool(given) and sme.appraisal_for(106, bond, table)[0] == given[0]
            here = next((c["training_partner_array"] for c in (before.get("home_info") or {}).get("command_info_array") or ()
                         if c["command_id"] == q["command_id"]), ())
            if 106 in here and before["chara_info"]["turn"] == q["current_turn"]:
                trainings += 1
                fires += bool(given) and bond - s._bond_of(before["chara_info"], 106) == s._NPC_BOND_GAIN
        elif 201001 <= q.get("event_id", 0) <= 201004:
            paid += 1
            now, was = d["chara_info"], before["chara_info"]
            pays += now["skill_point"] - was["skill_point"] == dict((e, n) for _b, e, n in table.get(106, ()))[q["event_id"]] \
                and s._bond_of(now, 106) - s._bond_of(was, 106) == sme.appraisal_bond_gain(106)
    check("Kashimoto's Compliments: after a training with her", fires, trainings, 95)
    check("Kashimoto's Compliments: tier by bond", tier, seen)
    check("Kashimoto's Compliments: skill points and bond", pays, paid)


def placements():
    """Where the scouted teammates stand: the spread of (standing in how full a facility / away / own type), real and ours."""
    real, ours, n = C.Counter(), C.Counter(), 0
    roster, impl.ensure_roster = impl.ensure_roster, lambda *_: None
    for q, _d, before in steps():
        turn, tds = q["current_turn"], before["team_data_set"]
        home = (before.get("home_info") or {}).get("command_info_array")
        scouts = [e["target_id"] for e in tds["evaluation_info_array"] if e["member_state"] == 1 and e["target_id"] > 6]
        if not home or not scouts or turn < 5:
            continue
        stands = {impl.CAMP_BASE.get(c["command_id"], c["command_id"]): c["training_partner_array"] for c in home
                  if c["command_type"] == 1}
        members = [{"target_id": t, "chara_id": t, "scout_id": R_ROW[t], "state": 1} for t in scouts]
        own = {m["target_id"]: next(c for c, x in impl.COMMAND_STAT.items() if x == impl.member_type(m["scout_id"])) for m in members}
        fixed = {c: sum(t < 1000 for t in here) for c, here in stands.items()}

        def count(where, into):
            for t in scouts:
                c = next((c for c, here in where.items() if t in here), None)
                into["away" if c is None else (min(6, len(where[c]) + (0 if where is stands else fixed[c])), c == own[t])] += 1
        count(stands, real)
        n += len(scouts)
        for seed in range(10):
            count(preview.scout_placements({impl.STATE_KEY: {"seed": seed, "members": members}}, before["chara_info"], turn, dict(fixed)), ours)
    impl.ensure_roster = roster
    check("scouted teammates: where they stand (overlap of the spreads)", round(sum(min(v, ours[k] / 10) for k, v in real.items())), n, 95)


def hints():
    """What a training teaches: command_result (flames and bursts, applied at once), and the event of a card's '!'."""
    import copy
    fields = ("skill_tips_array", "soul_skill_tips_array", "sp_soul_skill_tips_array")
    odds, real_n, ours_n = (s._skill_hint_chance, s._HINT_BASE_CHANCE), 0, 0
    shape = shapes = flame = flames = burst = bursts_ = bang = bangs = 0
    for q, d, before in screens():
        if "command_type" in q:
            ours = {"data": {"command_result": d["command_result"], "chara_info": d["chara_info"]}}
            impl.attach(ours, {impl.STATE_KEY: {"seed": 1, "members": []}}, copy.deepcopy(d["chara_info"]), [], "single_mode_team/exec_command")
            shapes += 1
            shape += type(ours["data"]["team_data_set"]["command_result"]) is type(d["team_data_set"]["command_result"])
    for q, d, before in steps():
        if d["command_result"]["result_state"] != 2:
            continue
        ci, command = before["chara_info"], q["command_id"]
        find = lambda rows: next((c for c in rows if c["command_id"] == command), {})
        overlay = find(before["team_data_set"]["command_info_array"])
        home = find((before.get("home_info") or {}).get("command_info_array") or ())
        rows = {t: row for t, (row, _) in team_rows(before).items()}
        placed = [t for k in ("guide_event_partner_array", "soul_event_partner_array", "sp_soul_event_partner_array")
                  for t in overlay.get(k) or () if t in rows]
        real = d["team_data_set"]["command_result"]

        def train(seed):
            members = [{**member(ci, rows[t]), "chara_id": t, "state": 1} for t in placed]
            st = {"seed": seed, "members": members}
            preview.award_training_gains(
                {impl.STATE_KEY: st, preview.PREVIEW_KEY: {"turn": q["current_turn"], "commands": [overlay],
                                                          "placements": {str(command): placed}}}, copy.deepcopy(ci), q)
            return st.get("command_result") or dict.fromkeys(fields)
        real_n += bool(real[fields[0]])
        ours_n += sum(bool(train(seed)[fields[0]]) for seed in range(10)) / 10
        s._skill_hint_chance, s._HINT_BASE_CHANCE = lambda *_: 1.0, 1.0
        given = [train(seed) for seed in range(300)] if any(real[f] for f in fields) else ()
        s._skill_hint_chance, s._HINT_BASE_CHANCE = odds
        if real[fields[0]]:
            flames += 1
            flame += real[fields[0]] in [g[fields[0]] for g in given]
        for f in fields[1:]:
            for tip in real[f] or ():
                bursts_ += 1
                burst += any(tip in (g[f] or ()) for g in given)
        if home.get("tips_event_partner_array"):
            bangs += 1
            mine = s._build_hint_reveals(ci, {"data": before}, command, q["current_turn"])
            cards = {c["position"]: c["support_card_id"] for c in ci["support_card_array"]}
            ids = {s.event_engine.support_random_event_id(800000003 + 1000 * s.event_engine.card_chara_id(cards[p]))
                   for p in home["tips_event_partner_array"]}
            bang += [e["event_id"] in ids for e, _ in mine] == [True] and any(
                e["event_id"] in ids for e in d["unchecked_event_array"] or ())
    check("command_result: its shape by command", shape, shapes)
    check("a flame's hint: one ours can give", flame, flames)
    check("a flame's hint: how many trainings give one", round(min(real_n, ours_n)), round(max(real_n, ours_n)), 80)
    check("a burst's hint: one ours can give", burst, bursts_)
    check("a '!' card's hint event", bang, bangs)


def ladder():
    """scenario_progress and the team title on every screen."""
    n = title = progress = 0
    for pending, endpoints_ in ((False, ("exec_command", "check_event", "race_out", "team_edit", "gain_skills")),
                                (True, ("team_race_end", "team_race_out"))):     # raced, not yet paid out
        for _c, _q, d in pairs(*endpoints_):
            tds = d.get("team_data_set") or {}
            info = tds.get("team_info")
            if info:
                st = {"power": info["team_power"], "team_rank": info["team_rank"],
                      "races": tds["team_race_history_array"], "pending_award": pending}
                n += 1
                title += impl.team_title(st) == info["team_title"]
                progress += impl.scenario_progress(st, d["chara_info"]["turn"]) == tds["scenario_progress"]
    check("team title", title, n)
    check("scenario_progress", progress, n)


def overlays():
    """What the team adds to a training, facility by facility, from the flames and bursts the real screen shows."""
    seen, ok = set(), 0
    kinds = ("guide_event_partner_array", "soul_event_partner_array", "sp_soul_event_partner_array")
    for career, _q, d in pairs("exec_command", "check_event", "gain_skills", "race_out", "team_race_out"):
        ci, home = d["chara_info"], (d.get("home_info") or {}).get("command_info_array")
        for real in home and d["team_data_set"]["command_info_array"] or ():
            key = (career, ci["turn"], ci["vital"], ci["speed"], json.dumps(real))
            if key in seen:
                continue
            seen.add(key)
            marks = [real[k] or [] for k in kinds]
            cards = {c["position"]: s.event_engine.card_chara_id(c["support_card_id"]) for c in ci["support_card_array"]}
            here = [{"target_id": t, "chara_id": cards.get(t)} for t in sum(marks, [])]
            ours = preview._bonus_params(real["command_id"], here, next((c for c in home if c["command_id"] == real["command_id"]), None),
                                         marks[1], marks[2], ci)
            rows = [{(p["target_type"], p["value"]) for p in x} for x in (ours, real["params_inc_dec_info_array"])]
            ok += rows[0] == rows[1]
    check("the team's bonus rows on the training screen", ok, len(seen), 99.9)


def marks():
    """What a teammate with a full gauge shows when she shows anything, by burst state, card or scout, friendship training."""
    last = {}
    for career, _q, d in pairs("check_event", "gain_skills", "race_out"):   # an exec_command reply still shows the old overlay
        if (d.get("home_info") or {}).get("command_info_array") and d["team_data_set"]["team_info"]:
            last[career, d["chara_info"]["turn"]] = d
    real, ours, n = C.Counter(), C.Counter(), 0
    for d in last.values():
        ci, tds = d["chara_info"], d["team_data_set"]
        gauge = {e["target_id"]: e for e in tds["evaluation_info_array"] if e["member_state"] == 1}
        for c in tds["command_info_array"] or ():
            here = next(h["training_partner_array"] for h in d["home_info"]["command_info_array"] if h["command_id"] == c["command_id"])
            shown = {t: m for m, k in ((impl.SOUL_SP_EXPLODED, "sp_soul_event_partner_array"), (impl.SOUL_EXPLODED, "soul_event_partner_array"),
                                       (preview.GUIDE, "guide_event_partner_array")) for t in c[k] or ()}
            for t in here:
                e = gauge.get(t)
                if t in shown and e and e["soul_threshold_id"] == 5 and e["soul_event_state"] < 2:
                    cell = (t <= 6, e["soul_event_state"], preview._is_rainbow_training(ci, here, c["command_id"]))
                    n += 1
                    real[cell, shown[t]] += 1
                    mine = {"target_id": t, "soul": 5, "burst": e["soul_event_state"]}
                    given = [preview.member_mark({"seed": seed}, ci, mine, c["command_id"], here) for seed in range(40)]
                    for m in filter(None, given):
                        ours[cell, m] += 1 / (len(given) - given.count(None))
    check("what a full gauge shows: burst, Extreme or flame (overlap)", round(sum(min(v, ours[k]) for k, v in real.items())), n, 95)


def payouts():
    """What a team race pays the trainee, by the tier of the team met (the reply after team_race_out)."""
    last, ok, n, tiers = {}, 0, 0, set()
    for career, q, d in pairs("team_race_out", "exec_command", "check_event", "race_out", "race_end", "race_entry", "gain_skills", "team_edit"):
        before, last[career] = last.get(career), d
        if not before or not before.get("tmp_team_rank") or d.get("tmp_team_rank"):
            continue
        race = before["team_data_set"]["team_race_history_array"][-1]
        tier, won = impl.team_race_set(race["team_race_set_id"])["rank"], race["result_state"] == 1
        was, now = before["chara_info"], d["chara_info"]
        gains = [now[k] - was[k] for k in STATS]
        stat, sp = impl.team_race_reward(tier, s._race_bonus_pct(now))
        if (d["team_data_set"] or {}).get("event_effect_info"):
            n += 1
            tiers.add(tier)
            paid = dict(was)
            for k in STATS if won else ():
                s.event_engine.add_stat(paid, k, stat)
            ok += now["skill_point"] - was["skill_point"] == sp and all(paid[k] == now[k] for k in STATS)
        elif q.get("current_turn", 0) - was["turn"] in (0, 1) and "command_type" in q:   # one training in between: its two or three untouched stats
            n += 1
            tiers.add(tier)
            ok += gains.count(won * stat) >= 2
    check(f"team race pay-out, tiers {sorted(tiers)}", ok, n)


def analysis():
    """The scouting marks of team_race_analyze. Only a fit: the real rule is not known."""
    board = edit = None
    ok = near = n = 0
    for _c, q, d in pairs("opponent_list", "team_edit", "team_race_analyze"):   # an analysis names no career: it follows its board
        if "analyze_mark_array" not in d:
            board, edit = (board, d) if d.get("chara_info") else (d, edit)
            continue
        tds, ci = board["team_data_set"], edit["chara_info"]
        rows = {e["chara_id"]: row for row, e in team_rows(board).values()}
        rows[ci["card_id"] // 100] = ci
        offer = next(o for o in tds["opponent_info_array"] if o["team_race_set_id"] == q["race_set_id"])
        for m in d["analyze_mark_array"]:
            ours = [[rows[x["chara_id"]][k] for k in STATS] for x in tds["team_info"]["team_data_array"] if x["distance_type"] == m["distance_type"]]
            theirs = [endpoints._opponent_horse(x, impl.team_race_set(q["race_set_id"])) for x in offer["team_data_array"]
                      if x["distance_type"] == m["distance_type"]]
            mark = endpoints._analyze_mark(ours, [[h[k] for k in ("speed", "stamina", "pow", "wiz", "guts")] for h in theirs])
            n += 1
            ok += mark == m["mark_type"]
            near += abs(mark - m["mark_type"]) <= 1
    check("team race analysis: the marks (a fit)", ok, n, 60)
    check("team race analysis: within one mark", near, n, 85)


def intakes():
    """The teammates who join after team races 1-3: how strong, how many, who."""
    ok = n = waves = 0
    sizes, joins, real, ours = C.defaultdict(dict), [], C.Counter(), C.Counter()
    rows = {c: impl.scout_pool()[i] for c, i in R_ROW.items()}

    def suits(charas):
        """The intake by what the new ones run at A: dirt, else sprint, else long."""
        return "".join(sorted(next((k for k, g in (("D", 5), ("S", 1), ("L", 4)) if rows[c][impl._DISTANCE_APTITUDE[g]] >= 7), "-") for c in charas))
    last = {}
    for career, q, d in pairs("exec_command", "check_event", "gain_skills", "race_entry", "race_out", "team_edit", "team_race_out"):
        if not (d.get("team_data_set") or {}).get("team_info"):
            continue
        before, last[career] = last.get(career), d
        turn, now, was = d["chara_info"]["turn"], team_rows(d), team_rows(before) if before else {}
        new = sorted(now.keys() - was.keys())
        if not was or not new or turn < 24:
            continue
        wave = 1 + (turn >= 36) + (turn >= 48)
        sizes[career][wave] = len(now)
        if len(was) == max([10] + [v for w, v in sizes[career].items() if w < wave]):
            joins.append((wave, before, [now[t][1]["chara_id"] for t in new]))
        if "event_id" in q and before["chara_info"]["turn"] >= turn - 1:      # the join itself, not a training later
            ranks = {s: before["team_data_set"]["team_info"][s + "_rank"] for s in STATS}
            for t in new:
                rolls = [impl._new_member(R_ROW[t], t, 1, join_ranks=ranks, rng=random.Random(i)) for i in range(300)]
                n += 5
                ok += sum(now[t][0][s] in {r[s] for r in rolls} and all(now[t][0][s + k] == rolls[0][s + k] for k in ("_limit", "_limit_base"))
                          for s in STATS)
    check("new teammates: stats and caps", ok, n)
    paths = C.Counter((v[1], v[2], v[3]) for v in sizes.values() if len(v) == 3)
    rolled = C.Counter(tuple(10 + g for g in impl.roster_growth({"seed": i})) for i in range(2000))
    check("new teammates: how many (overlap)", round(sum(min(v, rolled[k] / 2000 * sum(paths.values())) for k, v in paths.items())), sum(paths.values()), 90)
    for wave, before, new in joins:
        real[wave, suits(new)] += 1
        for seed in range(20):
            st = {"seed": seed, impl.JOIN_WAVES_KEY: wave, "deck_size": 0,
                  "members": [{**member(before["chara_info"], r), "chara_id": e["chara_id"], "state": 1} for r, e in team_rows(before).values()]}
            st["base_size"] = len(st["members"]) + len(new) - impl.roster_growth(st)[wave - 1]
            size = len(st["members"])
            impl.ensure_roster(st, 25)
            ours[wave, suits([m["chara_id"] for m in st["members"][size:]])] += 1
    check("new teammates: what they run (overlap, a fit)", round(sum(min(v, ours[k] / 20) for k, v in real.items())), sum(real.values()), 65)


opponents(), boards(), teammates(), bursts(), growth(), finals_rival(), compliments(), placements(), hints(), ladder(), overlays(), marks(), payouts(), analysis(), intakes()
done()
