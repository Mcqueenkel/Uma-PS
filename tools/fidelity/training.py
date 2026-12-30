"""Training numbers of all careers. The five recorded careers: every real training screen replayed
through this server's formulas (the replay of tools/ps_vs_real.py, here counted exactly, one floor per
career) and the real hint reveals. The cards and careers no recording holds: what the game data says."""
import os, subprocess
JP = os.environ.get("UMA_REGION") == "jp"       # the second pass: this file runs itself on the JP game data
from common import *
import collections as C
from app import event_engine, training_formula as tf
from app.scenarios.ramen import formula as RF


def info(deck, bond=100, **more):
    """A trainee (Special Week, great mood, full energy) with this deck, every card at `bond`."""
    return {"card_id": 100101, "motivation": 5, "vital": 100, "max_vital": 100, "fans": 50000,
            "support_card_array": [{"position": i, "support_card_id": c} for i, c in enumerate(deck, 1)],
            "evaluation_info_array": [{"target_id": i, "evaluation": bond} for i in range(1, len(deck) + 1)], **more}


def screens():
    """Same state in, same cards standing in the same places: the six gains, the energy, the failure rate."""
    sys.path.insert(0, str(ROOT / "tools"))
    import ps_vs_real
    s._npc_supporter_placements = lambda *a, **k: {}
    for which, name in ps_vs_real.SCENARIOS.items():
        total, same = C.Counter(), C.Counter()
        ps_vs_real.training(s, LIB, which, total, same)
        gains = set(total) - {"energy", "failure rate"}
        check(f"{name}: stat and skill point gains of real training screens", sum(same[k] for k in gains), sum(total[k] for k in gains))
        check(f"{name}: energy of real training screens", same["energy"], total["energy"])
        check(f"{name}: failure rate of real training screens", same["failure rate"], total["failure rate"])


def hints():
    """A real 'A Hint for Growth' of a deck card: the level its skill gained (skill_tips_array of the next
    reply) against this server's reveal for the same card and skill. The bonus counts at the card's own
    level: 30108 at level 35 gave +3 (1 + 2; fully limit-broken her bonus is 3), 4 of 4."""
    careers = C.defaultdict(list)
    for ep in ("exec_command", "check_event"):
        for ts, d in replies(f"single_mode*/{ep}*.jsonl", '"skill_tips_array"'):
            ci, events = d.get("chara_info") or {}, d.get("unchecked_event_array") or []
            sid = len(events) == 1 and (events[0].get("event_contents_info") or {}).get("support_card_id")
            hint = sid and events[0].get("story_id") == 800000000 + (event_engine.card_chara_id(sid) or 0) * 1000 + 3
            careers[ci.get("card_id"), ci.get("start_time")].append(
                (ts, ci.get("turn"), {(t["group_id"], t["rarity"]): t["level"] for t in ci.get("skill_tips_array") or ()},
                 hint and ci, sid))
    ok, n = C.Counter(), C.Counter()
    for rows in careers.values():
        rows.sort(key=lambda r: r[0])
        for (_ts, turn, tips, ci, sid), (_ts2, turn2, tips2, _ci, _sid) in zip(rows, rows[1:]):
            pos = ci and next((c["position"] for c in ci["support_card_array"] if c["support_card_id"] == sid), None)
            if not pos or turn2 != turn:
                continue
            screen = {"data": {"home_info": {"command_info_array": [{"command_id": 101, "tips_event_partner_array": [pos]}]}}}
            below = tf.master_effect(sid, tf.EFFECT_HINT_LEVEL, s._deck_support_card_levels(ci)[sid]) != tf.master_effect(sid, tf.EFFECT_HINT_LEVEL)
            for key in (k for k in tips2 if tips2[k] != tips.get(k, 0)):
                ours = None
                for _ in range(300):            # the reveal draws one group of the card's pool at random
                    ours = next((e["value"] for _entry, effects in s._build_hint_reveals(ci, screen, 101, turn) for e in effects
                                 if e["type"] == "skill_hint" and master_data.skill_tip_key(e["skill_id"]) == key), None)
                    if ours is not None:
                        break
                for kind in ("", " of a card below its top hint level bonus") if below else ("",):
                    n[kind] += 1
                    ok[kind] += ours == tips2[key] - tips.get(key, 0)
    for kind in n:
        check("hint reveals: the skill's level" + kind, ok[kind], n[kind])


def trained(x):
    """Every trained uma inside a reply (the account's own: they carry their parents)."""
    if isinstance(x, dict):
        if x.get("trained_chara_id") and "succession_chara_array" in x:
            yield x
        for v in x.values():
            yield from trained(v)
    elif isinstance(x, list):
        for v in x:
            yield from trained(v)


def starts():
    """A real career's turn-1 stats = the trainee's base stats + the blue sparks of both parents and of their
    parents + the deck's initial stat bonuses, a card's bonus read at its level between the defined ones
    (30074 at limit break 3, level 45: stamina and power +32, not level 30's +25; 600 of the stats below).
    Careers with a borrowed or unlisted parent are left out."""
    roster = {}
    for pattern in ("load/index*.jsonl", "trained_chara/*.jsonl", "single_mode*/finish*.jsonl"):
        for _ts, d in replies(pattern, '"succession_chara_array"'):
            roster.update((t["trained_chara_id"], t) for t in trained(d))
    blue = {r["factor_id"]: (s._BLUE_GROUP_TO_STAT[r["factor_group_id"]], s._INHERIT_BLUE[r["rarity"]]) for r in master_data.query(
        "SELECT factor_id, factor_group_id, rarity FROM succession_factor WHERE factor_type=1")}
    ok = n = 0
    for _ts, d in replies("single_mode*/start*.jsonl", '"chara_info"'):
        common = d.get("single_mode_start_common") or d
        ci = common.get("chara_info") or {}
        parents = [roster.get(ci.get(f"succession_trained_chara_id_{i}")) for i in (1, 2)]
        if common.get("add_trained_chara_array") or not all(parents):
            continue
        ours = C.Counter(dict(master_data.query_one(
            "SELECT speed, stamina, pow power, guts, wiz FROM card_rarity_data WHERE card_id=? AND rarity=?", (ci["card_id"], ci["rarity"]))))
        for p in parents:
            for member in (p, *(a for a in p["succession_chara_array"] if a["position_id"] in (10, 20))):
                for f in member["factor_info_array"]:
                    if f["factor_id"] in blue:
                        ours[blue[f["factor_id"]][0]] += blue[f["factor_id"]][1]
        ours.update(s._apply_initial_stats({"support_card_array": ci["support_card_array"]}))
        n += 5
        ok += sum(ours[k] == ci[k] for k in tf.STAT_NAMES)
    check("starting stats of real careers (base, blue sparks, the deck's bonuses)", ok, n)


def boards():
    """Real boards with no event pending. The bond a successful training pays each partner (a card 7, a friend
    or group card 4, the Director, the reporter, Riko and Light Hello 2, Happy Meek 0; Charming and Hot Topic
    +2; 100 at most). The facility level-up on the 4th training counted since the last one (URA, Grand Live
    and Trackblazer; the other two also level by their own means, and so does a Trackblazer item). Where the
    deck cards stand (one board per career turn) against this server's roll for the same deck, bonds and
    turn, 10 rolls each: a rate, so its floor sits a little under today's agreement, not at 100."""
    from app.handlers import conditions, single_mode_events
    careers = C.defaultdict(list)
    for kind in ("exec_command", "check_event", "multi_item_use"):
        for ts, d in replies(f"single_mode*/{kind}*.jsonl", '"chara_info"'):
            ci = d.get("chara_info") or {}
            careers[ci.get("card_id"), ci.get("start_time")].append((ts, kind, d))
    ok, n, real, ours = C.Counter(), C.Counter(), C.Counter(), C.Counter()
    for rows in careers.values():
        rows.sort(key=lambda r: r[0])
        count, seen = dict.fromkeys(s.TRAINING_COMMAND_IDS, 0) if rows[0][2]["chara_info"].get("turn") == 1 else {}, set()
        for (ts0, _kind, d0), (ts, kind, d) in zip([(0, "", {"chara_info": {}})] + rows, rows):
            ci0, ci, cr = d0["chara_info"], d["chara_info"], d.get("command_result") or {}
            sids = {c["position"]: c["support_card_id"] for c in ci.get("support_card_array") or ()}
            bond = {e["target_id"]: e["evaluation"] for e in ci.get("evaluation_info_array") or ()}
            cmds = [c for c in (d.get("home_info") or {}).get("command_info_array") or () if c.get("command_type") == 1]
            clean = (not d.get("unchecked_event_array") and len(cmds) == 5 and all(c.get("is_enable") for c in cmds)
                     and any("training_partner_array" in c for c in cmds))
            if clean and ci["turn"] not in seen:         # where the cards stand
                seen.add(ci["turn"])
                camp = " at camp" if cmds[0]["command_id"] > 600 else ""
                rolls = [s._roll_distribution(ci, ci["turn"], salt=k) for k in range(10)]
                for pos, sid in sids.items():
                    kind_ = tf.card_type_index(sid)
                    if not next((e.get("is_appear", 1) for e in ci["evaluation_info_array"] if e["target_id"] == pos), 1):
                        continue
                    at = next((i for i, c in enumerate(cmds) if pos in (c.get("training_partner_array") or ())), None)
                    mine = [next((i for i in r if pos in r[i]), None) for r in rolls]
                    for what, here, there in (("cards on their own facility" + camp, at == kind_, [m == kind_ for m in mine]),
                                              ("cards in no facility" + camp, at is None, [m is None for m in mine])) if kind_ is not None else (
                                              ("friend and group cards in no facility", at is None, [m is None for m in mine]),):
                        n[what] += 1
                        real[what] += here
                        ours[what] += sum(there) / 10
            before = {e["target_id"]: e["evaluation"] for e in ci0.get("evaluation_info_array") or ()}
            board = {c["command_id"]: c for c in (d0.get("home_info") or {}).get("command_info_array") or () if c.get("command_type") == 1}
            for e in ci.get("training_level_info_array") or ():       # a level-up: the count starts again
                if e["level"] > next((x["level"] for x in ci0.get("training_level_info_array") or () if x["command_id"] == e["command_id"]), 9):
                    if e["command_id"] in count and ci["scenario_id"] in (1, 3, 4) and kind != "multi_item_use":
                        n["levels"] += 1
                        ok["levels"] += count[e["command_id"]] == s._LEVEL_UP_TRAINS
                    count[e["command_id"]] = 0
            if kind != "exec_command" or not cr:
                continue
            cmd = board.get(cr["command_id"])
            if not cmd or d0.get("unchecked_event_array") or not cmd.get("is_enable") or ts - ts0 > 600 or ci["turn"] != ci0["turn"]:
                count.pop(cr["command_id"], None)                     # a training this check cannot follow
                continue
            if cr.get("result_state") != 2:                           # 1 failed, 10 Slacker stayed away
                continue
            if cr["command_id"] in count:
                count[cr["command_id"]] += 1
            for pos in cmd.get("training_partner_array") or ():
                if pos in sids:
                    who, gain = "deck cards", conditions.bond_gain(ci0, s.training_bond_gain(sids[pos]))
                elif pos in single_mode_events.VERSUS_NPCS:
                    who, gain = "the Director, the reporter, Riko, Light Hello, Happy Meek", 0
                elif pos in s._NPC_TARGET_IDS or pos in (106, 108):
                    who, gain = "the Director, the reporter, Riko, Light Hello, Happy Meek", conditions.bond_gain(ci0, s._NPC_BOND_GAIN, npc=True)
                else:
                    continue                                          # team members and supporters have no bond
                n[who] += 1
                ok[who] += bond.get(pos, 0) == min(100, before.get(pos, 0) + gain)
    for who in ("deck cards", "the Director, the reporter, Riko, Light Hello, Happy Meek"):
        check("bond of a real training: " + who, ok[who], n[who])
    check("facility level-up on the 4th training counted", ok["levels"], n["levels"])
    # real cards stand nowhere a little more often than the weights 50 and 100 say: 8.9% for 8.4%, 18.9% for 16.6%
    floors = {"cards in no facility": 92, "cards in no facility at camp": 90, "cards on their own facility": 96,
              "cards on their own facility at camp": 92, "friend and group cards in no facility": 82}
    for what in sorted(real):
        check(f"{what}: real {real[what]} of {n[what]}, ours {ours[what]:.0f}",
              round(100 - 100 * abs(real[what] - ours[what]) / real[what], 1), 100, floors[what])


def rules():
    """Rules of cards no recording holds (game data), one assert each."""
    from app.scenarios.venus import formula as V

    def shared(bond):       # Special Week 30127 alone in stamina, URA level 1: (10 + 1) x friendship x mood x 1.10 x 1.05 x 1.20
        return tf.calculate_training_gain(
            card_id=100101, in_facility_cards=[(30127, bond)], command_id=105, scenario_id=1, facility_level=1, motivation=4,
            current_stats={}, max_stats={}, support_card_levels={30127: 50})["stamina"]
    hello = info([30052, 30028, 30021, 30036, 20021])
    # Grand Masters' second hint roll: which level it asks a level-30 card's hint frequency at
    from app.scenarios import venus
    low, asked, chance, rate = info([30134]), [], s._skill_hint_chance, venus.impl.hint_rate
    exp = lambda level: master_data.query_one("SELECT total_exp e FROM support_card_level WHERE rarity=3 AND level=?", (level,))["e"]
    low["support_card_array"][0]["exp"] = exp(30)
    from app.scenarios.unity_cup import preview as U     # a Unity Cup teammate's hint: her card's bonus at its own level
    lv35 = info([30108])
    lv35["support_card_array"][0].update(limit_break_count=1, exp=exp(35))
    venus.impl.hint_rate, s._skill_hint_chance = (lambda st: 100), lambda sid, level=None: asked.append(level) or chance(sid, level)
    venus.Venus().hint_partners({}, low, 101, [1], [])
    venus.impl.hint_rate, s._skill_hint_chance = rate, chance
    # the failure roll with no shown rate (the client's energy differs from ours): speed at 30 energy fails 39%,
    # and 30021 lowers that only when she stands there (read off the whole deck it was 24%)
    import random
    dice, random.random = random.random, lambda: 0.30
    rolled = [s._roll_training_failure(101, 30, deck=[30021], in_facility_ids=there, support_card_levels={30021: 50})[0] for there in ([], [30021])]
    random.random = dice
    ok = [tf.floor_gain(22.99968) == 23 and tf.floor_gain(13.9995135) == 13,      # the two real rows that bound the epsilon
          # unique 113, mood effect +60 while a friendship training happens in her facility: mood 1.32, else 1.20
          shared(80) == 24 and shared(79) == 18,                                  # 11 x 1.2 x 1.32 x ... = 24.1; 11 x 1.2 x ... = 18.2
          V.home_gains(info([30127], 80), 105, 1, [1])["stamina"] == 19,          # Grand Masters: (8 + 1) x 1.2 x 1.32 x ... = 19.7
          V.home_gains(info([30127], 79), 105, 1, [1])["stamina"] == 14,          # 9 x 1.2 x 1.1 x 1.05 x 1.2 = 14.9
          # energy cost down with its unique 5%: Grand Masters speed level 1 costs 19
          [V.energy(hello, 101, 1, [p]) for p in (3, 4, 5)] == [-13, -15, -14],   # 30021 30%, 30036 20%, 20021 25%
          # Light Hello's 113: 30% off beside a rainbow (19 x 0.90 x 0.70 = 11.97), only her 10% alone
          V.energy(hello, 101, 1, [1, 2]) == -11 and V.energy(hello, 101, 1, [1]) == -17,
          # 30103's wit recovery +5 at bond 100 unlocks at level 30: a rainbow wit training gives 5 + 2 before, 5 + 3 + 5 from it
          [tf.training_energy(5, 106, [(30103, 100)], levels={30103: lv}) for lv in (29, 30)] == [7, 13],
          asked == [30],                                                          # the card's own, as the first roll (it read her max: 60% for 40%)
          rolled == [True, False],
          U._hint_bonus({"target_id": 1, "support_card_id": 30108}, lv35) == 2 == tf.master_effect(30108, tf.EFFECT_HINT_LEVEL) - 1]
    check("card rules without a recording (rounding, 113, energy, hints, failure)", sum(ok), len(ok))
    if not all(ok):
        print("     ", ok)


def jp_rules():
    """Careers 6-14 have no recording: their card loops against the Ramen formula's, and their energy."""
    from app.scenarios.legend import formula as LF
    from app.scenarios.arc import formula as AF
    from app.scenarios.mecha import formula as MF
    from app.scenarios.venus import formula as V
    from app.scenarios.breeders import formula as BF
    from app.scenarios.onsen import formula as OF
    from app.scenarios.pioneer import formula as PF
    # a card with each conditional unique in its own facility at level 5, a second body beside it:
    # 102, 104, 108, 109, 110, 111, 114, 106 (3 stacks), 107 (energy 40), 113 training, 113 mood
    ok = n = 0
    for sid in (30083, 30086, 30095, 30099, 30102, 30107, 30115, 30091, 30094, 30182, 30149):
        cmd = RF.card_meta(sid)[1]
        for facility, vital in ((cmd, 100), (cmd, 40), (101 if cmd != 101 else 105, 100)):
            ci, levels = info([sid, 30028, 30010], vital=vital), {"stacks": {sid: 3}}
            for F, sp in ((LF, LF.sp_of(facility)), (AF, AF.BASE_SP), (MF, MF.BASE_SP)):
                ours = LF.product(ci, F.parts(ci, facility, 5, [1, 2], levels))
                ramen = RF.home_raw(ci, facility, 5, [1, 2], levels, table=F.BASE, sp=sp)
                n += 1
                ok += ours.keys() == ramen.keys() and all(abs(ours[t] - ramen[t]) < 1e-9 for t in ours)
    check("JP: Legend, L'Arc and Mecha card loops give the Ramen formula's product", ok, n)
    # 30021 costs 30% less (25 + her unique 5), Light Hello 10% and 30% more beside a rainbow
    ci = info([30021, 30052, 30028])
    costs = [(lambda partners, F=F: F.energy(ci, 101, 1, partners)) for F in (V, LF, AF, MF, BF, OF)]
    costs.append(lambda partners: PF.home_gains(ci, 101, 1, partners)["energy_cost"])
    ok = [cost([1]) == -int(-cost([]) * 0.70 + 1e-9) and cost([2, 3]) == -int(-cost([]) * 0.90 * 0.70 + 1e-9) for cost in costs]
    check("JP: seven careers' energy reads unique cost-down and Light Hello's cut", sum(ok), len(ok))


if JP:
    jp_rules()
else:
    hints(), starts(), boards(), rules(), screens()
    if subprocess.run([sys.executable, "-X", "utf8", __file__], env={**os.environ, "UMA_REGION": "jp"}).returncode:
        bad.append("the JP pass")
done()
