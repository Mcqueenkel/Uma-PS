"""Reply shape: plays one career per scenario 1-5 and looks at every reply for the fields the real
server sends in it, plus the rules behind those fields, measured on the recordings themselves."""
import sys
from multiprocessing import Pool
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
if __name__ != "__mp_main__":       # a worker plays in its own data folder, which is fixed when `app` is imported
    from common import *


def horses(data):
    """The player's horse of every race field in a reply (Grand Masters keeps a second one)."""
    for part in (data, data.get("venus_data_set") or {}):
        field = (part.get("race_start_info") or {}).get("race_horse_data")
        if field:
            yield next((h for h in field if h.get("viewer_id")), {})


def veterans(data):
    """(where, its keys) of every veteran a finish reply holds."""
    common = data.get("single_mode_finish_common") or {}
    for t in common.get("trained_chara") or ():
        yield "finish trained_chara", str(sorted(t))
    for t in common.get("directory_card_array") or ():
        yield "finish directory trained_chara", str(sorted(t["trained_chara"]))


def events(data):
    return [e for e in data.get("unchecked_event_array") or () if isinstance(e, dict)]


def who(e, data):
    """Whose event it is: 0 for nobody, True for the trainee, else another character's id."""
    own = ((data.get("chara_info") or {}).get("card_id") or 0) // 100
    return (own and e["chara_id"] == own) or e["chara_id"]


def played(scenario):
    """{check name: [good, seen]} over every reply of one career."""
    import ps_playthrough as p
    seen, shown, runs, had, was, kinds, family, whose = {}, [], [0], [], {}, set(), p.FAMILY[scenario], set()

    def note(name, good):
        s = seen.setdefault(name, [0, 0])
        s[0] += bool(good)
        s[1] += 1

    def look(ep, reply):
        data, ep = reply.get("data"), ep.split("/")[-1]
        if not isinstance(data, dict):
            return
        if ep == "start":           # a title earned from here on is unread until honor/index
            from app.handlers import user_profile
            user_profile.grant_honor(900000001, 100201)
            common = data["single_mode_start_common"]
            note("a start hands over no borrowed veterans", common["add_trained_chara_array"] == [] and "add_trained_chara_array" not in data)
            drawn[:] = common["race_random_program_array"]
            note("the November draw: two groups, turn 45 then 69, each trio ascending", groups(drawn) and "race_random_program_array" not in data)
        if data.get("race_condition_array") and data.get("chara_info", {}).get("turn") in (45, 69):
            listed = november(data, drawn)
            if listed is not None:
                note("  and the race list of those turns names the drawn trio, in id order", listed)
        if data.get("venus_data_set") and (data.get("single_mode_start_common") or data).get("chara_info"):
            note("Grand Masters: the goddesses appear on turn 3", goddesses(data))
            if ep != "start" and data["chara_info"]["playing_state"] in (12, 13):
                race = data["venus_data_set"]["race_start_info"] or {}
                others = race.get("race_horse_data", [])[1:]
                if ep == "venus_race_entry":
                    note("  and is the one she then enters", (race["random_seed"], others) == day[0])
                else:
                    note("the goddess race stands ready on its own day", others and data["venus_data_set"]["race_scenario"] is None)
                day[0] = race.get("random_seed"), others
        if ep not in ("start", "finish"):
            new = reply["data_headers"]["notifications"]
            note("an unread title is in every reply's notifications", list(new) == ["new_honor_data_array"]
                 and [list(h) for h in new["new_honor_data_array"]] == [["honor_id", "create_time"]])
        if ep == "check_event":
            note("check_event names the story branch it played", type(data.get("select_index")) is int)
            if len(shown) == 1:
                note("one-choice event: its reply repeats the branch it showed", data.get("select_index") == shown[0]["select_index"])
        shown[:] = next((e["event_contents_info"]["choice_array"] for e in events(data) if e.get("event_contents_info")), ())
        for e in events(data):
            note("an event names its character, 0 for none", type(e["chara_id"]) is int)
            whose.add((e["story_id"], who(e, data)))
            arr = (e.get("event_contents_info") or {}).get("choice_array") or ()
            if len(arr) > 1:
                note("a choice does not give its outcome away", all(c["select_index"] == 1 for c in arr))
        for e in [data.get("race_start_info"), (data.get("venus_data_set") or {}).get("race_start_info")]:
            if e:
                note("race_start_info has no sub_weather", "sub_weather" not in e)
                mine = e["race_horse_data"][0]
                note("the player's horse is this account's, the others nobody's", mine["viewer_id"] == reply["data_headers"]["viewer_id"]
                     and mine["owner_viewer_id"] == 0 and all(h["viewer_id"] == 0 for h in e["race_horse_data"][1:]))
        if data.get("chara_info"):
            held, ids = {s["skill_id"] for s in (was.get("chara_info") or {}).get("skill_array") or ()}, [s["skill_id"] for s in data["chara_info"]["skill_array"]]
            old = [i for i in ids if i in held]
            note("her skills go out by id, the ones just added last", ids[:len(old)] == sorted(old))
            names = data["chara_info"]["nickname_id_array"]
            note("epithets of the running career: sorted, never fewer", names == sorted(names) and set(names) >= set(had))
            had[:] = names
            if ep == "race_end" and data["race_reward_info"]["result_rank"] == 1:
                from app.handlers.single_mode_team import _race_grade_of
                if _race_grade_of(data["race_history"][-1]["program_id"]) == 100:
                    note("  G1 Winner is there after a won G1", 130 in names)
        kinds.update(veterans(data))
        did = data.get("command_result") or {}
        cmd = next((c for c in (was.get("home_info") or {}).get("command_info_array") or () if c["command_type"] == 1
                    and c["command_id"] == did.get("command_id")), None) if ep == "exec_command" else None
        if cmd and did["result_state"] == 2:
            from app.event_engine import _NPC_BOND_CHARAS, card_chara_id
            old = was["chara_info"]
            deck = {c["position"]: card_chara_id(c["support_card_id"]) for c in old["support_card_array"]}
            full = {e["target_id"] for e in old["evaluation_info_array"] if e["evaluation"] == 100}
            want = [deck.get(p) or _NPC_BOND_CHARAS.get(p, p) for p in cmd["training_partner_array"] if p in full]
            note("training names the partners whose bond is full", data["not_up_parameter_info"]["evaluation_chara_id_array"] == want)
            if old["vital"] >= old["max_vital"]:
                rest = any(p["target_type"] == 10 and p["value"] > 0 for p in cmd["params_inc_dec_info_array"])
                note("  and a full energy bar", (6 in data["not_up_parameter_info"]["status_type_array"]) == rest)
        if data.get("free_data_set"):
            note("Trackblazer: a Climax leg lists its places alone", all(set(r) == {"turn", "program_id", "race_result_array"}
                 for r in data["free_data_set"]["twinkle_race_npc_result_array"]))
            if ep == "race_end":
                note("  and a race that pays no coins says so", ("gained_coin_num" in data["race_reward_info"])
                     == (data["free_data_set"]["gained_coin_num"] == 0))
        runs[0] += ep == "race_end" or ep == "venus_race_end" and data["chara_info"]["turn"] > 24
        if ep == "race_entry" and scenario == 1:
            note("URA's race_entry carries ura_data_set", len((data.get("ura_data_set") or {}).get("evaluation_info_array") or ()) >= 6)
        if data.get("reward_summary_info"):
            kinds.add(("reward_summary_info", str(sorted(data["reward_summary_info"]))))
        if ep == "race_end" and scenario == 3 and data["chara_info"]["turn"] == 78:       # one career loses its last final
            from app import state
            from app.handlers.single_mode_team import RACE_CTX_KEY
            full = state.get_state(900000001)
            full[RACE_CTX_KEY]["won"] = False
            state.save_state(900000001, full)
        if ep == "race_end":
            from app.handlers.trained_chara import _win_saddles_from_results as saddles
            note("  and lists the saddles of this career", data["win_saddle_id_array"] == saddles(data["race_history"]))
            note("race_end keeps the turn's own training screen", data["home_info"]["command_info_array"] == was["home_info"]["command_info_array"])
            was["raced"] = data["chara_info"]["turn"]
        if ep == "team_race_start":
            field = [h for r in data["team_data_set"]["race_result_array"] for h in r["race_horse_data_array"]]
            mine = [h for h in field if h["race_result_array"]]
            note("the team race lists her earlier races too", len(mine) == 1 and len(mine[0]["race_result_array"]) == runs[0]
                 and mine[0]["single_mode_chara_id"] == mine[0]["chara_id"])
            for r in mine[0]["race_result_array"] if mine else ():
                kinds.add(("race_result_array", str(sorted((k, type(v).__name__) for k, v in r.items()))))
        if ep in ("race_entry", "venus_race_entry"):
            from app.handlers.trained_chara import _win_saddles_from_results as saddles
            me = list(horses(data))[-1]
            # a goddess paddock leaves out the race run earlier that same turn (real: 636 of 636)
            note("the paddock lists her earlier races", len(me["race_result_array"]) == runs[0]
                 - (ep == "venus_race_entry" and was.get("raced") == data["chara_info"]["turn"]))
            note("  and her wins and saddles", me["single_mode_win_count"] == sum(r["result_rank"] == 1 for r in me["race_result_array"])
                 and me["win_saddle_id_array"] == saddles(me["race_result_array"]))
            for r in me["race_result_array"]:
                kinds.add(("race_result_array", str(sorted((k, type(v).__name__) for k, v in r.items()))))
        if data.get("home_info") and data.get("chara_info"):
            now = data["home_info"]["command_info_array"]
            stands = [[(c["command_id"], c["is_enable"], c["level"], c["training_partner_array"]) for c in z]
                      for z in (now, (was.get("home_info") or {}).get("command_info_array") or ())]
            if ep in ("exec_command", "race_out") and data["chara_info"]["turn"] == was["chara_info"]["turn"]:
                note("the played turn keeps its own training screen", stands[0] == stands[1])
            ura = data.get("ura_data_set")
            if ura and any(e["target_id"] == 2001 for e in was.get("rows") or ()):
                meek = [c["command_id"] for c in now if 2001 in c["training_partner_array"]]
                duel = [c["command_id"] for c in ura["command_info_array"] if c["versus_event_partner_id"]]
                note("Happy Meek: one place, one row, her level never falls, none on a locked day",
                     len(meek) <= any(c["is_enable"] for c in now[:5]) and duel in ([], meek)
                     and any(e["target_id"] == 2001 for e in ura["evaluation_info_array"])
                     and ura["versus_level"] >= was["level"])
            if ura:
                was.update(rows=ura["evaluation_info_array"], level=ura["versus_level"])
        was.update({k: data[k] for k in ("chara_info", "home_info") if data.get(k)})
        # Requests the test bot never makes.
        from app import dispatch
        ask = lambda name, **kw: dispatch.handle_decoded(f"{family}/{name}", {"viewer_id": 900000001, **kw}, None)
        for e in events(data)[:1]:
            named = {101: 3001, 102: 3002, 104: 3004}.get(e["story_id"] % 1000) if e["story_id"] // 10 ** 8 == 5 else None
            if named:
                note("New Year and the summer camp go out under their own event_id", e["event_id"] == named)
            arr = (e.get("event_contents_info") or {}).get("choice_array") or ()
            if len(arr) > 1 and e["event_id"] <= 20000:       # the only ones asked for in 7,332 recordings (and the duel)
                got = ask("get_choice_reward", event_id=e["event_id"]).get("data") or {}
                note("every choice has its reward preview", len({r["select_index"] for r in got.get("choice_reward_array") or ()}) == len(arr))
        if ep in ("check_event", "race_entry") and data["chara_info"]["turn"] % 6 == 0:
            got = ask("load").get("data") or {}
            common = got.get("single_mode_load_common") or {}
            note("a reload holds the career twice, the same both times", common and all(common[k] == got[k] for k in common if k in got)
                 and common["chara_info"]["turn"] == data["chara_info"]["turn"])
            note("  and repeats the November draw", got.get("race_random_program_array") == common.get("race_random_program_array") == drawn)
            if scenario == 5 and data["chara_info"]["playing_state"] != 12:
                note("  and says [] and '' where no goddess race is on", idle(got))
            if scenario != 5 or data["chara_info"]["turn"] not in (24, 48, 72):      # no recording of a reload after a goddess race
                note("  and names this turn's race, entered or run, or none", common and raced(got))
                note("race_start_info has no sub_weather", "sub_weather" not in (got.get("race_start_info") or ()))
        if ep == "check_event" and data["chara_info"]["turn"] == 30 and data["chara_info"]["playing_state"] == 1 and not events(data):
            got = ask("minigame_end", result={"result_state": 1, "result_value": 0, "result_detail_array": None}, current_turn=30)["data"]
            note("the crane game ends on the outcome alone", crane(got, 1, scenario))
            ask("check_event", event_id=6005, chara_id=got["unchecked_event_array"][0]["chara_id"], choice_number=0, current_turn=30)
        if ep == "race_entry" and "style" not in was:
            was["style"] = data["race_start_info"]["race_horse_data"][0]["running_style"]
            note("a running-style pick is answered without data", "data" not in ask("change_running_style", running_style=was["style"],
                 program_id=data["race_start_info"]["program_id"], current_turn=data["chara_info"]["turn"]))
        if ep == "race_start" and not retried[0]:
            from app import state
            from app.handlers.single_mode_team import RACE_CTX_KEY, STATE_KEY, _continue_offered
            full = state.get_state(900000001)
            race = full[RACE_CTX_KEY]
            if _continue_offered(was["chara_info"], race, full[STATE_KEY]["data"]["race_history"]
                                 + [race | {"result_rank": race["player_finish_order"]}]):
                # The client asks once the race it was just sent is lost, before race_end (real: 360 of 360).
                retried[0], d = True, ask("continue", continue_type=1, current_turn=was["chara_info"]["turn"])["data"]
                note("a free retry says user_item null and re-enters the paddock", d["user_item"] is None and d["chara_info"]["playing_state"] == 2
                     and set(d) == {"chara_info", "home_info", "race_start_info", "unchecked_event_array", "user_item", DATA_SET[scenario]})
                # real: open exactly when the race_entry's was, 187 of 187 (its numbers differ in 117: not looked into)
                note("  on the training screen the race was entered from", [(c["command_id"], c["is_enable"], c["level"],
                     c["training_partner_array"]) for c in d["home_info"]["command_info_array"]] == [(c["command_id"], c["is_enable"],
                     c["level"], c["training_partner_array"]) for c in was["home_info"]["command_info_array"]])
                ask("race_start", is_short=1, current_turn=was["chara_info"]["turn"])
    p.SPY = look
    drawn, retried, day = [], [False], [None]
    note("career plays through", not p.play((scenario, 1))[3])
    return seen, kinds, whose


DATA_SET = {1: "ura_data_set", 2: "team_data_set", 3: "live_data_set", 4: "free_data_set", 5: "venus_data_set"}


def groups(drawn):
    """race_random_program_array as the real server rolls it: two different variant groups, turn 45's trio then 69's, ascending."""
    from app import master_data
    trios = [[r["program_id"] for r in drawn if r["turn"] == t] for t in (45, 69)]
    return ([r["turn"] for r in drawn] == [45] * 3 + [69] * 3 and all(t == sorted(t) for t in trios)
            and len({master_data.query_one("SELECT random_group_id g FROM single_mode_program WHERE id=?", (t[0],))["g"] for t in trios}) == 2)


def starts():
    """The real starts and finishes against the rules behind their fields."""
    from app import event_engine
    from app.handlers.single_mode_team import _race_reward_campaigns
    n = ok = lent = 0
    for path in sorted(glob.glob(str(LIB / "single_mode*/start*.jsonl"))):
        for line in open(path, encoding="utf-8", errors="ignore"):
            packet = json.loads(line)["data"]
            if "payload" in packet:             # the request, one line before its reply
                rented = bool(packet["payload"]["start_chara"]["rental_succession_trained_chara"]["trained_chara_id"])
            elif isinstance(packet.get("data"), dict):
                common = packet["data"]["single_mode_start_common"]
                n, ok = n + 1, ok + groups(common["race_random_program_array"])
                lent += len(common["add_trained_chara_array"]) == 3 * rented     # a rented parent comes with her two
    check("every real start: the November draw's rule", ok, n)
    check("  and veterans are handed over with a rented parent only", lent, n)
    n = ok = 0
    for ts, d in replies("single_mode*/finish*.jsonl"):
        common = d["single_mode_finish_common"]
        n, ok = n + 1, ok + (_race_reward_campaigns(common["chara_info"]["scenario_id"], int(ts), "(1, 11)")[0] == common["campaign_id_array"])
    check("finish names the career campaigns running at the time", ok, n)
    n = ok = 0
    for _ts, d in replies("single_mode*/minigame_end*.jsonl"):
        n, ok = n + 1, ok + crane(d, 1)
    check("every real crane game ends on the outcome alone", ok, n)
    n = ok = 0
    for _ts, d in replies("single_mode_venus/[cesl][hxto]*.jsonl", "venus_chara_info_array"):
        if (d.get("single_mode_start_common") or d).get("chara_info"):
            n, ok = n + 1, ok + goddesses(d)
    check("Grand Masters: no goddess rows before turn 3, all three from it on", ok, n)
    day, n, ok, m, same = {}, 0, 0, 0, 0
    for ep in ("check_event", "gain_skills", "venus_race_entry"):
        for _ts, d in replies(f"single_mode_venus/{ep}*.jsonl", '"playing_state": 12', '"playing_state": 13'):
            me, race = d["chara_info"], d["venus_data_set"]["race_start_info"]
            key = me["single_mode_chara_id"], me["card_id"], me["turn"]
            field = race and (race["random_seed"], [{k: v for k, v in h.items() if not k.startswith("popularity")}
                                                    for h in race["race_horse_data"] if not h["viewer_id"]])
            if me["playing_state"] == 12:
                n, ok, day[key] = n + 1, ok + bool(race), field
            elif key in day:
                m, same = m + 1, same + (day[key] == field)
    check("the goddess race stands ready on its own day", ok, n)
    check("  and is the one she then enters, seed and field", same, m)
    n = ok = m = named = v = none = inorder = 0
    for _ts, d in replies("single_mode*/load*.jsonl"):
        if "venus_data_set" in d:
            v, none = v + 1, none + idle(d)
        listed = november(d, d["race_random_program_array"]) if d["chara_info"]["turn"] in (45, 69) else None
        n, ok = n + (listed is not None), ok + bool(listed)
        m, named = m + 1, named + raced(d)
        ids = [s["skill_id"] for s in d["chara_info"]["skill_array"]]
        inorder += ids == sorted(ids)
    check("a real November race list names the drawn trio, in id order", ok, n)
    check("every real reload names its turn's race, entered or run, or none", named, m)
    check("  and lists her skills by id", inorder, m)
    check("  and says [] and '' where no goddess race is on", none, v)
    n = ok = 0
    for path in sorted(glob.glob(str(LIB / "single_mode*/check_event*.jsonl"))):
        shown = asked = None        # the reply that showed an event, then the request that answered it
        for line in open(path, encoding="utf-8", errors="ignore"):
            if '"REQ"' in line[:80]:
                asked = line
            elif '"unsupported_evaluation_chara_id_array": [' in line and '"unsupported_evaluation_chara_id_array": []' not in line and shown:
                was, d = json.loads(shown)["data"]["data"], json.loads(line)["data"]["data"]
                ask = json.loads(asked)["data"]["payload"]
                e = next((e for e in was.get("unchecked_event_array") or () if e["event_id"] == ask["event_id"]), None)
                event = e and event_engine.resolve(e["story_id"], event_engine.event_title(e["story_id"]), was["chara_info"]["card_id"])
                giver = event_engine.source_default_chara("support", event_engine._support_card_of(e["story_id"])) if event else None
                rows = [r for r in event_engine.choice_reward_array(event, was["chara_info"], giver) if r["select_index"] == max(1, ask["choice_number"])] if event else ()
                if len(rows) >= d["select_index"]:      # an event and branch our table knows
                    ours = event_engine.not_up_info(rows[d["select_index"] - 1]["gain_param_array"], was["chara_info"])
                    n, ok = n + 1, ok + (ours.get("unsupported_evaluation_chara_id_array") == d["not_up_parameter_info"]["unsupported_evaluation_chara_id_array"])
            if '"RES"' in line[:80]:
                shown = line
    check("a bond with someone outside the deck is named, not raised", ok, n)
    n = ok = 0
    for _ts, d in replies("single_mode*/continue*.jsonl"):
        n, ok = n + 1, ok + (len(d) == 6 and "user_item" in d and d["chara_info"]["playing_state"] == 2
                            and DATA_SET[d["chara_info"]["scenario_id"]] in d)
    check("every real retry: six fields, user_item and the scenario's data set among them", ok, n)
    n = ok = 0
    for path in glob.glob(str(LIB / "single_mode*/change_running_style*.jsonl")):
        for line in open(path, encoding="utf-8", errors="ignore"):
            if '"RES"' in line[:80]:
                n, ok = n + 1, ok + ("data" not in json.loads(line)["data"])
    check("a running-style pick is answered without data", ok, n)


def goddesses(data):
    """Grand Masters: no goddess rows on turns 1 and 2, all three from turn 3 on."""
    turn = (data.get("single_mode_start_common") or data)["chara_info"]["turn"]
    return len(data["venus_data_set"]["venus_chara_info_array"]) == (3 if turn >= 3 else 0)


def idle(data):
    """A Grand Masters reload with no goddess race on the table: an empty list and an empty string, null in every other reply."""
    return data["venus_data_set"]["race_start_info"] == [] and data["venus_data_set"]["race_scenario"] == ""


def raced(data):
    """A reload's race_start_info, the same in both copies: the race she is in or ran this turn, else null."""
    common = data["single_mode_load_common"]
    now, race = common["chara_info"], common["race_start_info"]
    entered, ran = now["playing_state"] in (2, 3), [r["program_id"] for r in common["race_history"] if r["turn"] == now["turn"]]
    return data["race_start_info"] == race and (entered or race["program_id"] in ran if race else not entered and not ran)


def november(data, drawn):
    """Whether the November races a race list names are the trio drawn for its turn, in id order; None when it names none."""
    from app import master_data
    venues = {r["id"] for r in master_data.query("SELECT id FROM single_mode_program WHERE random_group_id != 0")}
    ids = [r["program_id"] for r in data["race_condition_array"]]
    listed = [i for i in ids if i in venues]
    return (listed == [r["program_id"] for r in drawn if r["turn"] == data["chara_info"]["turn"]] and ids == sorted(ids)) if listed else None


def crane(data, state, scenario=None):
    """A minigame_end reply as recorded (122 of 122, all lost): the trainee, the outcome's story and the scenario's data set."""
    e = (data.get("unchecked_event_array") or [{}])[0]
    return (len(data) == 3 and {"chara_info", "unchecked_event_array", *([DATA_SET[scenario]] if scenario else ())} <= set(data)
            and data["chara_info"]["playing_state"] == 5 and e.get("event_id") == 6005 and e["story_id"] % 1000 == 729
            and set(e) == {"chara_id", "event_contents_info", "event_id", "minigame_result", "play_timing", "story_id", "succession_event_info"}
            and e["minigame_result"] == {"result_state": state, "result_value": 0, "result_detail_array": None})


def races():
    """The rows of race_result_array against the races they were made from."""
    from app.handlers import trained_chara
    from app.simulation.race_simulator import result_row
    ran, rows, n, saddles, kinds = {}, {}, 0, 0, set()
    for _ts, d in replies("single_mode*/*race_[se]*.jsonl", "race_result_array"):
        for me in horses(d):
            got = me.get("race_result_array") or ()
            n += 1
            saddles += (trained_chara._win_saddles_from_results(got) == me["win_saddle_id_array"]
                        and me["single_mode_win_count"] == sum(r["result_rank"] == 1 for r in got))
            for r in got:
                rows.setdefault((r["single_mode_chara_id"], r["program_id"]), []).append(r)
                if "auto_continue_num" in r or "race_type" in r:      # the client's 2026-12 form
                    kinds.add(("race_result_array", str(sorted((k, type(v).__name__) for k, v in r.items()))))
            if d.get("race_scenario") and me in d.get("race_start_info", {}).get("race_horse_data", ()):
                ran[(me["single_mode_chara_id"], d["race_start_info"]["program_id"], d["race_scenario"])] = me["frame_order"] - 1
    check("her wins and saddles in a real paddock", saddles, n)
    for _ts, d in replies("single_mode*/finish*.jsonl"):
        kinds.update(veterans(d))
    ok, n = {}, 0
    for (sid, program, blob), i in list(ran.items())[::4]:
        course = master_data.query_one("SELECT race_instance_id i FROM single_mode_program WHERE id=?", (program,))["i"]
        got = result_row(blob, i, course)
        real = [r for r in rows.get((sid, program), ()) if r["bashin_diff"] == got["bashin_diff"]]
        if real:
            n += 1
            for k, v in got.items():
                ok[k] = ok.get(k, 0) + (real[0][k] == v)
    for k, v in ok.items():
        check(f"race_result_array.{k} from the race itself", v, n, 98)         # the recorded frames are a second apart
    return kinds


def rewards():
    """Race rewards and the campaign that multiplies them."""
    from app.handlers.single_mode_team import _race_reward_campaigns
    named, paid, n, m, kinds = 0, 0, 0, 0, set()
    for ts, d in replies("single_mode*/*race_end*.jsonl", "campaign_id_array"):
        kinds.add(("reward_summary_info", str(sorted(d.get("reward_summary_info") or ()))))
        info = d.get("race_reward_info") or (d.get("venus_data_set") or {}).get("race_reward_info")
        if not info or not d.get("chara_info"):
            continue
        ids, rate = _race_reward_campaigns(d["chara_info"]["scenario_id"], ts)
        named, n = named + (ids == info["campaign_id_array"]), n + 1
        if d.get("race_reward_info") and d.get("race_history"):
            rows = {(r["reward_type"], r["item_id"], r["item_num"] * rate) for r in master_data.query(
                "SELECT * FROM single_mode_reward_set WHERE reward_set_id=(SELECT reward_set_id FROM single_mode_program WHERE id=?)",
                (d["race_history"][-1]["program_id"],))}
            got = [(t, i["item_id"], i["item_num"]) for t, k in ((1, "race_reward"), (2, "race_reward_bonus")) for i in info[k]]
            paid, m = paid + sum(g in rows for g in got), m + len(got)
    check("race_reward_info names the running campaign", named, n)
    check("  and its items are the reward set's times that campaign", paid, m)
    return kinds


def boards():
    """The story event's missions and bonus cards at a career's start, from the cards the account shows it owns."""
    from app import state
    from app.handlers import collection, story_event
    state.get_state, state.save_state = lambda v: None, lambda v, kept: None     # viewer 0 is nobody: the live save stays closed
    missions = bonus = n = m = 0
    for ts, d in list(replies("single_mode*/start*.jsonl", "story_event_mission_list"))[::3]:
        d = d.get("single_mode_start_common") or {}
        real, owned = d["story_event_chara_bonus_list"], {1: [], 2: []}
        for b in real:
            key, table, columns = (("card_id", "card", ["rarity_%d" % k for k in range(1, 6)]) if b["card_type"] == 1 else
                                   ("support_card_id", "support_card", ["limit_%d" % k for k in range(5)]))
            row = next(r for t in (table, "group_support_card") for r in master_data.query(
                f"SELECT * FROM story_event_bonus_{t} WHERE {key}=? AND end_date>=? AND start_date<=?", (b["card_id"], ts, ts)))
            step = [row[c] for c in columns].index(b["bonus"])
            if not b["is_rental"]:
                owned[b["card_type"]].append({key: b["card_id"], "rarity": step + 1, "limit_break_count": step})
        story_event.patch._servertime = lambda: int(ts)
        board, mine = story_event.career_lists(0, {collection.CARD_LIST_KEY: owned[1], collection.SUPPORT_CARD_KEY: owned[2]}, d["chara_info"])
        n, missions = n + 1, missions + ([x["mission_id"] for x in board] == [x["mission_id"] for x in d["story_event_mission_list"]])
        if real:
            m, bonus = m + 1, bonus + (mine == real)
    from app.handlers import single_mode_team as smt
    she = {"start_time": "2026-12-23 00:00:00", "card_id": 104601}
    trio = {r["program_id"] for r in smt._random_races(she) if r["turn"] == 69}
    check("a JBC goal runs at the venue drawn for its turn", sum(smt._group_race_for_turn(she, g, 69)["program_id"] in trio for g in (20002, 20003)), 2)
    two = [{"event_id": 6000, "story_id": s} for s in (501001101, 501001515)]
    check("of two events under one id the one on screen is meant", sum(smt._career_ctx_for(
        {smt.CAREER_CTX_QUEUE_KEY: two, smt.DISPLAY_EVENT_KEY: [e]}, 6000) == e for e in two), 2)
    check("the story event's race missions at a start", missions, n)
    check("  and its bonus cards, the borrowed one when it gives more", bonus, m)


def careers(real_kinds):
    total, real, ours = {}, {}, set()
    for _ts, d in replies("single_mode*/*.jsonl", '"unchecked_event_array": [{'):
        for e in events(d):
            real.setdefault(e["story_id"], set()).add(who(e, d))
    with Pool(3, maxtasksperchild=1) as pool:
        for seen, kinds, whose in pool.imap_unordered(played, (1, 2, 3, 4, 5)):
            ours |= {(story, name) for story, name in whose if story in real}
            for name, kind in kinds:
                seen.setdefault(f"{name}: keys and types as recorded", [0, 0])[1] += 1
                seen[f"{name}: keys and types as recorded"][0] += (name, kind) in real_kinds
            for name, (a, b) in seen.items():
                t = total.setdefault(name, [0, 0])
                t[0], t[1] = t[0] + a, t[1] + b
    for name, (a, b) in total.items():
        check(name, a, b)
    wrong = [w for w in ours if w[1] not in real[w[0]]]
    print("     another character than recorded:", wrong[:6])
    check("a story names the character the recorded one names", len(ours) - len(wrong), len(ours))


if __name__ == "__main__":
    boards()
    starts()
    careers(rewards() | races())
    done()
