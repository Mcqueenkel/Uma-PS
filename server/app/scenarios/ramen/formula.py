"""RAMEN (scenario 14) -- the training numbers: the home preview, the
scenario's own bonus line on top of it, and the learning-gauge preview.

All three are fitted to the real JP server, not guessed; docs/JP_RAMEN_SCENARIO.md
§3 and §6 carry the derivations and match rates. In short:

    home   = min(100, floor((base + card bonuses) x friendship x mood
                            x training effect x (1 + 0.05 x bodies) x growth))
             then the 1200 halving                                 15,375/15,378
    bonus  = floor(home_pre x (1 + S) x (1 + F)), halved, minus home,
             capped at 100 + this turn's limit break                 ~99% (§6.2)
    gauge  = base split, +2 on a friendship training, the bubble adding
             1 + cards + NPCs/2 (7 at most)                            76k/76k

Where this differs from training_formula.calculate_training_gain, and why the
scenario computes its own number instead of feeding that one:
  * the facility base values are per LEVEL (master only has level 1 and the
    summer rows); the shared ~9%/level multiplier is not what JP does;
  * NPC charas (partner id >= 1000) are bodies, +5% each; 101-103 are not;
  * cards are read from master at their real level, including JP-only ones and
    unique effect type 101 (bond-gated) that cards.json does not know;
  * a stat or SP gain is capped at 100 per training before the halving.
"""

from __future__ import annotations

import functools
import math

from ... import master_data
from ... import training_formula as tf

TRAINING_COMMANDS = (101, 105, 102, 103, 106)
SUMMER_TO_BASE = {601: 101, 602: 105, 603: 102, 604: 103, 605: 106}
BASE_TO_SUMMER = {v: k for k, v in SUMMER_TO_BASE.items()}
STATS = ("speed", "stamina", "power", "guts", "wiz")
TARGET_SP = 30
TARGET_ENERGY = 10

# FACILITY BASE VALUES PER LEVEL {command: {level: {target_type: value}}}.
# master.mdb's single_mode_training_effect holds scenario 14's level-1 rows and
# the summer (601-605 = level 5) rows only; levels 2-4 are fitted from 15,378
# real previews, and every level reproduces them exactly. Guts Lv4 speed (3) is
# the one cell never observed: it sits between Lv3's 2 and Lv5's 3.
BASE = {
    101: {1: {1: 11, 3: 2}, 2: {1: 12, 3: 2}, 3: {1: 13, 3: 2}, 4: {1: 14, 3: 3}, 5: {1: 15, 3: 4}},
    105: {1: {2: 10, 4: 3}, 2: {2: 11, 4: 4}, 3: {2: 12, 4: 4}, 4: {2: 13, 4: 5}, 5: {2: 14, 4: 6}},
    102: {1: {2: 6, 3: 9}, 2: {2: 6, 3: 10}, 3: {2: 6, 3: 11}, 4: {2: 7, 3: 12}, 5: {2: 8, 3: 13}},
    103: {1: {1: 2, 3: 2, 4: 11}, 2: {1: 2, 3: 2, 4: 12}, 3: {1: 2, 3: 2, 4: 13},
          4: {1: 3, 3: 3, 4: 14}, 5: {1: 3, 3: 3, 4: 15}},
    106: {1: {1: 3, 5: 7}, 2: {1: 3, 5: 8}, 3: {1: 3, 5: 9}, 4: {1: 4, 5: 10}, 5: {1: 5, 5: 11}},
}
BASE_SP = 7                  # every facility, every level
# Energy by level, fitted the same way; the summer ids use master's own rows.
ENERGY = {
    101: {1: -20, 2: -21, 3: -22, 4: -24, 5: -26},
    105: {1: -20, 2: -21, 3: -22, 4: -24, 5: -26},
    102: {1: -21, 2: -22, 3: -23, 4: -25, 5: -27},
    103: {1: -21, 2: -22, 3: -23, 4: -25, 5: -27},
    106: {1: 5, 2: 5, 3: 5, 4: 5, 5: 5},
}
SUMMER_ENERGY = {601: -25, 602: -26, 603: -27, 604: -27, 605: 5}
PREVIEW_CAP = 100            # a stat or SP gain per training, before halving
MOOD = {1: -20, 2: -10, 3: 0, 4: 10, 5: 20}
NPC_BODY_MIN_ID = 1000       # partner ids at or above this are NPC charas
FRIENDSHIP_BOND = 80

_EFFECT_COLUMNS = tf._EFFECT_LEVEL_COLUMNS


@functools.lru_cache(maxsize=1024)
def card_meta(support_card_id: int) -> tuple:
    """(support_card_type, facility command_id, rarity, chara_id)."""
    row = master_data.query_one(
        "SELECT support_card_type, command_id, rarity, chara_id FROM support_card_data "
        "WHERE id=?", (int(support_card_id or 0),))
    if row is None:
        return (0, 0, 0, 0)
    return (int(row["support_card_type"] or 0), int(row["command_id"] or 0),
            int(row["rarity"] or 1), int(row["chara_id"] or 0))


def is_normal_card(support_card_id) -> bool:
    """A normal (stat-type) card, as opposed to a friend (2) or group (3) one."""
    return card_meta(support_card_id)[0] == 1


def max_level(support_card_id) -> int:
    return {1: 40, 2: 45, 3: 50}.get(card_meta(support_card_id)[2], 50)


@functools.lru_cache(maxsize=8192)
def card_effect(support_card_id: int, effect_type: int, level: int) -> float:
    """support_card_effect_table at the card's level (-1 = not defined yet)."""
    return tf.master_effect(support_card_id, effect_type, level)


def unique_effect(support_card_id: int, effect_type: int, bond: int, level: int,
                  chara_info: dict | None = None) -> float:
    """support_card_unique_effect, once the card's level unlocks it -- the
    shared lookup, bond-gated half (type 101: 30304 Meisho Doto is stamina +1
    and guts +1 at bond 80) and run-scaled 116/117 included."""
    total = tf.unique_effect(support_card_id, effect_type, level=level, bond=bond)
    if chara_info is not None:
        if tf.unique_params(support_card_id, tf.EFFECT_PER_OWNED_SKILL, level) or \
                tf.unique_params(support_card_id, tf.EFFECT_FACILITY_LEVEL_SUM, level):
            skills = [x.get("skill_id") for x in chara_info.get("skill_array") or ()]
            level_sum = sum(int(x.get("level") or 1)
                            for x in chara_info.get("training_level_info_array") or ())
            total += tf.situational_unique(support_card_id, effect_type, level,
                                           skills, level_sum)
        # Type 103, "N+ card types in the deck -> training effect +X%" (30088
        # Satono Diamond SSR): every L'Arc home-line miss was a 30088 deck, and
        # this gives 2640/2640 (docs/JP_LARC_SCENARIO.md §17.1). Types counted
        # off JP master: a normal card by its facility, friend, group.
        if effect_type == tf.EFFECT_TRAINING and tf.unique_params(
                support_card_id, tf.EFFECT_TRAINING_IF_DECK_TYPE_COUNT, level):
            total += tf._unique_conditional_training_bonus(
                support_card_id, tf.EFFECT_TRAINING_IF_DECK_TYPE_COUNT, level,
                deck_type_count=deck_type_count(chara_info))
    return total


# Training-effect uniques that depend on the facility, the energy, the fans or the deck's bonds
# (102, 104, 108-111, 114; 103 is in unique_effect). calculate_training_gain reads them for URA; this
# formula skipped them, so e.g. Maruzensky (30107, 111: +5% per facility level) trained low.
CONDITIONAL_TRAINING = (tf.EFFECT_TRAINING_IF_NOT_PREFERRED, tf.EFFECT_TRAINING_IF_FANS_GAINED,
                        tf.EFFECT_TRAINING_IF_MAX_ENERGY, tf.EFFECT_TRAINING_IF_DECK_BOND_SUM,
                        tf.EFFECT_TRAINING_IF_CARDS_IN_FACILITY, tf.EFFECT_TRAINING_IF_FACILITY_LEVEL,
                        tf.EFFECT_TRAINING_IF_CURRENT_ENERGY)


@master_data.context_cache(maxsize=4096)
def _conditional_types(sid: int, level: int) -> tuple:
    return tuple(effect for effect in CONDITIONAL_TRAINING if tf.unique_params(sid, effect, level))


def conditional_training(chara_info: dict, sid: int, bond: int, level: int, *, not_preferred: bool,
                         cards_in_facility: int, facility_level: int) -> float:
    by_pos, all_bonds = deck(chara_info), bonds(chara_info)
    return sum(tf._unique_conditional_training_bonus(
        sid, effect, level, not_preferred=not_preferred, bond=bond,
        total_fan=int(chara_info.get("fans") or 0), current_vital=int(chara_info.get("vital") or 0),
        max_vital=int(chara_info.get("max_vital") or 0),
        deck_bond_sum=sum(all_bonds.get(p, 0) for p in by_pos),
        cards_in_facility=cards_in_facility, facility_level=facility_level)
        for effect in _conditional_types(sid, level))


@master_data.context_cache(maxsize=65536)
def _own_effects(sid: int, bond: int, level: int, types: tuple) -> tuple:
    """The card's value (base + unique) for each effect type; () when its unique also counts the run's
    skills, facility levels or deck (unique_effect's chara_info half)."""
    if any(tf.unique_params(sid, t, level) for t in (tf.EFFECT_PER_OWNED_SKILL, tf.EFFECT_FACILITY_LEVEL_SUM,
                                                     tf.EFFECT_TRAINING_IF_DECK_TYPE_COUNT)):
        return ()
    return tuple(card_effect(sid, t, level) + unique_effect(sid, t, bond, level) for t in types)


def rainbow_extras(chara_info: dict, sid: int, level: int, card_levels=None) -> float:
    """The friendship % a rainbow card adds beyond its own effect: 106's stacks (Twin Turbo, from
    the caller's "stacks") and 107's low-energy bonus."""
    return (tf._friendship_stack_bonus(sid, level, ((card_levels or {}).get("stacks") or {}).get(sid, 0))
            + tf._low_energy_friendship_bonus(sid, level, int(chara_info.get("vital") or 0)))


def friendship_grants(chara_info: dict, cards, card_levels=None) -> tuple:
    """(training %, mood %) the facility's 113 cards add while a friendship training happens in it:
    30127 mood +60, JP 30182 training +15 (tf.friendship_granted; Light Hello's energy kind is in
    the energy code)."""
    training = mood = 0.0
    for sid, _b in cards:
        lv = int((card_levels or {}).get(sid) or max_level(sid))
        training += tf.friendship_granted(sid, lv, tf.EFFECT_TRAINING)
        mood += tf.friendship_granted(sid, lv, tf.EFFECT_MOOD)
    return training, mood


def deck_type_count(chara_info: dict) -> int:
    kinds = set()
    for sid in deck(chara_info).values():
        kind, cmd, _r, _c = card_meta(sid)
        if kind:
            kinds.add((kind, cmd if kind == 1 else 0))
    return len(kinds)


@functools.lru_cache(maxsize=512)
def growth(card_id: int) -> tuple:
    """The trainee's talent_* growth rates, in stat order."""
    row = master_data.query_one(
        "SELECT talent_speed, talent_stamina, talent_pow, talent_guts, talent_wiz "
        "FROM card_data WHERE id=?", (int(card_id or 0),))
    return tuple(int(row[i] or 0) for i in range(5)) if row else (0, 0, 0, 0, 0)


def base_values(command_id: int, level: int, table: dict | None = None,
                sp: int | None = None) -> dict:
    """{target_type: base} for a facility at a level; summer ids are level 5.
    `table` / `sp` let another scenario run this formula on its own per-level
    values (Onsen); None is this scenario's."""
    base = SUMMER_TO_BASE.get(command_id, command_id)
    lv = 5 if command_id in SUMMER_TO_BASE else max(1, min(5, int(level or 1)))
    out = dict((BASE if table is None else table).get(base, {}).get(lv, {}))
    if out:
        out[TARGET_SP] = BASE_SP if sp is None else sp
    return out


def energy_base(command_id: int, level: int) -> int:
    if command_id in SUMMER_ENERGY:
        return SUMMER_ENERGY[command_id]
    return ENERGY.get(command_id, {}).get(max(1, min(5, int(level or 1))), -20)


def deck(chara_info: dict) -> dict:
    """{position: support_card_id}."""
    return {int(c.get("position") or 0): int(c.get("support_card_id") or 0)
            for c in chara_info.get("support_card_array") or () if c.get("position")}


def bonds(chara_info: dict) -> dict:
    return {int(e.get("target_id") or 0): int(e.get("evaluation") or 0)
            for e in chara_info.get("evaluation_info_array") or () if isinstance(e, dict)}


def facility_cards(chara_info: dict, partners) -> list:
    """[(support_card_id, bond)] of the deck cards standing in a facility,
    copies placed by a region effect included."""
    if not partners:
        return []
    by_pos, bond = deck(chara_info), bonds(chara_info)
    return [(by_pos[p], bond.get(p, 0)) for p in partners or () if p in by_pos]


def npc_bodies(partners) -> int:
    return sum(1 for p in partners or () if int(p) >= NPC_BODY_MIN_ID)


def is_friendship_training(chara_info: dict, command_id: int, partners) -> bool:
    """A normal card of this facility's own type at bond >= 80 is standing in
    it (a friend or group card never counts)."""
    base = SUMMER_TO_BASE.get(command_id, command_id)
    for sid, bond in facility_cards(chara_info, partners):
        kind, cmd, _r, _c = card_meta(sid)
        if kind == 1 and cmd == base and bond >= FRIENDSHIP_BOND:
            return True
    return False


def home_raw(chara_info: dict, command_id: int, level: int, partners,
             card_levels: dict | None = None, table: dict | None = None,
             sp: int | None = None, friend_fn=None) -> dict:
    """{target_type: unfloored gain} for one facility, before the cap and the
    1200 halving (§6.1). `table` / `sp`: see base_values. `friend_fn(sid,
    kind, cmd, bond)` replaces the friendship test for a scenario that widens
    it (Grand Masters' group card and Byerley's wisdom); None is the normal
    rule."""
    base_cmd = SUMMER_TO_BASE.get(command_id, command_id)
    base = base_values(command_id, level, table, sp)
    if not base:
        return {}
    training = mood_up = 0.0
    friendship = 1.0
    any_rainbow = False
    bonus = {tt: 0.0 for tt in base}
    cards = facility_cards(chara_info, partners)
    deck_ids = list(deck(chara_info).values()) if cards else []
    types = (tf.EFFECT_TRAINING, tf.EFFECT_MOOD,
             *(tf.EFFECT_SKILL_POINT if tt == TARGET_SP else tf.EFFECT_STAT_BONUS_BASE + tt - 1 for tt in bonus))
    for sid, bond in cards:
        lv = int((card_levels or {}).get(sid) or max_level(sid))
        own = _own_effects(sid, bond, lv, types) or [
            card_effect(sid, t, lv) + unique_effect(sid, t, bond, lv, chara_info) for t in types]
        training += own[0]
        mood_up += own[1]
        for tt, value in zip(bonus, own[2:]):
            bonus[tt] += value
        # 120: this card's bonus from the deck's composition.
        if tf.unique_params(sid, tf.EFFECT_DECK_TYPE_STAT_BONUS, lv):
            deck_stats, deck_sp = tf.deck_type_stat_bonus(sid, bond, deck_ids, lv)
            for tt in bonus:
                bonus[tt] += deck_sp if tt == TARGET_SP else deck_stats[tt - 1]
        kind, cmd, _r, _c = card_meta(sid)
        if _conditional_types(sid, lv):  # most cards have no such unique
            training += conditional_training(
                chara_info, sid, bond, lv, not_preferred=cmd != base_cmd, cards_in_facility=len(cards),
                facility_level=5 if command_id in SUMMER_TO_BASE else max(1, min(5, int(level or 1))))
        rainbow = (friend_fn(sid, kind, cmd, bond) if friend_fn is not None
                   else kind == 1 and cmd == base_cmd and bond >= FRIENDSHIP_BOND)
        if rainbow:
            any_rainbow = True
            # a unique friendship bonus multiplies the base one (20062: 1.2 × 1.1)
            friendship *= ((1 + card_effect(sid, tf.EFFECT_FRIENDSHIP, lv) / 100)
                           * (1 + (unique_effect(sid, tf.EFFECT_FRIENDSHIP, bond, lv, chara_info)
                                   + rainbow_extras(chara_info, sid, lv, card_levels)) / 100))
    if any_rainbow:
        t, m = friendship_grants(chara_info, cards, card_levels)
        training, mood_up = training + t, mood_up + m
    bodies = len(cards) + npc_bodies(partners)
    motivation = int(chara_info.get("motivation") or 3)
    mood = 1 + MOOD.get(motivation, 0) * (1 + mood_up / 100) / 100
    talents = growth(chara_info.get("card_id"))
    out = {}
    for tt, value in base.items():
        if not value:
            continue
        grow = 1 + talents[tt - 1] / 100 if tt <= 5 else 1.0
        out[tt] = ((value + bonus[tt]) * friendship * mood * (1 + training / 100)
                   * (1 + 0.05 * bodies) * grow)
    return out


def capped(raw: float) -> int:
    """The shared rounding (floor(x + 4e-4), tf.floor_gain), then the 100-per-training cap."""
    return min(PREVIEW_CAP, tf.floor_gain(raw))


def displayed(chara_info: dict, target_type: int, gain: int) -> int:
    """A gain as the trainee actually receives it: 1200 halving and the stat
    cap for stats, unchanged for SP."""
    if target_type > 5:
        return gain
    stat = STATS[target_type - 1]
    cap_key = "max_wiz" if stat == "wiz" else f"max_{stat}"
    return tf._apply_stat_cap(gain, int(chara_info.get(stat) or 0),
                              int(chara_info.get(cap_key) or 9999))


def energy_down_factors(chara_info: dict, partners, card_levels=None, rainbow: bool = False) -> list:
    """Every energy-cost-down source in a facility as its own multiplier (the Japanese careers' rule:
    Onsen's captured costs need separate factors): a card's type 28 with its unique half summed in
    (30021, 30036, 20021: +5, as the shared energy_cost sums it; no recording holds them), its
    bond-gated half (30276: +5 at bond 60) and Light Hello's 113 cut while a friendship training
    happens here (`rainbow`, by the scenario's own test; real: 393 Grand Live facilities)."""
    out = []
    for sid, bond in facility_cards(chara_info, partners):
        lv = int((card_levels or {}).get(sid) or max_level(sid))
        base = (card_effect(sid, tf.EFFECT_ENERGY_COST_DOWN, lv)
                + tf.unique_effect(sid, tf.EFFECT_ENERGY_COST_DOWN, level=lv))
        if base > 0:
            out.append(1 - base / 100)
        gated = tf.bond_gated_effect(sid, tf.EFFECT_ENERGY_COST_DOWN, bond, lv)
        if gated > 0:
            out.append(1 - gated / 100)
        cut = tf.friendship_energy_down(sid, lv) if rainbow else 0
        if cut > 0:
            out.append(1 - cut / 100)
    return out


def facility_energy(base_energy: int, command_id: int, cards, card_levels=None) -> int:
    """A training's energy cost from the cards in its facility: type 28 at
    each card's REAL level, floored (Light Hello 30052 is 5% at level 30, not
    its max-level 10%), then her 113 -- a further 30% when any card's
    friendship training triggers in this facility (sweep 2026-10-11, 482
    real costs)."""
    levels = {sid: int((card_levels or {}).get(sid) or max_level(sid)) for sid, _b, _n in cards}
    cost = tf.energy_cost(base_energy, [sid for sid, _b, _n in cards],
                          {sid: b for sid, b, _n in cards}, levels)
    base_cmd = SUMMER_TO_BASE.get(command_id, command_id)
    if any(card_meta(sid)[0] == 1 and card_meta(sid)[1] == base_cmd and b >= FRIENDSHIP_BOND
           for sid, b, _n in cards):
        pct = sum(tf.friendship_energy_down(sid, levels[sid]) for sid, _b, _n in cards)
        cost = -int(math.floor(-cost * max(0.0, 1 - pct / 100) + 1e-9))
    return cost


def home_gains(chara_info: dict, command_id: int, level: int, partners,
               card_levels: dict | None = None) -> dict | None:
    """The home preview in calculate_training_gain's shape."""
    raw = home_raw(chara_info, command_id, level, partners, card_levels)
    if not raw:
        return None
    out = {}
    for tt, value in raw.items():
        gain = displayed(chara_info, tt, capped(value))
        if tt == TARGET_SP:
            out["skill_point"] = gain
        else:
            out[STATS[tt - 1]] = gain
    cards = [(sid, bond, None) for sid, bond in facility_cards(chara_info, partners)]
    base_energy = energy_base(command_id, level)
    if base_energy < 0:
        out["energy_cost"] = facility_energy(base_energy, command_id, cards, card_levels)
    else:
        out["energy_cost"] = tf.training_energy(
            base_energy, SUMMER_TO_BASE.get(command_id, command_id), cards)
    return out


def bonus_params(chara_info: dict, command_id: int, level: int, partners,
                 s_pct: float, s_sp_pct: float, f_pct: float, limits: dict,
                 card_levels: dict | None = None) -> list:
    """ramen_data_set.command_info_array's params for one facility (§6.2).

    A target is listed only when the multipliers lift it at all; its value is
    what that lift is worth after the halving and the stat cap, so a capped
    stat is listed at 0 -- both exactly as the real server serves them."""
    out = []
    raw = home_raw(chara_info, command_id, level, partners, card_levels)
    for tt in sorted(raw):
        s = s_sp_pct if tt == TARGET_SP else s_pct
        if not s and not f_pct:
            continue
        home_pre = capped(raw[tt])
        total_pre = int(math.floor(home_pre * (1 + s / 100) * (1 + f_pct / 100) + 1e-9))
        if total_pre <= home_pre:
            continue
        # The per-training limit (100 + this turn's limit break) caps the RAW
        # difference, before any halving: 93 -> 257 under a +40 limit break
        # shows 70, i.e. 140 halved (senior summer, SP and stats alike).
        delta = min(total_pre - home_pre, PREVIEW_CAP + int(limits.get(tt, 0)))
        out.append({"target_type": tt,
                    "value": _shown_bonus(chara_info, tt, home_pre, delta)})
    return out


def _shown_bonus(chara_info: dict, target_type: int, home_pre: int, delta: int) -> int:
    """The bonus line as displayed. Below 1200 it is the difference itself.
    At or above 1200 it is HALF the difference, floored but never below 1 --
    the real server halves the bonus on its own rather than halving the two
    totals and subtracting (6 -> 7 shows 1, 59 -> 70 shows 5). A gain that
    crosses 1200 pays its part below the line whole and the rest halved --
    and that halved rest is at least 1 (a total landing on 1201 shows the full
    line: Mecha 1128 + 39 + 34, 1133 + 22 + 46, 1180 + 16 + 5, 1195 + 4 + 2,
    and Twinkle Legends' one bonus miss; rounding the rest up instead breaks
    13 other Mecha rows -- docs/JP_MECHA_SCENARIO.md §5.2). The stat cap then
    clamps what is left after the home gain."""
    if target_type > 5:
        return delta
    stat = STATS[target_type - 1]
    current = int(chara_info.get(stat) or 0)
    room_1200 = tf.MAX_STAT_1200_HALVING - current
    if room_1200 <= 0:
        shown = max(1, delta // 2)
    else:
        home_below = min(home_pre, room_1200)
        total_below = min(home_pre + delta, room_1200)
        whole = total_below - home_below
        rest = delta - whole
        shown = max(1, whole + (max(1, rest // 2) if rest > 0 else 0))
    cap_key = "max_wiz" if stat == "wiz" else f"max_{stat}"
    room = (int(chara_info.get(cap_key) or 9999) - current
            - displayed(chara_info, target_type, home_pre))
    return max(0, min(shown, room))
