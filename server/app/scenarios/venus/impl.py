"""GRAND MASTERS (scenario 5) -- グランドマスターズ -継ぐ者達へ- -- the mechanics.

First written from notes on 7 real JP careers, the single_mode_venus_* tables
and the JP client dump; the § numbers here are sections of those notes, which
are not in this repo. Everything with a "real" count next to it was measured on
the Global server's recordings (tools/fidelity/venus.py replays them).

    knowledge fragments: the per-command offer, grants, fusion   §3.2-§3.4
    the Goddess' Wisdom and the goddess levels                     §3.5, §4
    the bonus line (the preview itself is formula.py)              §5.2-§5.3
    facility levels                                                §6
    the special races and the GM final                             §7, §8

and builds the venus_data_set every career response carries (data_set).
Rules the captures do not settle are tagged [INFERRED] where they are applied.
"""

from __future__ import annotations

import logging
import math
import random

from ... import career_events as CE
from ..ramen import impl as RI
from . import formula, master as M

log = logging.getLogger("uma-server")

SCENARIO_ID = 5
STATE_KEY = "venus"
FIRST_OFFER_TURN = 3            # fragments start with the tutorial (400005000)
SUMMER_TURNS = frozenset({37, 38, 39, 40, 61, 62, 63, 64})
LATE_LEVELUP_TURN = 73          # 205110 up to turn 72, 205111 from 73

# The fragment offer (§3.2). A friendship training always offers one of its facility's own types,
# evenly (2,063 of 2,073 real); any other training weighs them 3 to 1 against the rest (11,092 real
# rows: 3.1, the same at every facility level). Outing / rest / race are uniform.
FAVOURED_TYPES = {101: (1, 3, 6), 105: (2, 4, 6), 102: (2, 3, 6), 103: (1, 3, 4, 6), 106: (1, 5, 6)}
FAVOURED_WEIGHT = 3
# x2: a friendship training always (wit only sometimes), a goal race
# always; outing / rest / an optional race at random [FIT].
WIT_BOOST_CHANCE = 0.46                         # 310/675 real
BOOST_CHANCE = {3: 0.20, 7: 0.20, 4: 0.20}      # 453/2,313, 445/2,178, 345/1,779 real
# A fused part keeps the LEFT part's type this often [16,163 of 20,122 real].
LEFT_TYPE_CHANCE = 0.80

# Facility levels (§6): points per event, a level every 30. A failed or a camp training pays
# nothing. Replayed over whole real careers: 2,765 of 2,765 facility levels.
POINTS_TRAINING = 5
POINTS_FRAGMENT = 3
POINTS_RACE_WIN = 20
POINTS_RACE_LOSS = 10
POINTS_PER_LEVEL = 30
MAX_LEVEL = 5

# The special races (§7): every runner is its single_mode_npc row x (base + 0..width), per stat, the
# base in speed / stamina / power / guts / wit order (real: 13,686 of 13,686 runners in 824 fields).
FIELD_FACTOR = {50001: ((0.65, 0.70, 0.65, 0.65, 0.65), 0.05),
                50002: ((1.19, 1.19, 1.19, 1.12, 1.155), 0.035),
                50003: ((2.00,) * 5, 0.05),
                50004: ((2.15,) * 5, 0.05)}
GUR_NAMED = 7                   # the rivals included, then mobs; the other races seat only named runners
# A rival runs when her row is A on the race's ground and distance (real: 824 of 824 fields).
RIVAL_ROWS = {50001: (2002902, 2003902),
              50002: (2002904, 2003902),
              50003: (2001903, 2002903, 2003903),
              50004: (2001904, 2002903, 2003903)}
# Where the real pool of named runners before the GM final is not "B or better" (GUR + WBC + SWBC:
# 476 turf middle, 202 mile, 35 dirt mile, 21 short and 7 long fields): charas who run anyway, charas
# who never do. The server's own list, in no table of master.mdb.
POOL_ALSO = {(1, "short"): (1065,), (1, "mile"): (1032,), (2, "mile"): (1052, 1053),
             (1, "long"): (1026, 1033, 1050, 1063)}
POOL_NEVER = {(1, "mile"): (1017, 1023, 1034, 1050, 1072), (1, "middle"): (1053,), (2, "mile"): (1034,)}
BOSS_ROWS = (9040901, 9041901, 9042901)
# The category tie order (VIP wiki; 24/24 races): turf short > mile > middle >
# long > dirt short > mile > middle > long.
CATEGORY_ORDER = ((1, "short"), (1, "mile"), (1, "middle"), (1, "long"),
                  (2, "short"), (2, "mile"), (2, "middle"), (2, "long"))

# Special-race rewards (§7.4): (all stats, SP) on a win / a loss, and the
# goddess bonuses a WIN pays at or above the race's target level.
SPRACE_INDEX = {50001: 1, 50002: 2, 50003: 3}
WIN_BASE = {1: (10, 50), 2: (15, 60), 3: (20, 70)}
LOSS_BASE = {1: (5, 40), 2: (10, 50), 3: (15, 60)}
DARLEY_SP = {1: 20, 2: 30, 3: 45}
BYERLEY_STATS = 10
DARLEY_RACE_MULT = 1.35


# ================================================================ state ===

def _blank() -> dict:
    return {
        "slots": {},                 # "n": [spirit_id, effect_group]
        "levels": {str(g): 0 for g in M.GODDESSES},
        "active": {},                # this turn's wisdom: {chara_id, group, turn}
        "uses": [],                  # past tables, one per spirit_use (venus_spirit_history)
        "offers": {"turn": 0, "rows": []},
        "level_points": {str(c): 0 for c in formula.TRAINING_COMMANDS},
        "retries": 0,                # races run again with a continue
        "shown_levels": {},          # facility -> the level already announced
        "sprace": {},                # the special race being run
        "races": [],                 # venus_race_history_array
        "done_races": [],            # special-race turns already run
        "due": [],                   # knowledge grants owed (outing / rest / race)
        "wisdom_seen": False,
        "godolphin": {},             # this turn's 400005106 payout
        "hold_turn": 0,
        "preview": {"turn": 0, "bonus": {}},
        "cleared_turn": 0,           # the table empties on the command after a use
        "fragments_total": 0,
        "wisdom_uses": 0,
        "final": {},                 # the GM final's result
        "card003_due": 0,            # 三女神の気分転換トレーニング owed after this turn's training
    }


_STATE_KEYS = frozenset(_blank())


def state(full_state: dict) -> dict:
    st = full_state.get(STATE_KEY)
    if not isinstance(st, dict):
        st = _blank()
        full_state[STATE_KEY] = st
    if not _STATE_KEYS <= st.keys():  # an older save: add what it lacks
        for k, v in _blank().items():
            st.setdefault(k, v)
        for k, v in (st.pop("points", None) or {}).items():   # it counted 12 points a level
            st["level_points"][k] = int(v) * 5 // 2
    return st


def reset(full_state: dict) -> None:
    full_state.pop(STATE_KEY, None)


def turn_of(chara_info: dict) -> int:
    return int((chara_info or {}).get("turn") or 1)


def served_turn(full_state: dict, chara_info: dict) -> int:
    return int(state(full_state).get("hold_turn") or 0) or turn_of(chara_info)


def rng_for(full_state: dict, *parts) -> random.Random:
    return random.Random(":".join(["venus", str(CE.career_salt(full_state))] + [str(p) for p in parts]))


def _smt():
    from ...handlers import single_mode_team
    return single_mode_team


# ============================================================ goddesses ===

def level(st: dict, goddess: int) -> int:
    return int(st["levels"].get(str(goddess), 0))


def training_pct(st: dict) -> int:
    """G: the three goddesses' training effect, summed (§4.1)."""
    return sum(M.passive(g, level(st, g), M.EFF_TRAINING) for g in M.GODDESSES)


def energy_down(st: dict) -> int:
    return M.passive(M.DARLEY, level(st, M.DARLEY), M.EFF_ENERGY_DOWN)


def hint_rate(st: dict) -> int:
    return M.passive(M.GODOLPHIN, level(st, M.GODOLPHIN), M.EFF_HINT_RATE)


def support_event_gain(st: dict) -> int:
    return M.passive(M.BYERLEY, level(st, M.BYERLEY), M.EFF_SUPPORT_EVENT_GAIN)


def chain_rate(st: dict) -> int:
    return M.passive(M.BYERLEY, level(st, M.BYERLEY), M.EFF_CHAIN_RATE)


def active_goddess(st: dict, turn: int) -> int:
    """The goddess whose wisdom is in force on `turn`, else 0 (§3.5: one turn)."""
    a = st.get("active") or {}
    return int(a.get("chara_id") or 0) if int(a.get("turn") or 0) == int(turn) else 0


def wisdom_on(st: dict, turn: int, goddess: int) -> bool:
    return active_goddess(st, turn) == goddess


# ============================================================ fragments ===

def slot(st: dict, n: int):
    v = st["slots"].get(str(n))
    return (int(v[0]), int(v[1])) if v else None


def fragments_held(st: dict) -> int:
    return sum(1 for n in M.FRAGMENT_SLOTS if slot(st, n))


def wisdom_ready(st: dict) -> bool:
    return slot(st, M.WISDOM_SLOT) is not None


def offers_blocked(st: dict, turn: int) -> bool:
    """No fragment is offered on turns 1-2, on the final's turn, while a wisdom
    waits to be used, or on the turn one was used (§3.4)."""
    return (int(turn) < FIRST_OFFER_TURN or int(turn) >= M.FINAL_TURN or wisdom_ready(st)
            or int((st.get("active") or {}).get("turn") or 0) == int(turn))


def slot_bonus(st: dict) -> dict:
    """{type: F_t} -- slots 1-14, fragments and crystals alike (§5.2)."""
    out: dict = {}
    for n in range(1, M.WISDOM_SLOT):
        s = slot(st, n)
        if not s:
            continue
        t = M.type_of(s[0])
        out[t] = out.get(t, 0) + M.slot_value(s[1])
    return out


def _fuse(full_state: dict, st: dict, target: int) -> None:
    left = slot(st, M.FUSION[target][0])
    right = left and slot(st, M.FUSION[target][1])
    if not right or slot(st, target):
        return
    rng = rng_for(full_state, "fuse", st["fragments_total"], target)
    if target == M.WISDOM_SLOT:
        a, b = M.goddess_of(left[0]), M.goddess_of(right[0])
        if a == b:
            goddess = a
        else:
            # one of the two crystals' goddesses: the one more of the eight fragments
            # carry, a tie is a coin (1,063 real mixed wisdoms: never the third goddess)
            count = {a: 0, b: 0}
            for n in M.FRAGMENT_SLOTS:
                s = slot(st, n)
                if s and M.goddess_of(s[0]) in count:
                    count[M.goddess_of(s[0])] += 1
            goddess = rng.choice((a, b)) if count[a] == count[b] else max(count, key=count.get)
        st["slots"][str(target)] = [goddess, 0]
        return
    goddess = M.goddess_of(left[0])
    same = goddess == M.goddess_of(right[0])
    type_ = M.type_of(left[0]) if rng.random() < LEFT_TYPE_CHANCE else M.type_of(right[0])
    merged = target in M.MERGED_SLOTS
    column = ((M.COL_MERGED_SAME if same else M.COL_MERGED_MIXED) if merged
              else (M.COL_CRYSTAL_SAME if same else M.COL_CRYSTAL_MIXED))
    sid = M.spirit_id(goddess, type_)
    st["slots"][str(target)] = [sid, M.effect_group(sid, column)]


def add_fragment(full_state: dict, sid: int, count: int = 1) -> int:
    """Place `count` copies of a fragment in the next free slots and fuse
    whatever pairs complete (§3.4). Returns how many landed. Each fragment of
    a stat type is a level point for its facility (§6)."""
    st = state(full_state)
    landed = 0
    for _ in range(int(count)):
        free = next((n for n in M.FRAGMENT_SLOTS if not slot(st, n)), None)
        if free is None:
            break
        st["slots"][str(free)] = [int(sid), M.effect_group(sid, M.COL_FRAGMENT)]
        st["fragments_total"] = int(st["fragments_total"]) + 1
        landed += 1
        fac = M.TYPE_FACILITY.get(M.type_of(sid))
        if fac:
            st["level_points"][str(fac)] = int(st["level_points"].get(str(fac), 0)) + POINTS_FRAGMENT
        for target in (9, 10, 11, 12, 13, 14, 15):
            _fuse(full_state, st, target)
    if landed:
        log.info("venus: +%s fragment %s -> %s held%s", landed, sid, fragments_held(st),
                 " (wisdom ready)" if wisdom_ready(st) else "")
    return landed


def spirit_info_array(st: dict) -> list:
    out = []
    for n in range(1, M.WISDOM_SLOT + 1):
        s = slot(st, n)
        if s:
            out.append({"spirit_num": n, "spirit_id": s[0], "effect_group_id": s[1]})
    return out


# =============================================================== offers ===

def _roll_type(rng: random.Random, command_id: int, ctype: int, friend: bool = False) -> int:
    types = list(range(1, 7))
    if ctype != 1:
        return rng.choice(types)
    fav = FAVOURED_TYPES.get(command_id, ())
    if friend:
        return rng.choice(fav)
    return rng.choices(types, weights=[FAVOURED_WEIGHT if t in fav else 1 for t in types])[0]


def roll_offers(full_state: dict, chara_info: dict, turn: int, home_commands) -> list:
    """This turn's pre-rolled fragment per command (§3.2), once per turn.
    Rows are [command_type, base command_id, spirit_id, is_boost], one per
    command; command_info_rows serves those the screen has enabled."""
    st = state(full_state)
    if int(st["offers"].get("turn") or 0) == int(turn) and st["offers"].get("rows") is not None:
        return st["offers"]["rows"]
    rows: list = []
    if not offers_blocked(st, turn):
        rng = rng_for(full_state, "offer", turn)
        seven = fragments_held(st) >= 7
        goal = _is_goal_turn(chara_info, turn)
        all_friend = wisdom_on(st, turn, M.BYERLEY)
        trainings = {formula.SUMMER_TO_BASE.get(int(c.get("command_id") or 0), int(c.get("command_id") or 0)): c
                     for c in home_commands or () if int(c.get("command_type") or 0) == 1}
        for cid in (101, 102, 103, 105, 106):
            if cid not in trainings:
                continue
            goddess = rng.choice(M.GODDESSES)
            partners = trainings[cid].get("training_partner_array") or ()
            served = int(trainings[cid].get("command_id") or cid)
            boost = formula.is_friendship_training(chara_info, served, partners, all_friend)
            type_ = _roll_type(rng, cid, 1, boost)
            if boost and cid == 106:
                boost = rng.random() < WIT_BOOST_CHANCE
            rows.append([1, cid, M.spirit_id(goddess, type_), int(boost and not seven)])
        for ctype, cid in ((3, 0), (4, 401), (7, 701)):
            goddess = rng.choice(M.GODDESSES)
            type_ = _roll_type(rng, cid, ctype)
            boost = rng.random() < BOOST_CHANCE.get(ctype, 0)
            if ctype == 4 and goal:
                boost = True
            rows.append([ctype, cid, M.spirit_id(goddess, type_), int(boost and not seven)])
    st["offers"] = {"turn": int(turn), "rows": rows}
    return rows


def _is_goal_turn(chara_info: dict, turn: int) -> bool:
    try:
        return int(turn) in _smt()._forced_race_turns(tuple(chara_info.get("route_race_id_array") or ()))
    except Exception:                                  # noqa: BLE001
        return False


def offer_for(st: dict, turn: int, ctype: int, command_id: int):
    """(spirit_id, count) the command taken on `turn` earns, or None."""
    if int(st["offers"].get("turn") or 0) != int(turn) or offers_blocked(st, turn):
        return None
    cid = formula.SUMMER_TO_BASE.get(int(command_id or 0), int(command_id or 0))
    if ctype == 3:
        cid = 0
    for row in st["offers"].get("rows") or ():
        if int(row[0]) == int(ctype) and int(row[1]) == cid:
            return int(row[2]), 2 if int(row[3]) else 1
    return None


def command_info_rows(st: dict, turn: int, home_info: dict) -> list:
    """One row per enabled training, outing (as id 0), race and rest of the screen, under the id
    it is served with, 601-605 in camp; no x2 once seven fragments are held (8,414 of 8,414 real)."""
    if int(st["offers"].get("turn") or 0) != int(turn) or offers_blocked(st, turn):
        return []
    rows = {(r[0], r[1]): r for r in st["offers"].get("rows") or ()}
    seven, out = fragments_held(st) >= 7, {}
    for c in (home_info or {}).get("command_info_array") or ():
        ctype = int(c.get("command_type") or 0)
        cid = 0 if ctype == 3 else int(c.get("command_id") or 0)
        row = rows.get((ctype, formula.SUMMER_TO_BASE.get(cid, cid)))
        if row and c.get("is_enable"):
            out[ctype, cid] = {"command_type": ctype, "command_id": cid, "spirit_id": row[2],
                               "is_boost": 0 if seven else row[3]}
    return [out[k] for k in sorted(out)]


# =============================================================== wisdom ===

class Refused(Exception):
    pass


def use_wisdom(full_state: dict, chara_info: dict, turn: int) -> int:
    """spirit_use (§3.5): the wisdom's goddess levels up, her one-turn effect
    starts, and Darley's immediate energy +50 / mood to max lands."""
    st = state(full_state)
    if not wisdom_ready(st):
        raise Refused("no wisdom to use")
    goddess = slot(st, M.WISDOM_SLOT)[0]
    st["levels"][str(goddess)] = min(5, level(st, goddess) + 1)
    group = M.wisdom_group(goddess)
    st["active"] = {"chara_id": goddess, "group": group, "turn": int(turn)}
    st["uses"].append({"set_id": len(st["uses"]) + 1, "spirit_info_array": spirit_info_array(st),
                       "venus_spirit_active_effect_info_array": active_rows(st, turn)})
    st["wisdom_uses"] = int(st["wisdom_uses"]) + 1
    st["cleared_turn"] = int(turn)
    st["offers"] = {"turn": int(turn), "rows": []}
    for etype, v1, v2, _v3, _v4 in M.effects(group):
        if etype != M.EFF_INSTANT:
            continue
        if v1 == 10:        # energy
            mv = max(int(chara_info.get("max_vital") or 100), int(chara_info.get("vital") or 0))
            chara_info["vital"] = min(mv, int(chara_info.get("vital") or 0) + v2)
        elif v1 == 20:      # mood
            chara_info["motivation"] = max(1, min(5, int(chara_info.get("motivation") or 3) + v2))
    log.info("venus: wisdom %s used on turn %s -> levels %s", goddess, turn, st["levels"])
    return goddess


def clear_after_use(st: dict, turn: int) -> None:
    """The table empties with the first command after a use (§3.4)."""
    used = int(st.get("cleared_turn") or 0)
    if used and int(turn) >= used and wisdom_ready(st):
        st["slots"] = {}
        st["cleared_turn"] = 0


def active_rows(st: dict, turn: int) -> list:
    a = st.get("active") or {}
    if int(a.get("turn") or 0) != int(turn):
        return []
    return [{"chara_id": int(a["chara_id"]), "effect_group_id": int(a["group"]),
             "begin_turn": int(turn), "end_turn": int(turn)}]


def race_mult(st: dict, turn: int) -> float:
    """Darley's wisdom multiplies race rewards by 1.35, per line (§7.4)."""
    return DARLEY_RACE_MULT if wisdom_on(st, turn, M.DARLEY) else 1.0


# ============================================================== levels ===

def facility_level(full_state: dict, command_id: int) -> int:
    smt = _smt()
    career = (full_state.get(smt.STATE_KEY) or {}).get("data") or {}
    return int(smt._facility_levels(career).get(str(command_id), 1))


def owed_levels(full_state: dict) -> list:
    """[(facility, level)] the points have reached but no banner has shown."""
    st = state(full_state)
    out = []
    for cmd in formula.TRAINING_COMMANDS:
        target = min(MAX_LEVEL, 1 + int(st["level_points"].get(str(cmd), 0)) // POINTS_PER_LEVEL)
        have = max(facility_level(full_state, cmd), int(st["shown_levels"].get(str(cmd), 1)))
        for lv in range(have + 1, target + 1):
            out.append((cmd, lv))
    return out


def raise_facility(full_state: dict, chara_info: dict, command_id: int, lv: int) -> None:
    """A 400005100 banner resolves: the facility shows its new level in this
    very reply (§6)."""
    smt = _smt()
    career = (full_state.get(smt.STATE_KEY) or {}).get("data") or {}
    levels = smt._facility_levels(career)
    new = max(int(levels.get(str(command_id), 1)), min(MAX_LEVEL, int(lv)))
    levels[str(command_id)] = new
    state(full_state)["shown_levels"][str(command_id)] = new
    tla = chara_info.setdefault("training_level_info_array", [])
    entry = next((e for e in tla if e.get("command_id") == command_id), None)
    if entry:
        entry["level"] = new
    else:
        tla.append({"command_id": command_id, "level": new})


def add_race_points(full_state: dict, won: bool) -> None:
    st = state(full_state)
    for cmd in formula.TRAINING_COMMANDS:
        st["level_points"][str(cmd)] = int(st["level_points"].get(str(cmd), 0)) + (
            POINTS_RACE_WIN if won else POINTS_RACE_LOSS)


# ============================================================ previews ===

def preview_flags(st: dict, turn: int) -> dict:
    return {"all_friend": wisdom_on(st, turn, M.BYERLEY), "level6": wisdom_on(st, turn, M.DARLEY)}


def refresh_preview(full_state: dict, chara_info: dict, home_info: dict, card_levels=None) -> bool:
    """Recompute this turn's bonus lines and fragment offers from the
    facilities about to be served, and remember them: exec_command pays and
    grants exactly these."""
    st = state(full_state)
    turn = served_turn(full_state, chara_info)
    commands = [c for c in (home_info or {}).get("command_info_array") or ()]
    before = (st["preview"], st["offers"])  # both are replaced below, never changed in place: no copy needed
    flags = preview_flags(st, turn)
    fb = slot_bonus(st)
    g = training_pct(st)
    ed = energy_down(st)
    bonus, partners = {}, {}
    for c in commands:
        if int(c.get("command_type") or 0) != 1:
            continue
        cmd = int(c["command_id"])
        partners[str(cmd)] = list(c.get("training_partner_array") or ())
        bonus[str(cmd)] = formula.bonus_params(
            chara_info, cmd, int(c.get("level") or 1), c.get("training_partner_array") or (),
            card_levels, slot_bonus=fb, training_pct=g, energy_down=ed, **flags)
    st["preview"] = {"turn": turn, "bonus": bonus, "partners": partners}
    roll_offers(full_state, chara_info, turn, commands)
    return (st["preview"], st["offers"]) != before


def preview_partners(st: dict, turn: int, command_id: int) -> list:
    """Who stood on a facility on the screen the player trained from."""
    pv = st["preview"]
    if int(pv.get("turn") or 0) != int(turn):
        return []
    return list((pv.get("partners") or {}).get(str(command_id)) or ())


def preview_bonus(st: dict, turn: int, command_id: int) -> list:
    pv = st["preview"]
    if int(pv.get("turn") or 0) != int(turn):
        return []
    return [dict(p) for p in pv["bonus"].get(str(command_id)) or ()]


# ====================================================== special races ===

def sprace_group(turn: int) -> int:
    return M.sprace_turns().get(int(turn or 0), 0)


def sprace_pending(st: dict, turn: int) -> bool:
    return bool(sprace_group(turn)) and int(turn) not in [int(t) for t in st["done_races"]]


def _category(distance: int) -> str:
    return "short" if distance <= 1400 else "mile" if distance <= 1800 else "middle" if distance <= 2400 else "long"


def best_category(race_history) -> tuple:
    """The ground+distance class raced most, ties by CATEGORY_ORDER (§7.1).
    Only the trainee's ordinary races count; with none, turf middle [INFERRED]."""
    tally: dict = {}
    for h in race_history or ():
        pid = int(h.get("program_id") or 0)
        if M.is_special_program(pid):
            continue
        course = M.program_course(pid)
        if course:
            key = (course[0], _category(course[1]))
            tally[key] = tally.get(key, 0) + 1
    if not tally:
        return (1, "middle")
    return max(CATEGORY_ORDER, key=lambda k: (tally.get(k, 0), -CATEGORY_ORDER.index(k)))


def pick_program(race_group: int, race_history, rng: random.Random) -> int:
    programs = M.group_programs(race_group)
    ground, cat = best_category(race_history)
    pool = [p for p, g, d in programs if g == ground and _category(d) == cat]
    pool = pool or [p for p, _g, d in programs if _category(d) == cat] or [p for p, _g, _d in programs]
    return rng.choice(pool) if pool else 0


def announce(full_state: dict, chara_info: dict, turn: int) -> dict:
    """The announcement resolves: the program, weather and ground are drawn
    and ps 12 follows (§2.3)."""
    st = state(full_state)
    sp = st["sprace"]
    if int(sp.get("turn") or 0) == int(turn) and sp.get("program_id"):
        return sp
    group = sprace_group(turn)
    smt = _smt()
    history = ((full_state.get(smt.STATE_KEY) or {}).get("data") or {}).get("race_history") or []
    rng = rng_for(full_state, "sprace", turn)
    program = pick_program(group, history, rng)
    # The race runs in the conditions the shared simulation uses for it, so
    # the card the client shows and the race agree.
    cond = smt._career_race_conditions(program, chara_info)
    st["sprace"] = {"turn": int(turn), "group": group, "program_id": program,
                    "weather": int(cond["weather"]), "ground_condition": int(cond["ground_condition"]),
                    "stage": "announced"}
    log.info("venus: special race %s on turn %s -> program %s", group, turn, program)
    return st["sprace"]


def race_condition(st: dict, turn: int):
    sp = st["sprace"]
    if int(sp.get("turn") or 0) == int(turn) and sp.get("program_id") and sp.get("stage") != "out":
        return {"program_id": int(sp["program_id"]), "weather": int(sp["weather"]),
                "ground_condition": int(sp["ground_condition"])}
    return []


def _npc_rows(row_ids) -> list:
    from ... import master_data
    marks = ",".join("?" * len(row_ids))
    return [dict(r) for r in master_data.query(
        f"SELECT * FROM single_mode_npc WHERE id IN ({marks}) ORDER BY id", tuple(row_ids))]


def _fits(row: dict, ground: int, distance: int, ground_floor: int, distance_floor: int) -> bool:
    return (int(row["proper_ground_dirt" if ground == 2 else "proper_ground_turf"]) >= ground_floor
            and int(row[_smt()._distance_col(distance)]) >= distance_floor)


def _career_rivals(chara: int) -> set:
    """The charas a career meets as scripted rivals: they stay out of GUR, WBC and SWBC (real: 0 of
    743 fields). A condition_type 2 row with a turn does not count (those 26 runners are there)."""
    from ... import master_data
    return {int(r["rival_chara_id"]) for r in master_data.query(
        "SELECT rival_chara_id FROM single_mode_rival WHERE chara_id=? AND (condition_type!=2 OR turn=0)", (chara,))}


def named_pool(race_group: int, program_id: int, chara_info: dict) -> list:
    """The npc rows a special race draws its named runners from: the charas with a <chara>900 row,
    in that row for the GM final and in their base row (chara x 10) before it, B or better on the
    distance and C or better on the ground. ponytail: the real server favours some of them about
    2.5 to 1; which ones is in no table, so ours draws evenly."""
    from ... import master_data
    trainee = int(chara_info.get("card_id") or 0) // 100
    final = race_group == 50004
    out = {trainee} if final else {trainee} | _career_rivals(trainee)
    charas = [int(r["chara_id"]) for r in master_data.query(
        "SELECT chara_id FROM single_mode_npc WHERE id = chara_id * 1000 + 900 "
        "AND chara_id BETWEEN 1000 AND 1999 ORDER BY id")]
    ground, distance = M.program_course(program_id) or (1, 2000)
    key = (ground, _category(distance))
    also, never = ((), ()) if final else (POOL_ALSO.get(key, ()), POOL_NEVER.get(key, ()))
    return [r for r in _npc_rows([c * 1000 + 900 if final else c * 10 for c in charas if c not in out])
            if r["chara_id"] not in never and (r["chara_id"] in also or _fits(r, ground, distance, 5, 6))]


def _runner(opp: dict, row: dict, race_group: int, rng: random.Random) -> dict:
    """The race's own numbers on a named runner or a mob: rounded up, one of her best styles, and in
    GUR 1-3 skills short (real: 511 / 486 / 489 named runners)."""
    base, width = FIELD_FACTOR[race_group]
    for stat, col, b in zip(("speed", "stamina", "power", "guts", "wiz"),
                            ("speed", "stamina", "pow", "guts", "wiz"), base):
        opp[stat] = math.ceil(int(row[col]) * (b + rng.uniform(0, width)))
    styles = [int(row[f"proper_running_style_{s}"]) for s in ("nige", "senko", "sashi", "oikomi")]
    opp["running_style"] = rng.choice([i for i, v in enumerate(styles, 1) if v == max(styles)])
    skills = _smt()._npc_skills(row)
    if race_group == 50001:
        keep = max(0, len(skills) - rng.randint(1, 3))
        skills = [skills[i] for i in sorted(rng.sample(range(len(skills)), keep))]
    opp["skill_array"] = skills
    opp["motivation"] = rng.randint(int(row["motivation_min"]), int(row["motivation_max"]))
    return opp


def _named_opponent(row: dict, race_group: int, rng: random.Random) -> dict:
    """A named runner as the real special races serve one: no card, and the plain
    dress in GUR, her row's own dress in the other three."""
    chara = int(row["chara_id"])
    out = {
        "viewer_id": 0, "trainer_name": "", "owner_viewer_id": 0,
        "trained_chara_id": int(row["id"]), "single_mode_chara_id": int(row["id"]),
        "nickname_id": 0, "card_id": None, "mob_id": 0, "chara_id": chara,
        "rarity": 3, "talent_level": 1,
        "race_dress_id": 1 if race_group == 50001 else int(row.get("race_dress_id") or chara * 100 + 1),
    }
    for k in ("proper_distance_short", "proper_distance_mile", "proper_distance_middle",
              "proper_distance_long", "proper_running_style_nige", "proper_running_style_senko",
              "proper_running_style_sashi", "proper_running_style_oikomi",
              "proper_ground_turf", "proper_ground_dirt"):
        out[k] = int(row.get(k) or 1)
    return _runner(out, row, race_group, rng)


def race_field(full_state: dict, chara_info: dict, program_id: int, count: int) -> list | None:
    """The special races' and the GM final's fields (§7.3, §8)."""
    group = next((g for g in (50001, 50002, 50003, 50004)
                  if int(program_id) in {p for p, _g, _d in M.group_programs(g)}), 0)
    if not group or count <= 0:
        return None
    rng = rng_for(full_state, "field", program_id, turn_of(chara_info))
    ground, distance = M.program_course(program_id)
    rows = _npc_rows(BOSS_ROWS) if group == 50004 else []
    rows += [r for r in _npc_rows(RIVAL_ROWS[group]) if _fits(r, ground, distance, 7, 7)]
    pool = named_pool(group, program_id, chara_info)
    seats = min(count, GUR_NAMED) if group == 50001 else count
    rows += rng.sample(pool, max(0, min(len(pool), seats - len(rows))))
    out = [_named_opponent(row, group, rng) for row in rows]
    mobs = _smt()._mob_opponents(chara_info, count - len(out), program_id=program_id, named_taken=count)
    by_id = {r["id"]: r for r in _npc_rows([o["trained_chara_id"] for o in mobs])}
    return (out + [_runner(o, by_id[o["trained_chara_id"]], group, rng) for o in mobs])[:count]


def reward_effects(full_state: dict, chara_info: dict, race_group: int, won: bool,
                   running_style: int, turn: int) -> list:
    """The result event's lines (§7.4), each paid floor(line x (1 + RB) x
    1.35 under Darley's wisdom); the goddess bonuses only on a win."""
    smt = _smt()
    st = state(full_state)
    idx = SPRACE_INDEX.get(race_group, 1)
    rb = smt._race_bonus_pct(chara_info, full_state)
    mult = (1 + rb / 100) * race_mult(st, turn)

    def pay(v):
        return int(v * mult + 1e-9)

    stats, sp = (WIN_BASE if won else LOSS_BASE)[idx]
    effects = [{"type": "all_stats", "value": f"+{pay(stats)}"},
               {"type": "skill_points", "value": f"+{pay(sp)}"}]
    if not won:
        return effects
    if level(st, M.DARLEY) >= idx:
        effects.append({"type": "skill_points", "value": f"+{pay(DARLEY_SP[idx])}"})
    if level(st, M.BYERLEY) >= idx:
        effects.append({"type": "random_stats", "value": f"+{pay(BYERLEY_STATS)}", "stat_count": idx})
    if level(st, M.GODOLPHIN) >= idx:
        rng = rng_for(full_state, "strategy", turn)
        for skill in style_hints(chara_info, running_style, idx, rng):
            effects.append({"type": "skill_hint", "skill_id": skill, "value": "+1"})
    if idx == 3:
        from . import producers
        effects += producers.gold_hint(full_state, producers.CUP_GOLD)
    effects.append({"type": "npc_bond", "target_id": 102, "value": "+5"})
    return effects


_STYLE_TAG = {1: "逃げ", 2: "先行", 3: "差し", 4: "追込"}


def style_hints(chara_info: dict, running_style: int, n: int, rng: random.Random) -> list:
    """n distinct white skills of the running style the race was run with
    (20262 進出開始 for 差し, §7.4) [INFERRED pool: rarity-1 skills whose
    condition names the style]."""
    from ... import master_data
    style = int(running_style or 3)
    rows = master_data.query(
        "SELECT id FROM skill_data WHERE rarity=1 AND id BETWEEN 200000 AND 209999 "
        "AND (condition_1 LIKE ? OR condition_2 LIKE ?)",
        (f"%running_style=={style}%", f"%running_style=={style}%"))
    pool = sorted(int(r["id"]) for r in rows)
    rng.shuffle(pool)
    return pool[:n]


# =============================================================== final ===

def gm_program(full_state: dict, chara_info: dict, race_history) -> int:
    rng = rng_for(full_state, "gm")
    return pick_program(M.GM_RACE_GROUP, race_history, rng)


# ============================================================ envelope ===

def evaluation_array(chara_info: dict) -> list:
    """venus_data_set.evaluation_info_array: the deck positions (chara 0,
    member_state 0), then every scenario partner no deck card represents,
    by partner id (member_state 1)."""
    out = [{"target_id": pos, "chara_id": 0, "member_state": 0}
           for pos in sorted(formula.RF.deck(chara_info))]
    for target, chara in npc_partners(chara_info):
        out.append({"target_id": target, "chara_id": chara, "member_state": 1})
    return out


def npc_partners(chara_info: dict) -> list:
    """[(partner_id, chara_id)] single_mode_unique_chara lists for scenario 5,
    minus those a deck card carries (§9.4)."""
    from ... import master_data
    deck_charas = {formula.RF.card_meta(sid)[3] for sid in formula.RF.deck(chara_info).values()}
    rows = master_data.query(
        "SELECT partner_id, chara_id FROM single_mode_unique_chara WHERE scenario_id=? "
        "ORDER BY partner_id", (SCENARIO_ID,))
    return [(int(r["partner_id"]), int(r["chara_id"])) for r in rows
            if int(r["chara_id"]) not in deck_charas]


def command_info_array(st: dict, chara_info: dict, home_info: dict, turn: int) -> list:
    """The bonus line, per command in home order (non-training ones empty). The energy given back
    shows what it leaves her: 23 energy, a cost of 26 and 5 back end at 2, so 2 (every real screen)."""
    rows = []
    for c in (home_info or {}).get("command_info_array") or ():
        ctype, cid = int(c.get("command_type") or 0), int(c.get("command_id") or 0)
        params = preview_bonus(st, turn, cid) if ctype == 1 else []
        cost = sum(p["value"] for p in c.get("params_inc_dec_info_array") or () if p["target_type"] == formula.TARGET_ENERGY)
        left = int(chara_info.get("vital") or 0) + cost
        for p in params:
            if p["target_type"] == formula.TARGET_ENERGY:
                p["value"] = max(0, left + p["value"]) - max(0, left)
        params = [p for p in params if p["value"]]
        rows.append({"command_type": ctype, "command_id": cid, "params_inc_dec_info_array": params})
    return rows


def data_set(full_state: dict, chara_info: dict, home_info: dict, *,
             race_start_info=None, race_scenario=None, race_reward_info=None) -> dict:
    st = state(full_state)
    turn = served_turn(full_state, chara_info)
    return {
        "race_start_info": race_start_info,
        "race_scenario": race_scenario,
        # The real Global server fills this on every reply, races included; never null.
        "command_info_array": command_info_array(st, chara_info, home_info, turn),
        "evaluation_info_array": evaluation_array(chara_info),
        "spirit_info_array": spirit_info_array(st),
        "venus_spirit_active_effect_info_array": active_rows(st, turn),
        "venus_chara_info_array": [] if turn < FIRST_OFFER_TURN else [       # real: empty on turns 1-2
            {"chara_id": g, "venus_level": level(st, g)} for g in M.GODDESSES],
        "venus_chara_command_info_array": command_info_rows(st, turn, home_info),
        "venus_race_condition": race_condition(st, turn),
        "venus_race_history_array": [dict(r) for r in st["races"]],
        "race_reward_info": race_reward_info,
        "live_item_id": 0,
    }


# ============================================================ the card ===

def link_card(chara_info: dict):
    """(position, 30137) when the goddesses' group card is in the deck."""
    for pos, sid in formula.RF.deck(chara_info).items():
        if sid == M.LINK_CARD:
            return pos, sid
    return None
