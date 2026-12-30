"""Plays whole Champions Meeting cups on a COPY of the server's data, with the clock
moved through the cup, and checks every reply against the real reply shape.
Run from the repo root: server/.venv/Scripts/python.exe -X utf8 tools/champions_check.py [cups]"""
import collections, json, os, shutil, sqlite3, sys, tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DATA = tempfile.mkdtemp()
os.environ.update(UMA_DATA_ROOT=DATA, UMA_REGION="global")       # before `app` is imported
shutil.copytree(ROOT / "server/data", DATA, dirs_exist_ok=True, ignore=shutil.ignore_patterns("*.db*", "*.sqlite*"))
sys.path.insert(0, str(ROOT / "server"))
from app import dispatch, master_data, patch, region, state  # noqa: E402
from app.handlers import champions as C, trained_chara  # noqa: E402

region.CURRENT_REGION.set("global")
SCHEMA = json.loads((ROOT / "server/data/jp/response_schema.json").read_text("utf-8"))["endpoints"]
# Fields only the newer JP client knows; everything else must be there, with the same type.
JP_ONLY = {"is_entry_ticket_receivable", "last_ticket_received_time", "add_support_card_limit_break_array",
           "scenario_data_array", "step", "honor_data_step_array"}
TYPES = {"int": (int, bool), "str": str, "map": dict, "array": list}
problems = collections.Counter()


def compare(value, schema, path):
    kind = schema["t"]
    if value is None or kind == "nil":
        if value is None and kind in ("int", "array"):
            problems[f"{path} is null"] += 1
        return
    if not isinstance(value, TYPES[kind]):
        problems[f"{path}: {type(value).__name__}, real {kind}"] += 1
    elif kind == "map":
        for k, sub in (schema.get("f") or {}).items():
            if k in value:
                compare(value[k], sub, f"{path}.{k}")
            elif k not in JP_ONLY:
                problems[f"{path}.{k} missing"] += 1
    elif kind == "array" and schema.get("e"):
        for v in value[:20]:
            compare(v, schema["e"], path + "[]")


def call(endpoint, want=1, **payload):
    reply = dispatch.handle_decoded(endpoint, {"viewer_id": VIEWER, **payload}, None)
    code = reply["data_headers"]["result_code"]
    assert code == want, f"{endpoint} {payload}: result {code}, wanted {want}"
    if code == 1 and endpoint in SCHEMA and endpoint.startswith("champions"):
        compare(reply["data"], SCHEMA[endpoint], endpoint)
    return reply.get("data")          # a refusal has no data key, like the real server


def at(when):
    """The served clock, for every module."""
    patch._servertime = lambda: int(when)


VIEWER = 900000777
cup = master_data.query_one("SELECT * FROM champions_schedule ORDER BY id DESC LIMIT 1")
rounds = [dict(r) for r in master_data.query("SELECT * FROM champions_round_schedule WHERE champions_id=? ORDER BY start_date", (cup["id"],))]
HOUR = 3600


def new_player(strength):
    """Three umas of the rival pool, near `strength`, as this player's own careers."""
    global VIEWER
    VIEWER += 1
    call("tool/start_session")
    call("load/index")
    pool = sorted((r for r in C._rival_pool() if r[4][2] >= 7 and r[4][8] >= 7), key=lambda r: abs(r[2] - strength))
    picked, seen = [], set()
    for r in pool:
        if r[0] // 100 not in seen and len(picked) < 3:
            seen.add(r[0] // 100)
            picked.append(r)
    full = state.get_state(VIEWER)
    roster = trained_chara._get_or_seed_roster(VIEWER)
    full = state.get_state(VIEWER)
    for i, (card, style, score, stats, apt, skills) in enumerate(picked):
        roster.append({**C._rival_team({"league_type": 2, "round_id": 1}, 600027, 1, C.random.Random(i))["charas"][0],
                       **dict(zip(("speed", "stamina", "power", "guts", "wiz"), stats)), **dict(zip(C._APT, apt)),
                       "card_id": card, "running_style": style, "rank_score": score, "viewer_id": VIEWER,
                       "rank": trained_chara._rank_for_score(score), "trained_chara_id": 500 + i,
                       "race_cloth_id": trained_chara.dress_for_card(card, card // 100),
                       "skill_array": [{"skill_id": a, "level": b} for a, b in skills]})
    full[trained_chara.ROSTER_KEY] = roster
    full["coin_info_state"] = {"fcoin": 1000, "coin": 0}
    state.save_state(VIEWER, full)
    return [{"trained_chara_id": 500 + i, "running_style": 0, "team_member_id": i + 1} for i in range(3)]


def info():
    return call("champions/index")["champions_info"]


def play_set(entry_type):
    call("champions/entry", entry_type=entry_type, client_coin_num=0, dialog_open_time=0)
    assert info()["state"] == C.LOBBY
    rooms = call("champions/race_entry", start_time=0)
    assert len(rooms["room_info_array"]) == 5 and len(rooms["room_user_array"]) == 15
    ids = [r["room_id"] for r in rooms["room_info_array"]]
    assert call("champions/poll", room_id_array=ids)["state"] == C.SIM_READY
    call("champions/all_race_exec")
    wins = 0
    for num in range(1, 6):
        call("champions/paddock_index", race_num=num)
        race = call("champions/race_start")
        if num == 2:                                  # closing the game mid-race shows the same race again
            assert info()["state"] == C.RACING
            assert call("champions/race_start")["room_info"] == race["room_info"]
        rows = race["race_horse_data_array"]
        assert len(rows) == 9 and sorted(r["frame_order"] for r in rows) == list(range(1, 10))
        assert len(race["room_info"]["race_scenario"]) > 1000
        end = call("champions/race_end")
        results = call("champions/lobby")["race_result_array"]
        assert len(results) == num
        wins += results[-1]["result"]
        call("champions/get_news_info", race_num=num)
        call("champions/get_news_win_info", race_num=num)
        assert len(call("champions/get_race_result_chart", race_num=num)["race_horse_data_array"]) == 9
    assert end["state"] == C.REWARD
    assert len(call("champions/get_race_history_info")["race_history_info_array"]) == 5
    carats = state.get_state(VIEWER)["coin_info_state"]["fcoin"]
    reward = call("champions/round_end", is_present=0)
    paid = next(r["item_num"] for r in reward["reward_array"] if r["item_type"] == 90)
    assert state.get_state(VIEWER)["coin_info_state"]["fcoin"] == carats + paid
    assert reward["state"] == C.ENTRY and info()["next_tier"] == end["next_tier"]
    return wins


def play_cup(league, strength):
    by = {(r["round"], r["round_detail"]): r for r in rounds}
    at(by[0, 0]["start_date"] + HOUR)
    team = new_player(strength)
    start = info()
    assert (start["state"], start["league_type"], start["round_id"]) == (0, 0, 0)        # what real Global sends
    assert call("champions/select_league", league_type=3 - league)["reward_array"]
    assert not call("champions/select_league", league_type=league)["reward_array"]       # paid once
    call("champions/entry", want=205, entry_type=1)                                      # nothing to enter yet
    trail = []
    for rnd in (1, 2):
        at(by[rnd, 0]["start_date"] + HOUR)
        login = call("load/index")["champions_info"]
        assert login == info() and login["state"] == C.ENTRY, login
        trail.append(login["round_id"])
        call("champions/select_league", want=8505, league_type=3 - league)
        call("champions/set_entry_chara", want=205, entry_chara_array=team[:2])
        call("champions/set_entry_chara", entry_chara_array=team)
        wins = [play_set(1)]
        call("champions/entry", want=8502, entry_type=1)                                 # one free entry a day
        wins.append(play_set(2))
        tickets = master_data.query_one("SELECT id FROM item_data WHERE item_category=163 AND effect_type_1=?", (cup["id"],))["id"]
        mission = call("champions/index")["champions_mission_array"]
        assert mission and mission[0]["mission_status"] == 1, mission                    # 1 = can be claimed
        call("mission/receive", mission_id_array=[mission[0]["mission_id"]])
        have = next(i["number"] for i in call("champions/index")["item_info_array"] if i["item_id"] == tickets)
        assert have == 2, have
        wins += [play_set(3), play_set(3)]
        call("champions/entry", want=8502, entry_type=2)                                 # four a day
        at(by[rnd, 0]["start_date"] + 25 * HOUR)
        assert info()["entry_times"] == 0                                                # a new day
        trail.append((wins, info()["next_tier"]))
    at(by[3, 1]["start_date"] + HOUR)
    final = info()
    trail.append(final["round_id"])
    assert final["round_id"] == {2: 5, 1: 4, 0: 6}[trail[-2][1]]
    if final["round_id"] == 6:
        assert final["state"] == C.ALL_END
        call("champions/final_race_start", want=8501)
        return trail
    call("champions/set_entry_chara", entry_chara_array=team)
    call("champions/entry", entry_type=1)
    call("champions/final_lobby")
    at(by[3, 2]["start_date"] + HOUR)
    assert info()["state"] == C.LOBBY
    call("champions/final_race_start", want=8501)                                        # race day is tomorrow
    at(by[3, 3]["start_date"] + HOUR)
    race = call("champions/final_race_start")
    assert race["room_info"]["race_instance_id"] == 600039 or cup["id"] != 23
    assert call("champions/final_race_end")["state"] == C.FINAL_REWARD
    assert len(call("champions/final_lobby")["own_chara_result_array"]) == 3
    ranking = call("champions/final_race_ranking")
    place = next(r["rank"] for r in ranking["ranking_info_array"] if r["viewer_id"] == VIEWER)
    other = next(r["viewer_id"] for r in ranking["ranking_info_array"] if r["viewer_id"] != VIEWER)
    assert call("champions/get_ranking_chara_info", target_viewer_id=other, team_member_id=2)["trained_chara"]
    reward = call("champions/final_round_end", is_present=0)
    assert reward["state"] == C.ALL_END and info()["state"] == C.ALL_END
    call("champions/final_round_end", want=205)                                          # paid once
    trail.append((place, [h["honor_id"] for h in reward["reward_summary_info"]["add_honor_list"]]))
    at(cup["end_date"] + HOUR)
    call("champions/index", want=8503)
    return trail


if __name__ == "__main__":
    for n in range(int(sys.argv[1]) if len(sys.argv) > 1 else 2):
        for league, strength in ((2, 21000), (2, 15000), (1, 13500)):
            print("Open" if league == 1 else "Graded", strength, play_cup(league, strength), flush=True)
    print("shape differences:", dict(problems) or "none")
    shutil.rmtree(DATA, ignore_errors=True)
    sys.exit(bool(problems))
