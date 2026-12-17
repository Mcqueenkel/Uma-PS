"""Play whole careers through the server's own request pipeline, start to finish.

    python -X utf8 tools/ps_playthrough.py [careers per scenario] [scenario ids, default 1 2 3 4 5]

Needs the race engine and course data, which the launcher builds on the server's first start.

Every request goes through dispatch.handle_decoded, the code the running server uses behind its
encryption layer, against a throwaway data folder. Exits 1 on a refused request, a server exception
or a career that does not reach its finish screen. Odd-numbered careers get a
stat head start so the wins, finals and endings run too; even ones mostly fail a goal. ponytail:
takes the training with the biggest gain, rests when tired, uses the infirmary, buys skills; no
shop, songs or outings, and optional races only in Trackblazer.
"""
import collections as C, logging, os, random, shutil, sys, tempfile, traceback
from multiprocessing import Pool
from pathlib import Path

HERE = Path(__file__).resolve().parent
FAMILY = {1: "single_mode", 2: "single_mode_team", 3: "single_mode_live", 4: "single_mode_free", 5: "single_mode_venus"}
DECK, FRIEND = [30028, 30107, 30010, 20002, 20027], {5: 30137, 3: 30052}


class Broken(Exception):
    pass


def play(args):
    scenario, seed = args
    os.environ["UMA_REGION"] = "jp" if scenario == 5 else "global"
    root = tempfile.mkdtemp(prefix="ps_play_")
    os.environ["UMA_DATA_ROOT"] = root
    shutil.copytree(HERE.parent / "server/data", root, dirs_exist_ok=True, ignore=shutil.ignore_patterns("*.db*", "*.sqlite*", "race_param_define*.json"))
    os.environ["UMA_ADMIN_ENABLED"] = "0"
    sys.path.insert(0, str(HERE.parent / "server"))
    errors = []

    class Catch(logging.Handler):
        def emit(self, r):
            if r.levelno >= logging.ERROR or r.exc_info:
                errors.append(self.format(r)[-600:])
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
        code = (r.get("data_headers") or {}).get("result_code", 1)
        trail.append((name.split("/")[-1], {k: v for k, v in payload.items() if k != "start_chara"}, code))
        n[ep] += 1
        if code != 1:
            raise Broken(f"refused with {code}")
        return r.get("data") or {}

    cur = {}

    def step(ep, **payload):
        d = call(ep, **payload)
        for k in ("chara_info", "unchecked_event_array", "home_info", "race_condition_array"):
            if d.get(k) is not None:
                cur[k] = d[k]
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
            if ev:
                e = ev[0]
                ch = (e.get("event_contents_info") or {}).get("choice_array") or []
                cur["unchecked_event_array"] = []
                if e["event_id"] and len(ch) > 1:
                    step("check_event", event_id=e["event_id"], chara_id=e.get("chara_id", 0), choice_number=rng.randint(1, len(ch)), current_turn=t)
                else:
                    step("check_event", event_id=e["event_id"], chara_id=e.get("chara_id", 0), choice_number=0, current_turn=t)
            elif ci["state"] in (2, 3) and ps == 5:
                break
            elif ps == 2:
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
                         if t not in (75, 77) and s._is_goal_race(ci, r["program_id"], t, ())]   # 75 / 77 list the finals too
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
                if goals:
                    step("race_entry", program_id=goals[0], current_turn=t)
                elif any(c["command_type"] == 8 for c in cmds):
                    step("exec_command", command_type=8, command_id=801, command_group_id=0, select_id=0, current_turn=t, current_vital=ci["vital"])
                elif ci["vital"] < 45 and any(c["command_type"] == 7 for c in cmds):
                    c = next(c for c in cmds if c["command_type"] == 7)
                    step("exec_command", command_type=7, command_id=c["command_id"], command_group_id=0, select_id=0, current_turn=t, current_vital=ci["vital"])
                else:
                    c = max((c for c in cmds if c["command_type"] == 1), key=lambda c: rng.random() + (1 - c["failure_rate"] / 50)
                            * sum(p["value"] for p in c["params_inc_dec_info_array"] if p["target_type"] < 6))
                    step("exec_command", command_type=1, command_id=c["command_id"], command_group_id=0, select_id=0, current_turn=t, current_vital=ci["vital"])
        ci = cur["chara_info"]
        step("finish", is_force_delete=False, current_turn=ci["turn"], factor_lottery_id=1)
        n["career fans"] = ci["fans"] - fans
        why = "" if not errors else "server error"
    except Exception as e:
        why = f"{type(e).__name__}: {e}"
        if not isinstance(e, Broken):
            errors.insert(0, traceback.format_exc()[-900:])
    shutil.rmtree(root, ignore_errors=True)
    return scenario, seed, cur.get("chara_info", {}).get("turn"), why, n, trail[-6:], errors[:2]


if __name__ == "__main__":
    careers, bad = int(sys.argv[1]) if len(sys.argv) > 1 else 2, 0
    wanted = [int(a) for a in sys.argv[2:]] or list(FAMILY)
    with Pool(10, maxtasksperchild=1) as pool:
        for sc, seed, turn, why, n, trail, errors in pool.imap(play, [(sc, i) for sc in wanted for i in range(careers)], chunksize=1):
            print(f"{FAMILY[sc]:18} career {seed}: {'OK' if not why else 'BROKEN ' + why} at turn {turn}, {sum(v for k, v in n.items() if ' ' not in k)} requests, "
                  f"{n['race_end']} races, {n['races won']} won, {n['career fans']} fans")
            if why:
                bad += 1
                print("   last requests:", *trail, sep="\n     ")
                print(*errors, sep="\n")
    sys.exit(bool(bad))
