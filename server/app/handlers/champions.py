"""CHAMPIONS MEETING -- the monthly three-umas-a-side cup.

No Global recording of a cup being played exists, so what is known comes from:
  - master.mdb champions_* (dates, courses, wins needed, entries, rewards' shape);
  - a real Global login (champions_info before entering; 30 carats an entry,
    Open League up to rank 14, entries reset at 22:00 UTC);
  - the real JP replies' field types (data/jp/response_schema.json);
  - the client's own enums (ChampionsDefines.RoundState, EntryType, Tier, League).
HOUSE RULES, not confirmed: which RoundState follows which call, who the rivals
are (data/champions_rivals.json, umas from simulated careers, plus other accounts
on this server), and the reward amounts (the published JP table of Nov 2021).

A ROUND: entry -> race_entry (5 rooms matched at once) -> all_race_exec (all 5 are
simulated) -> race_start / race_end for each -> round_end (reward), up to four
times a day. The final is one race on the cup's last day.
"""

from __future__ import annotations

import copy
import functools
import json
import logging
import random
import secrets
from pathlib import Path

from .. import master_data, patch, social
from .. import state as state_store
from ..result_codes import ResultCode, refuse
from ..simulation import race_simulator
from . import (daily_races, directory, missions, practice_race, race_mobs, registry, shop,
               trained_chara, user_profile)

log = logging.getLogger("uma-server")

KEY = "champions_state"            # the cup's progress, and the entered team's ids
RACES_KEY = "champions_races"      # the current five races (or the final), with everyone in them

# ChampionsDefines.RoundState
NONE, LEAGUE, ENTRY, RACING, LOBBY, REWARD, FINAL_REWARD, ALL_END, SIM_READY, SIMULATED = range(10)
FREE, JEWEL, TICKET = 1, 2, 3      # EntryType
OPEN, GRADED = 1, 2                # League
TIER_B, TIER_A = 1, 2
FINAL = 3                          # Round
ENTRY_COST, OPEN_RANK_MAX, RESET_UTC_HOUR = 30, 14, 22   # real Global common_define
TICKET_CATEGORY = 163
RACE_TYPE, NPC_TYPE_TRAINER = 5, 11
_RIVAL_VIEWER_BASE, _RIVAL_CHARA_BASE = 900_000_700_000, 970_000_000
_DEFAULT_HONOR = 100101

# (low, high) career score a rival team is built around, per round_id.
_STRENGTH = {GRADED: {1: (9000, 20500), 2: (8000, 17500), 3: (16000, 21500), 4: (12000, 19000), 5: (18500, 22500)},
             OPEN: {1: (9500, 14400), 2: (8000, 13500), 3: (12000, 14400), 4: (10500, 14000), 5: (13000, 14400)}}
_NAMES = ("Aoi", "Haru", "Kaito", "Ren", "Sora", "Yuki", "Mika", "Nana", "Riko", "Toma", "Leo", "Mira", "Noah",
          "Ivy", "Milo", "Luna", "Oscar", "Ruby", "Finn", "Hazel", "Kei", "Shun", "Emi", "Jun", "Ryo", "Saki")

# (carats, goddess statues, monies) per wins 0..5; support points are half the monies.
_LOW = (4000, 4000, 4000, 4000, 5000, 6000)
_MID = (5000, 5000, 5000, 5000, 7000, 8500)
_HIGH = (6000, 6000, 6000, 6000, 8000, 11000)
_ROUND_REWARD = {
    (GRADED, 1): ((10, 20, 20, 30, 40, 50), (1, 1, 1, 2, 2, 2), _MID),
    (GRADED, 2): ((15, 20, 30, 40, 50, 100), (2, 2, 2, 3, 3, 4), _MID),
    (GRADED, 3): ((20, 30, 40, 50, 75, 150), (3, 3, 3, 4, 4, 5), _HIGH),
    (OPEN, 1): ((5, 10, 15, 20, 25, 30), (1, 1, 1, 1, 2, 2), _LOW),
    (OPEN, 2): ((10, 15, 20, 30, 40, 50), (1, 1, 1, 2, 2, 2), _LOW),
    (OPEN, 3): ((15, 20, 30, 40, 50, 100), (2, 2, 2, 3, 3, 4), _MID)}
# (trainee tickets, support tickets, carats, statues, monies, support points, best title) for 1st..3rd.
# Title 1 Platinum .. 4 Bronze; every lower title comes with it. 5 = none.
_FINAL_REWARD = {
    (GRADED, 5): ((5, 5, 2500, 30, 100000, 25000, 1), (4, 4, 1800, 25, 70000, 20000, 2), (3, 3, 1200, 20, 50000, 15000, 3)),
    (GRADED, 4): ((3, 3, 1200, 20, 60000, 20000, 3), (2, 2, 900, 15, 50000, 15000, 4), (1, 1, 700, 10, 40000, 10000, 4)),
    (OPEN, 5): ((3, 3, 1000, 20, 60000, 20000, 3), (2, 2, 850, 15, 50000, 15000, 4), (1, 1, 200, 10, 40000, 10000, 4)),
    (OPEN, 4): ((2, 1, 700, 10, 40000, 15000, 4), (2, 0, 600, 7, 30000, 10000, 5), (1, 0, 500, 5, 20000, 5000, 5))}


def _ok(data: dict) -> dict:
    return {"response_code": 1, "data_headers": {"result_code": 1, "notifications": {}}, "data": data}


def _day(now: int) -> int:
    return (int(now) - RESET_UTC_HOUR * 3600) // 86400


# ================================================================ schedule ===

def _cup(now: int):
    return master_data.query_one("SELECT * FROM champions_schedule WHERE start_date<=? AND end_date>=?", (now, now))


def _round_row(cup_id: int, now: int):
    return master_data.query_one(
        "SELECT * FROM champions_round_schedule WHERE champions_id=? AND start_date<=? AND end_date>=? "
        "ORDER BY start_date DESC", (cup_id, now, now))


def _detail(st: dict):
    """The champions_round_detail row the player is in."""
    return master_data.query_one(
        "SELECT * FROM champions_round_detail WHERE champions_id=? AND league_type=? AND round_id=?",
        (st["champions_id"], st["league_type"] or GRADED, st["round_id"]))


def _sync(full_state: dict, now: int | None = None) -> dict | None:
    """The player's cup block, moved on to the served date: new cup, next round,
    new day. Rewards of a set left open when its round ended are paid here."""
    now = int(patch._servertime() if now is None else now)
    cup = _cup(now)
    st = full_state.get(KEY)
    if st and (cup is None or st["champions_id"] != cup["id"]):
        _close_set(full_state, st)
        full_state.pop(KEY, None)
        full_state.pop(RACES_KEY, None)
        st = None
    if cup is None:
        return None
    if st is None:
        st = full_state[KEY] = {
            "champions_id": cup["id"], "league_type": 0, "state": NONE, "round": 0, "round_id": 0,
            "next_tier": 0, "entry_times": 0, "free_entry_times": 0, "day": _day(now), "entries_by_day": {},
            "team": [], "ranks": {}, "seen_round": 0, "last_checked_time": 0, "next_room": 1}
    row = _round_row(cup["id"], now)
    current = row["round"] if row else st["round"]
    while st["round"] < current:
        _close_set(full_state, st)
        full_state.pop(RACES_KEY, None)
        st["round"] += 1
        tier = st["next_tier"]
        if st["round"] == 1:
            st["round_id"] = 1
        elif st["round"] == 2:
            st["round_id"] = 3 if tier == TIER_A else 2
        else:
            st["round_id"] = {TIER_A: 5, TIER_B: 4}.get(tier, 6)
        st["next_tier"] = st["entry_times"] = st["free_entry_times"] = 0
        st["state"] = ALL_END if st["round_id"] == 6 else ENTRY if st["league_type"] else NONE
    if st["day"] != _day(now):
        st["day"] = _day(now)
        if st["round"] < FINAL:
            st["entry_times"] = st["free_entry_times"] = 0
    if st["round"] == FINAL and st["state"] == ENTRY and st["team"] and row and row["round_detail"] > 1:
        st["state"] = LOBBY      # registration closed: the last team used runs the final
    return st


def champions_info(st: dict | None) -> dict:
    st = st or {}
    return {**{k: st.get(k, 0) for k in ("champions_id", "entry_times", "free_entry_times", "round_id",
                                         "next_tier", "state", "league_type")},
            "entry_trained_chara_id_array": [c["trained_chara_id"] for c in st.get("team") or ()]}


# ================================================================= rewards ===

def _reward_items(league: int, round_id: int, wins: int = 0, rank: int = 0) -> list[dict]:
    if round_id in (4, 5):
        if not 1 <= rank <= 3:
            return []
        trainee, support, carats, statue, money, points, _ = _FINAL_REWARD[league, round_id][rank - 1]
    else:
        carats, statue, money = (col[wins] for col in _ROUND_REWARD[league, round_id])
        trainee = support = 0
        points = money // 2
    return [{"item_type": t, "item_id": i, "item_num": n} for t, i, n in (
        (40, 41, trainee), (40, 111, support), (90, 43, carats), (97, 115, statue), (91, 59, money), (30, 110, points)) if n]


def _reward_table(cup_id: int) -> list[dict]:
    """ChampionsRewardInfo of every result, for the reward list screen."""
    return [{"league_type": r["league_type"], "round_id": r["round_id"], "win_count": r["win_count"],
             "ranking": r["ranking"],
             "item_array": _reward_items(r["league_type"], r["round_id"], r["win_count"], r["ranking"])}
            for r in master_data.query("SELECT * FROM champions_reward_rate WHERE champions_id=? ORDER BY id", (cup_id,))]


def _pay(full_state: dict, items: list[dict]) -> dict:
    summary = daily_races._empty_summary()
    for i in items:
        daily_races._grant(full_state, i["item_type"], i["item_id"], i["item_num"], summary)
    return summary


def _titles(full_state: dict, viewer_id, st: dict, rank: int) -> list[dict]:
    """The cup's epithets (honor_data condition_type 2: value = the cup's
    resource id, value_2 = how many times). Best one for the place, and all below it."""
    best = _FINAL_REWARD[st["league_type"], st["round_id"]][rank - 1][6]
    cup = master_data.query_one("SELECT resource_id FROM champions_schedule WHERE id=?", (st["champions_id"],))
    honors = user_profile._honor_state(full_state, viewer_id)
    won = {}
    for h in master_data.query("SELECT id FROM honor_data WHERE condition_type=2 AND condition_value=? "
                               "ORDER BY condition_value_2", (cup["resource_id"],)):
        grade = h["id"] // 100 % 10
        if grade >= best and grade not in won and user_profile._grant_honor_in_state(honors, h["id"]):
            won[grade] = h["id"]
    return [{"honor_id": h, "create_time": honors["honors"][str(h)]} for _, h in sorted(won.items())]


def _wins(races: list[dict], watched_only: bool = True) -> int:
    return sum(r["won"] for r in races if r.get("race") and (r["done"] or not watched_only))


def _close_set(full_state: dict, st: dict) -> None:
    """Round over with a set still open: its races were already decided, so
    advance and pay on all of them."""
    races = full_state.get(RACES_KEY) or []
    if st["round"] in (1, 2) and st["state"] in (LOBBY, SIM_READY, SIMULATED, RACING, REWARD):
        wins = _wins(races, watched_only=False)
        _advance(st, wins)
        _pay(full_state, _reward_items(st["league_type"], st["round_id"], wins))
    elif st["state"] == FINAL_REWARD and races:
        _pay(full_state, _reward_items(st["league_type"], st["round_id"], rank=_team_places(races[0])[0]))


def _advance(st: dict, wins: int) -> None:
    d = _detail(st)
    tier = 0
    if d["breakthrough_number_1"] and wins >= d["breakthrough_number_1"]:
        tier = TIER_A if st["round"] == 1 else d["tier"]
    elif d["breakthrough_number_2"] and wins >= d["breakthrough_number_2"]:
        tier = TIER_B
    st["next_tier"] = max(st["next_tier"], tier)


# =================================================================== teams ===

def _roster(viewer_id) -> dict:
    return {c.get("trained_chara_id"): c for c in trained_chara._get_or_seed_roster(viewer_id) or []}


def _team(viewer_id, specs: list[dict], roster: dict | None = None) -> list[dict] | None:
    """The entered umas as TrainedChara records, or None if one is gone."""
    if not specs:
        return []
    roster = _roster(viewer_id) if roster is None else roster
    out = []
    for spec in specs:
        chara = copy.deepcopy(roster.get(spec["trained_chara_id"]))
        if chara is None:
            return None
        chara.update({"viewer_id": social._wire_id(viewer_id), "running_style": spec["running_style"],
                      "race_running_style": spec["running_style"], "team_member_id": spec["team_member_id"]})
        out.append(chara)
    return out


@functools.lru_cache(maxsize=1)
def _rival_pool() -> tuple:
    """[card, style, score, [speed, stamina, power, guts, wit], aptitudes, [[skill, level]..]] each."""
    return tuple(json.loads((Path(__file__).resolve().parents[2] / "data/champions_rivals.json").read_text("utf-8")))


_APT = ("proper_distance_short", "proper_distance_mile", "proper_distance_middle", "proper_distance_long",
        "proper_running_style_nige", "proper_running_style_senko", "proper_running_style_sashi",
        "proper_running_style_oikomi", "proper_ground_turf", "proper_ground_dirt")


def _rival_team(st: dict, race_instance_id: int, seat: int, rng: random.Random) -> dict:
    """A trainer with three different umas that suit the course, all near one score."""
    bucket, ground = race_mobs._race_course(race_instance_id)
    fit = lambda r: min(r[4][bucket - 1], r[4][7 + ground], 7)
    target = rng.uniform(*_STRENGTH[st["league_type"]][st["round_id"]])
    pool = [r for r in _rival_pool()
            if st["league_type"] != OPEN or trained_chara._rank_for_score(r[2]) <= OPEN_RANK_MAX]
    viewer = _RIVAL_VIEWER_BASE + seat
    charas = []
    for member in (1, 2, 3):
        taken = {c["card_id"] // 100 for c in charas}
        near = sorted((r for r in pool if r[0] // 100 not in taken),
                      key=lambda r: abs(r[2] - target) + 5000 * (7 - fit(r)))[:25]
        card, style, score, stats, apt, skills = rng.choice(near)
        row = master_data.query_one("SELECT default_rarity FROM card_data WHERE id=?", (card,))
        fans = rng.randint(200_000, 900_000)
        charas.append({
            "viewer_id": viewer, "trained_chara_id": _RIVAL_CHARA_BASE + seat * 10 + member,
            "owner_viewer_id": 0, "owner_trained_chara_id": 0, "single_mode_chara_id": 0, "use_type": 1,
            "card_id": card, "rarity": max(3, row["default_rarity"] if row else 3), "talent_level": 5,
            **dict(zip(("speed", "stamina", "power", "guts", "wiz"), stats)), **dict(zip(_APT, apt)),
            "skill_array": [{"skill_id": i, "level": lv} for i, lv in skills],
            "running_style": style, "race_running_style": style, "team_member_id": member,
            "rank_score": score, "rank": trained_chara._rank_for_score(score), "fans": fans,
            "chara_grade": trained_chara._chara_grade_for(fans), "nickname_id": 0, "wins": rng.randint(8, 22),
            "race_cloth_id": trained_chara.dress_for_card(card, card // 100), "scenario_id": 1, "total_skill_pt": 0,
            "succession_num": 0, "is_saved": 1, "is_locked": 0, "create_time": "2026-12-01 00:00:00",
            "register_time": "2026-12-01 00:00:00",
            **{k: [] for k in ("support_card_list", "race_result_list", "win_saddle_id_array", "factor_info_array",
                               "factor_extend_array", "succession_chara_array", "nickname_id_array",
                               "scenario_data_array")}})
    return {"viewer_id": viewer, "name": rng.choice(_NAMES), "honor_id": _DEFAULT_HONOR, "charas": charas}


def _trainer(viewer_id, charas: list[dict]) -> dict:
    card = directory.cards_for([str(viewer_id)]).get(str(viewer_id)) or {}
    return {"viewer_id": social._wire_id(viewer_id), "name": card.get("name") or f"Trainer{str(viewer_id)[-4:]}",
            "honor_id": card.get("honor_id") or _DEFAULT_HONOR, "charas": charas}


def _server_rivals(viewer_id, st: dict) -> list[dict]:
    """Other accounts on this server entered in the same league and group."""
    out = []
    for vid, other in state_store.all_states_for_key(KEY).items():
        if str(vid) != str(viewer_id) and other and other.get("team") and all(
                other.get(k) == st[k] for k in ("champions_id", "league_type", "round_id")):
            charas = _team(vid, other["team"])
            if charas:
                out.append(_trainer(vid, charas))
    return out


def _match(viewer_id, st: dict, count: int) -> list[dict] | None:
    mine = _team(viewer_id, st["team"])
    if not mine:
        return None
    rng = random.Random(secrets.randbits(64))
    me, others = _trainer(viewer_id, mine), _server_rivals(viewer_id, st)
    cond = master_data.query_one("SELECT * FROM champions_race_condition WHERE champions_id=? AND round_id=?",
                                 (st["champions_id"], st["round_id"]))
    env = master_data.query_one("SELECT * FROM race_condition WHERE id=?", (cond["race_condition_id"],))
    races = []
    for num in range(1, count + 1):
        users = [me]
        if others and rng.random() < 0.5:
            users.append(rng.choice(others))
        while len(users) < 3:
            rival = _rival_team(st, cond["race_instance_id"], num * 10 + len(users), rng)
            if rival["name"] not in {u["name"] for u in users}:
                users.append(rival)
        races.append({"race_num": num, "room_id": st["next_room"], "users": users, "done": False, "won": False,
                      "user_rank": 0, "race": None, "random_seed": rng.randrange(1, 2 ** 31),
                      "race_instance_id": cond["race_instance_id"], "season": env["season"],
                      "weather": env["weather"], "ground_condition": env["ground"]})
        st["next_room"] += 1
    return races


def _simulate(room: dict) -> bool:
    if room["race"]:
        return True
    rng = random.Random(room["random_seed"])
    horses = []
    for team_id, user in enumerate(room["users"], 1):
        for c in user["charas"]:
            horses.append({**copy.deepcopy(c), "trainer_name": user["name"], "npc_type": NPC_TYPE_TRAINER,
                           "team_id": team_id, "race_dress_id": c.get("race_cloth_id") or c.get("race_dress_id"),
                           "motivation": rng.randint(1, 5)})     # every mood is random in the cup
    result = race_simulator.simulate_race(
        horses[0], [], room["race_instance_id"], ground_condition=room["ground_condition"], weather=room["weather"],
        season=room["season"], seed=room["random_seed"], entry_num=len(horses),
        gate_assignment=rng.sample(range(len(horses)), len(horses)), extra_player_charas=horses[1:],
        race_context={"race_type": RACE_TYPE})
    if result is None:
        return False
    rows, _ = practice_race.race_horse_rows(result)
    ranks = [int(r["finishOrder"]) + 1 for r in result["sim_results"]]
    room["race"] = {"race_scenario": result["race_scenario"], "rows": rows, "ranks": ranks}
    room["user_rank"] = min(ranks[:len(room["users"][0]["charas"])])
    room["won"] = room["user_rank"] == 1
    return True


# ==================================================================== wire ===

def _room_info(room: dict, scenario: bool) -> dict:
    return {**{k: room[k] for k in ("room_id", "race_instance_id", "season", "weather", "ground_condition", "random_seed")},
            "user_entry_num": len(room["users"]),
            "race_scenario": room["race"]["race_scenario"] if scenario and room["race"] else None}


def _chara_id(chara: dict) -> int:
    return int(chara["card_id"]) // 100


def _user_chara(chara: dict) -> dict:
    nick = chara.get("nickname_id") or 0
    return {"team_member_id": chara["team_member_id"], "race_cloth_id": chara.get("race_cloth_id") or 0,
            "nickname_id": nick, "nick_name_id": nick, "chara_id": _chara_id(chara)}


def _room_users(room: dict) -> list[dict]:
    return [{"room_id": room["room_id"], "viewer_id": u["viewer_id"], "name": u["name"],
             "honor_data": {"honor_id": u["honor_id"]}, "team_id": team_id,
             "entry_chara_array": [_user_chara(c) for c in u["charas"]]} for team_id, u in enumerate(room["users"], 1)]


def _race_payload(room: dict) -> dict:
    return {"room_info": _room_info(room, True), "room_user_array": _room_users(room),
            "race_horse_data_array": copy.deepcopy(room["race"]["rows"]),
            "trained_chara_array": [copy.deepcopy(c) for u in room["users"] for c in u["charas"]]}


def _results(races) -> list[dict]:
    return [{"race_num": r["race_num"], "result": int(r["won"]), "user_rank": r["user_rank"]}
            for r in races or () if r["done"]]


def _rank_counts(st: dict) -> list[dict]:
    return [{"trained_chara_id": int(i), "rank_count_1": c[0], "rank_count_2": c[1], "rank_count_3": c[2],
             "rank_count_unplaced": c[3]} for i, c in st["ranks"].items()]


def _runners(room: dict) -> list[tuple]:
    """(user, team_id, chara) in the order `ranks` is in."""
    return [(u, t, c) for t, u in enumerate(room["users"], 1) for c in u["charas"]]


def _team_places(room: dict) -> list[int]:
    """Each team's place 1..3 by its best uma, in room order."""
    best = [min(r for (_, t, _), r in zip(_runners(room), room["race"]["ranks"]) if t == team)
            for team in range(1, len(room["users"]) + 1)]
    return [sorted(best).index(b) + 1 for b in best]


def _finish(st: dict, room: dict) -> None:
    """The player has seen this race."""
    room["done"] = True
    for chara, rank in zip(room["users"][0]["charas"], room["race"]["ranks"]):
        counts = st["ranks"].setdefault(str(chara["trained_chara_id"]), [0, 0, 0, 0])
        counts[min(rank, 4) - 1] += 1


# =============================================================== endpoints ===

def _endpoint(path: str):
    """Load state, move it to the served date, run, save. A handler returns its
    data dict, or a ResultCode to refuse with (then nothing is saved)."""
    def deco(fn):
        def handle(payload: dict) -> dict:
            viewer_id = payload["viewer_id"]
            full_state = state_store.get_state(viewer_id) or {}
            st = _sync(full_state)
            if st is None:
                return refuse(ResultCode.CHAMPIONS_SCHEDULE_CHANGED)
            data = fn(payload, full_state, st)
            if not isinstance(data, dict):
                log.warning("champions/%s refused: code %s (state %s, round_id %s)", path, data, st["state"], st["round_id"])
                return refuse(data)
            state_store.save_state(viewer_id, full_state)
            return _ok(data)
        registry.endpoint(f"champions/{path}")(handle)
        return fn
    return deco


def _current(full_state: dict) -> dict | None:
    """The race being run, or the next one."""
    return next((r for r in full_state.get(RACES_KEY) or () if not r["done"]), None)


def _room_by_num(full_state: dict, payload: dict) -> dict | None:
    num = int(payload.get("race_num") or 1)
    return next((r for r in full_state.get(RACES_KEY) or () if r["race_num"] == num and r["race"]), None)


def _ticket_id(st: dict) -> int:
    row = master_data.query_one("SELECT id FROM item_data WHERE item_category=? AND effect_type_1=?",
                                (TICKET_CATEGORY, st["champions_id"]))
    return row["id"] if row else 0


def _ticket_info(full_state: dict, st: dict) -> list[dict]:
    ticket = _ticket_id(st)
    return [{"item_id": ticket, "number": shop._item_count(full_state, ticket)}] if ticket else []


@_endpoint("index")
def _index(payload, full_state, st):
    team = _team(payload["viewer_id"], st["team"])
    if team is None:                       # an entered uma was released
        st["team"], team = [], []
    now = int(patch._servertime())
    first, last = st["seen_round"] != st["round_id"], st["last_checked_time"]
    st["seen_round"], st["last_checked_time"] = st["round_id"], now
    in_set = st["state"] not in (NONE, LEAGUE, ENTRY)
    claimed, daily = missions._mission_claimed_set(full_state), missions._daily_mission_state(full_state)
    return {"champions_info": champions_info(st),
            "race_result_array": _results(full_state.get(RACES_KEY)) if in_set else [],
            "entry_chara_array": [{**_user_chara(c), "card_id": c["card_id"]} for c in team],
            "last_entry_chara_array": copy.deepcopy(st["team"]),
            "champions_mission_array": [
                missions._mission_entry(payload["viewer_id"], full_state, row, claimed, daily)
                for row in master_data.query("SELECT * FROM mission_data WHERE condition_type=200012")
                if missions._is_active(row, now)],
            "reward_array": _reward_table(st["champions_id"]), "reward_summary_info": daily_races._empty_summary(),
            "first_check_round_flag": int(first), "last_checked_time": last,
            "news_rank_count_info_array": _rank_counts(st), "item_info_array": _ticket_info(full_state, st)}


@_endpoint("select_league")
def _select_league(payload, full_state, st):
    league = int(payload.get("league_type") or 0)
    if league not in (OPEN, GRADED):
        return ResultCode.PARAM_ERROR
    if st["league_type"] and st["round"]:
        return ResultCode.CHAMPIONS_LEAGUE_CHANGE_END
    items = []
    if not st["league_type"] and not st["round"]:      # for taking part, once, in the selection days
        items = [{"item_type": r["item_category"], "item_id": r["item_id"], "item_num": r["item_num"]}
                 for r in master_data.query("SELECT * FROM champions_entry_reward WHERE champions_id=0")]
    if st["league_type"] != league:
        st["team"] = []                                # Open has a rank limit
    st["league_type"] = league
    st["state"] = LEAGUE if not st["round"] else ENTRY if st["round"] < FINAL else ALL_END
    return {"state": st["state"], "league_type": league, "reward_array": items,
            "reward_summary_info": _pay(full_state, items)}


@_endpoint("get_reward_array")
def _get_reward_array(payload, full_state, st):
    return {"reward_array": _reward_table(st["champions_id"])}


@_endpoint("set_entry_chara")
def _set_entry_chara(payload, full_state, st):
    if st["state"] != ENTRY and (st["state"] != LOBBY or full_state.get(RACES_KEY)):
        return ResultCode.CHAMPIONS_RACE_ENTRY_END     # matched: the team is locked in
    roster = _roster(payload["viewer_id"])
    specs = [{"trained_chara_id": int(e["trained_chara_id"]), "team_member_id": int(e.get("team_member_id") or i),
              "running_style": int(e.get("running_style") or 0)
              or (roster.get(int(e["trained_chara_id"])) or {}).get("running_style") or 2}
             for i, e in enumerate(payload.get("entry_chara_array") or (), 1) if e.get("trained_chara_id")]
    team = _team(payload["viewer_id"], specs, roster)
    if not team or len(team) != 3 or len({_chara_id(c) for c in team}) != 3:
        return ResultCode.PARAM_ERROR
    if st["league_type"] == OPEN and any((c.get("rank") or 1) > OPEN_RANK_MAX for c in team):
        return ResultCode.PARAM_ERROR
    st["team"] = specs
    return {"state": st["state"]}


@_endpoint("entry")
def _entry(payload, full_state, st):
    if st["state"] != ENTRY or not st["league_type"]:
        return ResultCode.PARAM_ERROR
    d, kind = _detail(st), int(payload.get("entry_type") or FREE)
    if kind == FREE:
        if st["free_entry_times"] >= d["free_entry_number"]:
            return ResultCode.CHAMPIONS_RESET_ENTRY_NUM
        st["free_entry_times"] += 1
    else:
        if st["entry_times"] >= d["entry_number"]:
            return ResultCode.CHAMPIONS_RESET_ENTRY_NUM
        if kind == TICKET:
            ticket = _ticket_id(st)
            if not ticket or shop._item_count(full_state, ticket) < 1:
                return ResultCode.PARAM_ERROR
            shop._add_item(full_state, ticket, -1)
        elif shop.spend_carats(full_state, ENTRY_COST) is None:
            return ResultCode.PARAM_ERROR
        st["entry_times"] += 1
    day = str(st["day"])
    st["entries_by_day"][day] = st["entries_by_day"].get(day, 0) + 1
    full_state[RACES_KEY] = []
    st["state"] = LOBBY
    wallet = full_state.get("coin_info_state") or {}
    return {"entry_times": st["entry_times"], "free_entry_times": st["free_entry_times"], "state": st["state"],
            "coin_info": {"fcoin": wallet.get("fcoin") or 0, "coin": wallet.get("coin") or 0},
            "item_info_array": _ticket_info(full_state, st)}


@_endpoint("race_entry")
def _race_entry(payload, full_state, st):
    if st["state"] not in (LOBBY, SIM_READY):
        return ResultCode.PARAM_ERROR
    if not full_state.get(RACES_KEY):
        races = _match(payload["viewer_id"], st, _detail(st)["round_number"])
        if not races:
            return ResultCode.PARAM_ERROR
        full_state[RACES_KEY] = races
    if st["round"] != FINAL:
        st["state"] = SIM_READY
    races = full_state[RACES_KEY]
    return {"room_info_array": [_room_info(r, False) for r in races],
            "room_user_array": [u for r in races for u in _room_users(r)], "state": st["state"]}


@_endpoint("poll")
def _poll(payload, full_state, st):
    wanted = {int(i) for i in payload.get("room_id_array") or ()}
    return {"room_user_array": [u for r in full_state.get(RACES_KEY) or () if not wanted or r["room_id"] in wanted
                                for u in _room_users(r)], "state": st["state"]}


@_endpoint("cancel")
def _cancel(payload, full_state, st):
    """Matching is instant here, so by the time it can be cancelled it is over."""
    return {"is_success": not full_state.get(RACES_KEY)}


@_endpoint("all_race_exec")
def _all_race_exec(payload, full_state, st):
    races = full_state.get(RACES_KEY)
    if not races or st["round"] == FINAL:
        return ResultCode.CHAMPIONS_MATCHING_EMPTY
    if not all(_simulate(r) for r in races):
        return ResultCode.PARAM_ERROR
    if st["state"] == SIM_READY:
        st["state"] = SIMULATED
    return {"state": st["state"]}


@_endpoint("lobby")
def _lobby(payload, full_state, st):
    return {"race_result_array": _results(full_state.get(RACES_KEY))}


@_endpoint("race_start")
def _race_start(payload, full_state, st):
    room = _current(full_state)
    if room is None or st["round"] == FINAL or st["state"] not in (SIM_READY, SIMULATED, RACING):
        return ResultCode.CHAMPIONS_MATCHING_EMPTY
    if not _simulate(room):
        return ResultCode.PARAM_ERROR
    st["state"] = RACING
    return _race_payload(room)


@_endpoint("race_end")
def _race_end(payload, full_state, st):
    room = _current(full_state)
    if st["state"] == RACING and room and st["round"] != FINAL:
        _finish(st, room)
        _advance(st, _wins(full_state[RACES_KEY]))
        st["state"] = SIMULATED if _current(full_state) else REWARD
    return {"next_tier": st["next_tier"], "state": st["state"]}


@_endpoint("round_end")
def _round_end(payload, full_state, st):
    """After the fifth race, or giving up part-way (paid for the wins so far)."""
    if st["round"] == FINAL or st["state"] not in (LOBBY, SIM_READY, SIMULATED, RACING, REWARD):
        return ResultCode.PARAM_ERROR
    items = _reward_items(st["league_type"], st["round_id"], _wins(full_state.get(RACES_KEY) or []))
    st["state"] = ENTRY
    return {"reward_array": items, "reward_summary_info": _pay(full_state, items), "state": st["state"]}


# ------------------------------------------------------------------- final ---

@_endpoint("final_lobby")
def _final_lobby(payload, full_state, st):
    races = [r for r in full_state.get(RACES_KEY) or () if r["done"]] if st["round"] == FINAL else []
    return {"race_result_array": _results(races),
            "own_chara_result_array": [
                {"viewer_id": c["viewer_id"], "team_member_id": c["team_member_id"], "rank": rank}
                for r in races for c, rank in zip(r["users"][0]["charas"], r["race"]["ranks"])]}


@_endpoint("final_race_start")
def _final_race_start(payload, full_state, st):
    row = _round_row(st["champions_id"], int(patch._servertime()))
    if st["state"] not in (LOBBY, RACING, FINAL_REWARD, ALL_END) or st["round_id"] not in (4, 5) \
            or not row or row["round_detail"] != 3:
        return ResultCode.CHAMPIONS_MATCHING_EMPTY
    if not full_state.get(RACES_KEY):
        full_state[RACES_KEY] = _match(payload["viewer_id"], st, 1) or []
    room = next(iter(full_state[RACES_KEY]), None)
    if room is None or not _simulate(room):
        return ResultCode.CHAMPIONS_MATCHING_EMPTY
    if st["state"] == LOBBY:
        st["state"] = RACING
    return {**_race_payload(room), "state": st["state"], "played_live_flag": 0}


@_endpoint("final_race_end")
def _final_race_end(payload, full_state, st):
    room = _current(full_state)
    if st["round"] == FINAL and st["state"] == RACING and room:
        _finish(st, room)
        st["state"] = FINAL_REWARD
    return {"state": st["state"], "total_entry_num": 3}


@_endpoint("final_round_end")
def _final_round_end(payload, full_state, st):
    if st["state"] != FINAL_REWARD:
        return ResultCode.PARAM_ERROR
    rank = _team_places(full_state[RACES_KEY][0])[0]
    items = _reward_items(st["league_type"], st["round_id"], rank=rank)
    summary = _pay(full_state, items)
    summary["add_honor_list"] = _titles(full_state, payload["viewer_id"], st, rank)
    st["state"] = ALL_END
    return {"reward_array": items, "reward_summary_info": summary, "state": st["state"]}


@_endpoint("final_race_ranking")
def _final_race_ranking(payload, full_state, st):
    room = next((r for r in full_state.get(RACES_KEY) or () if r["done"]), None) if st["round"] == FINAL else None
    users = list(zip(room["users"], _team_places(room))) if room else []
    cards = directory.cards_for([str(u["viewer_id"]) for u, _ in users]) if users else {}
    card = lambda u: cards.get(str(u["viewer_id"])) or {}
    return {"total_num": len(users),
            "ranking_info_array": [{"viewer_id": u["viewer_id"], "last_round_id": st["round_id"], "rank": place,
                                    "is_same_final": 1} for u, place in users],
            "ranking_user_info_array": [
                {"viewer_id": u["viewer_id"], "name": u["name"], "honor_data": {"honor_id": u["honor_id"]},
                 "leader_chara_id": card(u).get("leader_chara_id") or _chara_id(u["charas"][0]),
                 "leader_chara_dress_id": card(u).get("leader_chara_dress_id") or u["charas"][0].get("race_cloth_id") or 0}
                for u, _ in users],
            "ranking_entry_chara_info_array": [
                {**{k: c.get(k) or 0 for k in ("trained_chara_id", "team_member_id", "card_id", "rarity", "talent_level",
                                               "race_cloth_id", "running_style")},
                 "viewer_id": u["viewer_id"], "final_grade": c.get("rank") or 1} for u, _ in users for c in u["charas"]]}


@_endpoint("get_ranking_chara_info")
def _get_ranking_chara_info(payload, full_state, st):
    for room in full_state.get(RACES_KEY) or ():
        for u, _, c in _runners(room):
            if str(u["viewer_id"]) == str(payload.get("target_viewer_id")) and \
                    c["team_member_id"] == int(payload.get("team_member_id") or 0):
                return {"trained_chara": copy.deepcopy(c)}
    return ResultCode.PARAM_ERROR


# --------------------------------------------------- history and the paper ---

def _result_chara(viewer_id, team_id: int, chara: dict, rank: int) -> dict:
    return {"viewer_id": viewer_id, "team_id": team_id, "rank": rank, "final_grade": chara.get("rank") or 1,
            **{k: chara.get(k) or 0 for k in ("team_member_id", "card_id", "rarity", "talent_level", "race_cloth_id")}}


@_endpoint("get_race_history_info")
def _get_race_history_info(payload, full_state, st):
    history = [{"race_num": room["race_num"], "room_info": _room_info(room, False),
                "race_history_chara_result_array": [
                    _result_chara(u["viewer_id"], t, c, rank)
                    for (u, t, c), rank in zip(_runners(room), room["race"]["ranks"])]}
               for room in full_state.get(RACES_KEY) or () if room["done"]]
    return {"race_history_info_array": history,
            "own_race_history_chara_array": [_result_chara(c["viewer_id"], 1, c, 0)
                                             for c in _team(payload["viewer_id"], st["team"]) or ()]}


@_endpoint("get_race_result_chart")
def _get_race_result_chart(payload, full_state, st):
    room = _room_by_num(full_state, payload)
    if room is None:
        return ResultCode.PARAM_ERROR
    data = _race_payload(room)
    data.pop("room_info")
    return data


def _pick(table: str, st: dict, where: str = "", args: tuple = ()) -> int:
    """A random line of the cup paper for this round."""
    rows = master_data.query(f"SELECT id FROM {table} WHERE round_id=? {where}", (st["round_id"], *args))
    return random.choice(rows)["id"] if rows else 0


_ANY_COURSE = "AND resource_id=0 AND race_track_id=0 AND ground=0 AND distance=0 AND weather=0"


def _comment(table: str, st: dict, chara: dict) -> int:
    return _pick(table, st, "AND chara_id=?", (_chara_id(chara),)) or _pick(table, st, "AND chara_id=0")


def _result_info(st: dict, user: dict, team_id: int, chara: dict) -> dict:
    c = (st["ranks"].get(str(chara["trained_chara_id"])) if team_id == 1 else None) or [0, 0, 0, 0]
    return {"viewer_id": user["viewer_id"], "team_id": team_id, "team_member_id": chara["team_member_id"],
            "rank_count_1": c[0], "rank_count_2": c[1], "rank_count_3": c[2], "rank_count_unplaced": c[3],
            "race_win_5": 0, "news_chara_race_history_array": []}


@_endpoint("paddock_index")
def _paddock_index(payload, full_state, st):
    return {"news_title_id": _pick("champions_news_title", st, _ANY_COURSE)}


@_endpoint("get_news_info")
def _get_news_info(payload, full_state, st):
    room = _room_by_num(full_state, payload)
    if room is None:
        return ResultCode.PARAM_ERROR
    race_ids = [_pick("champions_news_race", st, _ANY_COURSE + " AND text_number=?", (n,)) for n in (1, 2, 3)]
    counts = list(st["ranks"].values())
    return {"news_race_id_array": [i for i in race_ids if i],
            "news_trainer_info": {"viewer_id": room["users"][0]["viewer_id"], "total_win": sum(c[0] for c in counts),
                                  "total_race_count": sum(map(sum, counts)) // 3, "race_win_5": 0,
                                  "news_trainer_id_array": [100]},                       # text_data 202
            "news_chara_info_array": [
                {"viewer_id": u["viewer_id"], "team_id": t, "team_member_id": c["team_member_id"],
                 "news_chara_id_array": [101],                                           # text_data 203
                 "news_chara_comment_id": _comment("champions_news_chara_comment", st, c)} for u, t, c in _runners(room)],
            "news_chara_result_info_array": [_result_info(st, u, t, c) for u, t, c in _runners(room)]}


@_endpoint("get_news_win_info")
def _get_news_win_info(payload, full_state, st):
    room = _room_by_num(full_state, payload)
    if room is None:
        return ResultCode.PARAM_ERROR
    user, team_id, chara = _runners(room)[room["race"]["ranks"].index(1)]
    return {"news_win_info": {
                "news_win_title_id": _pick("champions_news_win_title", st, "AND resource_id=0 AND race_track_id=0"),
                "news_win_comment_id": _comment("champions_news_win_comment", st, chara),
                "news_win_id_array": [{1: 100, 2: 20000, 3: 20000}.get(st["round_id"], 110000)]},  # text_data 230
            "news_chara_result_info": _result_info(st, user, team_id, chara)}


@registry.endpoint("champions_stamp/poll")
def handle_stamp_poll(payload: dict) -> dict:
    return _ok({"stamp_array": []})


@registry.endpoint("champions_stamp/send_stamp")
def handle_send_stamp(payload: dict) -> dict:
    return _ok({})


def _entered_on(viewer_id, full_state: dict, row) -> int:
    """Missions "Enter the Champions Meeting": one row per day of the cup."""
    days = (full_state.get(KEY) or {}).get("entries_by_day") or {}
    start = missions._parse_mdb_datetime(row["start_date"])
    return days.get(str(_day(start)), 0) if start else 0


missions.CONDITION_HOOKS[200012] = _entered_on
