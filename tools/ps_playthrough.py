"""Play whole careers through the server's own request pipeline, start to finish.

    python -X utf8 tools/ps_playthrough.py [careers per scenario] [scenario ids, default 1 2 3 4 5; 6-14 are JP only]

Needs the race engine and course data, which the launcher builds on the server's first start.

Every request goes through dispatch.handle_decoded, the code the running server uses behind its
encryption layer, against a throwaway data folder. Exits 1 on a refused request, a server exception
or a career that does not reach its finish screen. Odd-numbered careers get a
stat head start so the wins, finals and endings run too; even ones mostly fail a goal. ponytail:
takes the training with the biggest gain, rests when tired, uses the infirmary, buys skills; no
shop, songs or outings, and optional races only in Trackblazer.

The careers only Japan has (6 arc, 7 sport, 8 cook, 9 mecha, 10 legend, 11 pioneer, 12 onsen,
13 breeders, 14 ramen) run when asked for, against the JP game data: jp_screen plays each career's
own screens, jp_turn its optional actions, both with the first legal choice. Their result line
counts the career's own requests, so a 0 is a request this run never made.
"""
import collections as C, itertools, logging, os, random, shutil, sys, tempfile, traceback
from multiprocessing import Pool
from pathlib import Path

HERE = Path(__file__).resolve().parent
FAMILY = {1: "single_mode", 2: "single_mode_team", 3: "single_mode_live", 4: "single_mode_free", 5: "single_mode_venus",
          6: "single_mode_arc", 7: "single_mode_sport", 8: "single_mode_cook", 9: "single_mode_mecha", 10: "single_mode_legend",
          11: "single_mode_pioneer", 12: "single_mode_onsen", 13: "single_mode_breeders", 14: "single_mode_ramen"}
# playing_state of a JP career's own screen -> the requests that play it ("" = a choice, see jp_screen)
SCREENS = {16: "arc_race_analyze arc_race_entry arc_race_start arc_race_end arc_race_out", 21: "competition", 22: "competition_live",
           23: "tasting", 24: "tasting_live", 25: "upgrade_race", 26: "", 27: "mecha_live",
           28: "legend_race_entry legend_race_start legend_race_end legend_race_out", 32: "cm_end", 33: "popularity_end",
           34: "check_point", 35: "", 36: "", 37: "check_dug_result", 38: "pioneer_complete", 39: "pioneer_live", 40: "", 41: "",
           42: "onsen_live", 43: "team_review", 44: "", 45: "", 46: "check_point", 47: "finish_team_union_event", 48: "ramen_live"}
DECK, FRIEND = [30028, 30107, 30010, 20002, 20027], {5: 30137, 3: 30052}
SPY = None  # ps_shape_vs_real.py sets this to see every reply


class Broken(Exception):
    pass


def jp_screen(ps, step, cur, m, t):
    """Play a screen only one JP career has."""
    ds, rows = cur["ds"], lambda sql, *a: [tuple(r) for r in m.query(sql, a)]
    if ps == 26:     # Mecha: fill the open chips in order
        from app.scenarios.mecha.master import chip_open
        left, done = ds["tuning_point"], len(ds["upgrade_race_result_array"])
        for c in (c for b in ds["board_info_array"] for c in b["chip_info_array"] if chip_open(c["chip_id"], done)):
            add = min(left, 5 - c["point"])
            c["point"], left = c["point"] + add, left - add
        step("tuning", board_info_array=ds["board_info_array"], current_turn=t)
    elif ps == 35:   # island: one next level per facility, adding up to the plan's cost (or all that is left)
        have, cost = {f["facility_id"]: f["state_id"] for f in ds["facility_info_array"]}, ds["pioneer_info"]["planning_cost"]
        ways = [[(0, 0, 0)] + [(f, *r) for r in rows("SELECT target_state_id, cost FROM single_mode_11_facility_lv_up WHERE current_state_id=?", s)]
                for f, s in have.items()]
        plan = max((p for p in itertools.product(*ways) if sum(x[2] for x in p) <= cost), key=lambda p: sum(x[2] for x in p))
        step("planning", planning_info_array=[{"priority": i + 1, "facility_id": f, "prev_state_id": have[f], "target_state_id": s}
                                              for i, (f, s, _) in enumerate(x for x in plan if x[0])], current_turn=t)
    elif ps == 36:   # hot spring: an open one, and the lowest tool
        onsen = [o["onsen_id"] for o in ds["onsen_info_array"] if o["state"] and o["onsen_id"] not in [1, *ds["dug_onsen_id_array"]]]
        step("select_dig_onsen", onsen_id=onsen[0], item_id=min(ds["dig_effect_info_array"], key=lambda i: i["item_level"])["item_id"], current_turn=t)
    elif ps == 40:   # Beyond Dreams: 5 points a level
        dp, levels = ds["having_enhance_point"], cur["levels"]
        for g in levels:
            add = min(dp // 5, ds["team_sp_level_limit"] - g["level"])
            g["level"], dp = g["level"] + add, dp - 5 * add
        step("team_meeting", enhance_group_level_array=levels, current_turn=t)
    elif ps == 41:
        from app.scenarios.breeders.master import track_programs
        cur["bc"] = track_programs(ds["bc_race_track_id"])[3]   # turf 2400 m, which Special Week can run
        step("select_bc_race", program_id=cur["bc"], current_turn=t)
    elif ps == 44:
        step("member_bc_race", current_turn=t)
        step("race_entry", program_id=cur["bc"], current_turn=t)
    elif ps == 45:   # ramen: the regions of this selection (turn 3, 24, 48)
        region = [r for r, in rows("SELECT DISTINCT region_id FROM single_mode_14_region_feeling WHERE region_select_type=? ORDER BY 1", 1 + (t > 3) + (t > 24))][:3]
        step("region_select_check", region_id_array=region, current_turn=t)
        step("select_region", region_id_array=region, current_turn=t)
        cur["regions"] = region
    else:
        todo, free = SCREENS[ps].split(), cur["home_info"]["available_free_continue_num"]
        for x in todo:
            d = step(x, current_turn=t)
            if x.endswith("race_end") and d["race_reward_info"]["result_rank"] > 1 and free:   # lost: the free retry
                for y in (x[:-3] + "continue", *todo[-3:-1]):
                    step(y, continue_type=1, current_turn=t)


def jp_turn(step, cur, m, rng, t, goals):
    """A JP career's optional actions on the training screen. True when one of them used up the turn."""
    ds, ci, fam = cur["ds"], cur["chara_info"], cur["fam"]
    rows, full = lambda sql, *a: [tuple(r) for r in m.query(sql, a)], lambda k: (ds.get(k) or [])
    if fam == "arc":
        for p in ds["arc_info"]["potential_array"]:
            cost = rows("SELECT global_exp FROM single_mode_arc_potential_level WHERE potential_id=? AND potential_lv=?", p["potential_id"], p["level"] + 1)
            if p["level"] and cost and cost[0][0] <= ds["arc_info"]["global_exp"]:
                step("potential_level_up", potential_level_up_info_array=[{"potential_id": p["potential_id"], "level": p["level"] + 1}], current_turn=t)
                break
        if len(ds["selection_info"]["selection_rival_info_array"]) >= (1 if t in (20, 24, 52, 53, 54) else 5) and not goals and ci["vital"] >= 19:
            step("selection_exec", exec_auto_play_plan_id=0, current_turn=t)
            return True
    elif fam == "sport" and full("item_id_array"):   # turn one of the genres on offer (21xx, 22xx, 23xx) into another
        g = sorted({c["command_id"] // 100 % 10 for c in cur["home_info"]["command_info_array"] if c["command_type"] == 1})
        step("use_item", item_id=6, select_id_1=g[0], select_id_2=g[0] % 3 + 1, select_id_3=0, current_num=len(ds["item_id_array"]), current_turn=t)
    elif fam == "cook":
        for f in ds["facility_info_array"]:
            info = ds["cook_info"]
            if rows("SELECT 1 FROM single_mode_cook_garden_level WHERE facility_id=? AND facility_lv=? AND garden_lv<=? AND coin_num<=?",
                    f["facility_id"], f["facility_level"] + 1, info["garden_level"], info["care_point"]):
                step("facility_level_up", facility_level_up_info_array=[{"facility_id": f["facility_id"], "facility_level": f["facility_level"] + 1}],
                     care_point=info["care_point"], current_turn=t)
                break
        have = {x["material_id"]: x["num"] for x in ds["material_info_array"]}
        for d in full("available_dish_info_array")[::-1] if not ds.get("dish_info") else ():
            if all(have[i] >= k for i, k in rows("SELECT material_id, material_num FROM single_mode_cook_dish_material WHERE material_group_id="
                                                 "(SELECT material_group_id FROM single_mode_cook_dish WHERE id=?)", d["dish_id"])):
                step("cooking", dish_id=d["dish_id"], care_point=ds["cook_info"]["care_point"], current_turn=t)
                break
        if full("unread_flavor_text_id_array"):
            step("flavor_text_read", flavor_text_id_array=ds["unread_flavor_text_id_array"], current_turn=t)
    elif fam == "mecha":
        o = ds["overdrive_info"]
        if (o["remain_num"] or o["is_overdrive_burst"]) and not o["over_drive_state"]:
            step("overdrive", current_turn=t)
    elif fam == "pioneer":
        if t == 5:
            step("priority_facility_save", is_auto_deploy=0, priority_facility_array=[{"priority": 1, "facility_state_id": 101}])
            step("auto_planning_dialog_checked")
        if (ds["shima_training_info"] or {}).get("remain_num") and not goals:
            step("shima_training_exec", exec_auto_play_plan_id=0, current_turn=t)
            return True
    elif fam == "onsen":
        if ds["bathing_info"]["ticket_num"] and not ds["bathing_info"]["onsen_effect_remain_count"]:
            step("bathing", current_turn=t)
        if ds["assistant_command_info"]["is_enable"] and not goals and t % 8 == 0:
            step("assistant_exec", current_turn=t)
            return True
    elif fam == "breeders":
        if t == 5:
            step("change_dress_option", value=1, current_turn=t)
        if t == 69:
            step("bc_race_entry", current_turn=t)
            return True
        if ds["team_sp_training_info"]["stock_num"] and not ds["team_sp_training_info"]["activated_state"] and not goals:
            step("team_sp_training", current_turn=t)
    elif fam == "ramen":
        if t == 5:
            for x in ("uraf_effect_select_event_check", "default_auto_select_save", "auto_select_set_save", "auto_select_set_name_save"):
                step(x, current_turn=t)
        if t >= 73 and not ds["uraf_effect_info"]["uraf_effect_state"]:
            step("uraf_effect_apply", current_turn=t)
        for r in cur["regions"] if 3 <= t <= 72 and cur.get("ate") != t else ():   # held tricks first, then up to two secret ingredients
            held, used = [dict(x) for x in full("feeling_info_array") if x["feeling_id"]], []
            for f, k in rows("SELECT feeling_id, feeling_num FROM single_mode_14_region_feeling WHERE region_id=?", r):
                mine = [x for x in held if x["feeling_id"] == f][:k]
                used += mine + [{"feeling_index": 0, "feeling_id": f}] * (k - len(mine))
            if sum(not u["feeling_index"] for u in used) <= min(2, ds["special_feeling_num"]):
                step("tasting", used_feeling_array=used, current_turn=t)
                cur["ate"] = t
                break
    return False


def play(args):
    scenario, seed = args
    os.environ["UMA_REGION"] = "global" if scenario < 6 else "jp"
    root = tempfile.mkdtemp(prefix="ps_play_")
    os.environ["UMA_DATA_ROOT"] = root
    shutil.copytree(HERE.parent / "server/data", root, dirs_exist_ok=True, ignore=shutil.ignore_patterns("*.db*", "*.sqlite*", "race_param_define*.json"))
    os.environ["UMA_ADMIN_ENABLED"] = "0"
    sys.path.insert(0, str(HERE.parent / "server"))
    errors, said = [], [""]

    class Catch(logging.Handler):
        def emit(self, r):
            if r.levelno >= logging.ERROR or r.exc_info:
                errors.append(self.format(r)[-600:])
            said[0] = r.getMessage()
    from app import config, dispatch, master_data as m, state
    from app.handlers import single_mode_team as s
    config.load = lambda: {}
    logging.getLogger().handlers[:] = [Catch()]
    random.seed(seed)
    rng, vid, fam, n = random.Random(seed), 900000001, FAMILY[scenario], C.Counter()
    trail = []

    def call(ep, **payload):
        name = ep if "/" in ep else f"{fam}/{ep}"
        r = dispatch.handle_decoded(name, {"viewer_id": vid, **payload}, None)
        if SPY:
            SPY(name, r)
        code = (r.get("data_headers") or {}).get("result_code", 1)
        trail.append((name.split("/")[-1], {k: v for k, v in payload.items() if k != "start_chara"}, code))
        n[ep] += 1
        if code != 1:
            raise Broken(f"refused with {code} ({said[0]})")
        return r.get("data") or {}

    cur, numbers = {"fam": fam.split("_")[-1], "ds": {}}, {}

    def step(ep, **payload):
        d = call(ep, **payload)
        for k in ("chara_info", "unchecked_event_array", "home_info", "race_condition_array", "venus_data_set"):
            if d.get(k) is not None:
                cur[k] = d[k]
        for c in (d.get("home_info") or {}).get("command_info_array") or ():   # JP leaves the numbers out mid-turn: the client keeps its own
            key = cur["chara_info"]["turn"], c["command_id"]
            if c["params_inc_dec_info_array"] is None:
                c["params_inc_dec_info_array"] = numbers.get(key)
            numbers[key] = c["params_inc_dec_info_array"]
        cur["ds"].update(d.get(cur["fam"] + "_data_set") or {})
        for k in ("breeders_data_set_start", "breeders_data_set_team_meeting"):
            if d.get(k):
                cur["levels"] = d[k]["enhance_group_array"]
        if ep.endswith("race_end"):
            cur["complete"] = cur["chara_info"]["state"] == 3
        return d
    try:
        dispatch.handle_decoded("tool/start_session", {"viewer_id": vid}, None)
        dispatch.handle_decoded("load/index", {"viewer_id": vid}, None)
        full = state.get_state(vid) or {}
        full[s.collection.SUPPORT_CARD_KEY] = [{"support_card_id": c, "limit_break_count": 4, "exp": 10 ** 7, "viewer_id": vid} for c in DECK]
        state.save_state(vid, full)
        d = step("start", current_money=10 ** 6, use_tp=30, start_chara={
            "card_id": 100101, "support_card_ids": DECK, "friend_support_card_info": {"viewer_id": 0, "support_card_id": FRIEND.get(scenario, 30111)},
            "succession_trained_chara_id_1": 0, "succession_trained_chara_id_2": 0, "scenario_id": scenario,
            "rental_succession_trained_chara": {"viewer_id": 0, "trained_chara_id": 0}, "select_deck_id": 1,
            "selected_difficulty_info": {"difficulty_id": 0, "difficulty": 0, "is_boost": 0}})
        if "chara_info" not in cur:
            cur.update({k: v for k, v in (d.get("single_mode_start_common") or {}).items() if v is not None})
        fans = cur["chara_info"]["fans"]
        if seed % 2:
            full = state.get_state(vid)
            for k in ("speed", "stamina", "power", "guts", "wiz"):
                full[s.STATE_KEY]["data"]["chara_info"][k] += 600 if seed % 4 == 1 else 1000
            state.save_state(vid, full)
        for _ in range(3000):
            ci, ev = cur["chara_info"], cur.get("unchecked_event_array") or []
            t, ps = ci["turn"], ci["playing_state"]
            if ps in SCREENS and not (ev and ps == 44):   # 44: the race day's own scene comes first
                jp_screen(ps, step, cur, m, t)
            elif ev:
                e = ev[0]
                ch = (e.get("event_contents_info") or {}).get("choice_array") or []
                cur["unchecked_event_array"] = []
                if cur["ds"].get("obtainable_buff_id_array"):   # Twinkle Legends: the buff is picked before its event is answered
                    new, held = cur["ds"].pop("obtainable_buff_id_array")[0], [b["buff_id"] for b in cur["ds"]["buff_info_array"]]
                    if len(held) < 10:
                        step("select_buff", buff_id=new, current_turn=t)
                    else:
                        step("exchange_buff", before_buff_id=held[0], after_buff_id=new, current_turn=t)
                if e["event_id"] and len(ch) > 1:
                    step("check_event", event_id=e["event_id"], chara_id=e.get("chara_id", 0), choice_number=rng.randint(1, len(ch)), current_turn=t)
                else:
                    step("check_event", event_id=e["event_id"], chara_id=e.get("chara_id", 0), choice_number=0, current_turn=t)
            elif ci["state"] in (2, 3) and ps == 5:
                break
            elif ps == 2:
                step("race_start", is_short=1, current_turn=t)
                got = step("race_end", current_turn=t)["race_reward_info"]
                full = state.get_state(vid)
                if s._continue_counts(full)["available_free_continue_num"] and not n["continue"] \
                        and s._continue_offered(ci, full[s.RACE_CTX_KEY], full[s.STATE_KEY]["data"]["race_history"]):
                    step("continue", continue_type=1, current_turn=t)      # one lost race a career is run again
                    step("race_start", is_short=1, current_turn=t)
                    got = step("race_end", current_turn=t)["race_reward_info"]
                n["fans gained"] += got["gained_fans"]
                n["races won"] += got["result_rank"] == 1
                step("race_out", current_turn=t)
            elif ps == 12 and scenario == 5:
                for x in ("entry", "start", "end", "out"):
                    step(f"venus_race_{x}", current_turn=t)
            elif ps == 7 and scenario == 2:
                teams = (step("opponent_list", current_turn=t).get("team_data_set") or {}).get("opponent_info_array") or []
                step("team_edit", team_data_array=[], current_turn=t)
                step("team_race_start", team_race_set_id=teams[-1]["team_race_set_id"] if teams else 0, current_turn=t)
                step("team_race_end", current_turn=t)
                step("team_race_out", current_turn=t)
            elif ps == 10 and scenario == 3:
                step("live_start", current_turn=t)
            elif ps != 1:
                raise Broken(f"no idea what to do in playing_state {ps}")
            else:
                goals = [r["program_id"] for r in cur.get("race_condition_array") or []
                         if t not in ((74, 75, 76, 77) if scenario == 5 else (75, 77))   # these list the finals too
                         and s._is_goal_race(ci, r["program_id"], t, ())]
                cmds = [c for c in cur["home_info"]["command_info_array"] if c["is_enable"]]
                if {c["command_type"] for c in cmds} == {4} and not goals:   # nothing but the race: Grand Masters' final
                    goals = [r["program_id"] for r in cur["race_condition_array"]]
                if scenario == 4 and not goals and t > 12 and t % 2 and ci["vital"] >= 30 and t < 73:   # result points
                    goals = sorted((r["program_id"] for r in cur.get("race_condition_array") or []),
                                   key=lambda p: (s._race_grade_of(p) or 999, p))[:1]
                tips = [m.query_one("SELECT id FROM skill_data WHERE group_id=? AND rarity=? AND group_rate=1", (x["group_id"], x["rarity"]))
                        for x in ci.get("skill_tips_array") or [] if x["rarity"] == 1]
                buy = [x["id"] for x in tips if x and x["id"] not in {k["skill_id"] for k in ci["skill_array"]}]
                if ci["skill_point"] >= 250 and buy:
                    step("gain_skills", gain_skill_info_array=[{"skill_id": buy[0], "level": 1}], current_turn=t)
                    ci["skill_array"].append({"skill_id": buy[0], "level": 1})
                    ci["skill_point"] -= 250
                if scenario > 5:
                    if jp_turn(step, cur, m, rng, t, goals):
                        continue
                    ci, cmds = cur["chara_info"], [c for c in cur["home_info"]["command_info_array"] if c["is_enable"]]
                venus = cur.get("venus_data_set") or {}
                if any(x["spirit_num"] == 15 for x in venus.get("spirit_info_array") or ()) and not venus["venus_spirit_active_effect_info_array"]:
                    ci = step("spirit_use", current_turn=t)["chara_info"]   # the Goddess' Wisdom is ready
                    cmds = [c for c in cur["home_info"]["command_info_array"] if c["is_enable"]]
                if goals:
                    step("race_entry", program_id=goals[0], current_turn=t)
                elif any(c["command_type"] == 8 for c in cmds):
                    step("exec_command", command_type=8, command_id=801, command_group_id=0, select_id=0, current_turn=t, current_vital=ci["vital"])
                elif ci["vital"] < 45 and any(c["command_type"] == 7 for c in cmds):
                    c = next(c for c in cmds if c["command_type"] == 7)
                    step("exec_command", command_type=7, command_id=c["command_id"], command_group_id=0, select_id=0, current_turn=t, current_vital=ci["vital"])
                else:
                    c = max((c for c in cmds if c["command_type"] == 1), key=lambda c: rng.random() + (1 - c["failure_rate"] / 50)
                            * sum(p["value"] for p in c["params_inc_dec_info_array"] if p["target_type"] < 6)
                            + (scenario > 5) * 12 * len(c["training_partner_array"]))   # company fills the JP careers' own gauges
                    step("exec_command", command_type=1, command_id=c["command_id"], command_group_id=0, select_id=0, current_turn=t, current_vital=ci["vital"])
        ci = cur["chara_info"]
        if scenario > 5:
            step("factor_order_load")
            step("factor_select", is_force_delete=False, current_turn=ci["turn"], factor_lottery_id=1)
        had = {i: s.shop.item_count(state.get_state(vid), i) for i in (59, 110)}
        end = call("finish", is_force_delete=False, current_turn=ci["turn"], factor_lottery_id=1)["single_mode_finish_common"]
        paid = {i["item_id"]: i["number"] for i in end["reward_item_info"]["add_item_list"]}
        if scenario < 6 and paid != {i: s.shop.item_count(state.get_state(vid), i) - k for i, k in had.items()} \
                or (end["chara_info"]["state"], end["chara_info"]["playing_state"]) != (4, 11):
            raise Broken(f"finish: shows {paid} but does not pay it, or the career is not closed (state 4, playing_state 11)")
        new = next(t for t in end["trained_chara"] if t["trained_chara_id"] == end["trained_chara_id"])
        if 92 not in new["nickname_id_array"] or not new["nickname_id"]:      # 92: "Run in a Make Debut race"
            raise Broken(f"finish: the veteran has the epithets {new['nickname_id_array']} and wears {new['nickname_id']}")
        n["career fans"] = ci["fans"] - fans
        why = "" if not errors else "server error"
        if scenario > 5:
            from app import scenarios
            n["own"] = {k: n[k] for k in scenarios.get(scenario).extra_endpoints()}
            if cur["complete"] and ci["state"] != 3:
                why = "won its last race, then played the failed-goal ending"
    except Exception as e:
        why = f"{type(e).__name__}: {e}"
        if not isinstance(e, Broken):
            errors.insert(0, traceback.format_exc()[-900:])
    shutil.rmtree(root, ignore_errors=True)
    return scenario, seed, cur.get("chara_info", {}).get("turn"), why, n, trail[-6:], errors[:2]


if __name__ == "__main__":
    careers, bad = int(sys.argv[1]) if len(sys.argv) > 1 else 2, 0
    wanted = [int(a) for a in sys.argv[2:]] or [1, 2, 3, 4, 5]
    with Pool(10, maxtasksperchild=1) as pool:
        for sc, seed, turn, why, n, trail, errors in pool.imap(play, [(sc, i) for sc in wanted for i in range(careers)], chunksize=1):
            print(f"{FAMILY[sc]:18} career {seed}: {'OK' if not why else 'BROKEN ' + why} at turn {turn}, {sum(v for k, v in n.items() if ' ' not in k and k != 'own')} requests, "
                  f"{n['race_end']} races, {n['races won']} won, {n['career fans']} fans")
            if n["own"]:
                print("   own requests:", ", ".join(f"{k} {v}" for k, v in n["own"].items()))
            if why:
                bad += 1
                print("   last requests:", *trail, sep="\n     ")
                print(*errors, sep="\n")
    sys.exit(bool(bad))
