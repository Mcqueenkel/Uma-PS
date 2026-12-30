"""GRAND LIVE (scenario 3) -- the per-facility TOKEN preview, and banking it.

The scenario's command_info() and award_training_gains() hooks. Lifted out of
handlers/single_mode_team.py, where they sat among the shared career code they
borrow from; that code is reached through _smt(), a deferred import, because
single_mode_team imports the scenario registry.
"""

from __future__ import annotations

import copy
import logging
import random

from ... import career_events, training_formula
from . import impl as grand_live

log = logging.getLogger("uma-server")

# full_state key for the cached per-turn preview. The client is shown this roll
# and then trains against it, so exec_command banks THIS, never a fresh roll.
PREVIEW_KEY = "grand_live_token_preview"
# {base command: {stat: gain}} of the songs, written with every home preview.
SONG_BONUS_KEY = "song_bonus"
_TARGET_TYPE = {"speed": 1, "stamina": 2, "power": 3, "guts": 4, "wiz": 5, "skill_point": 30}


def _smt():
    from ...handlers import single_mode_team
    return single_mode_team


def song_bonus_params(full_state: dict, command_id) -> list:
    """What the songs add to this facility, on top of home_info's own numbers. The client
    shows the two apart (the music-note badge) and a training pays their sum: 573 of 573
    real trainings with a song active."""
    base = grand_live.CAMP_BASE.get(command_id, command_id)
    row = (full_state.get(SONG_BONUS_KEY) or {}).get(str(base)) or {}
    return [{"target_type": _TARGET_TYPE[k], "value": v} for k, v in row.items()]


def command_info(full_state: dict, chara_info: dict, home_commands):
    """live_data_set.command_info_array -- the per-facility TOKEN preview, the
    exact parallel of home_info's per-facility STAT preview, plus the songs' own
    stat row (rebuilt every time: a lesson changes it mid-turn).

    The roll is CACHED per turn: the client shows this preview and then trains
    against it, so re-rolling the colour on the next response would mean the
    player banks a different token than the one they were promised.

    Returns (commands, rolled) -- `rolled` tells the caller a NEW roll was made
    and therefore needs persisting."""
    smt = _smt()
    turn = chara_info.get("turn")
    cache = full_state.get(PREVIEW_KEY)
    if isinstance(cache, dict) and cache.get("turn") == turn:
        commands = copy.deepcopy(cache.get("commands") or [])
        for c in commands:
            c["params_inc_dec_info_array"] = song_bonus_params(full_state, c.get("command_id"))
        return commands, False

    # career_salt: single_mode_chara_id is the same in every career of a trainee card
    rng = random.Random(f"gltok:{career_events.career_salt(full_state)}:{turn}")
    by_id = {c.get("command_id"): c for c in (home_commands or [])
             if isinstance(c, dict)}
    # Before the lessons unlock the facilities show NO token icons at all --
    # 0 of 5 through turn 4 in the capture, 5 of 5 from turn 5, i.e. the turn
    # after "Bring Back the Grand Concert!". Showing them early advertised a
    # currency the player can't spend yet (live-reported).
    if not grand_live.tokens_visible(full_state, turn):
        commands = [{"command_type": 1, "command_id": cmd,
                     "performance_inc_dec_info_array": [],
                     "params_inc_dec_info_array": []}
                    for cmd in grand_live.TRAINING_COMMAND_IDS]
        return commands, False
    commands = []
    open_day = any(c.get("command_type") == 1 and c.get("is_enable", 1) for c in by_id.values())
    for cmd in grand_live.TRAINING_COMMAND_IDS:
        entry = by_id.get(cmd)
        served = cmd
        if entry is None:                       # summer camp serves 601-605
            camp_id = smt._CAMP_ID_BY_BASE.get(cmd)
            entry = by_id.get(camp_id)
            if entry is not None:
                served = camp_id
        partners = list((entry or {}).get("training_partner_array") or [])
        rainbow = _is_rainbow_training(chara_info, partners, cmd)
        # Facility level feeds the token formula's base (S + F), so read the
        # level the screen is actually showing rather than assuming 1.
        level = (entry or {}).get("level") or 1
        commands.append({
            "command_type": 1, "command_id": served,
            # a race day shows no tokens; a day with one facility open (Gold Ship's pick) shows them all
            "performance_inc_dec_info_array": [] if entry and not open_day
            else grand_live.token_preview(
                cmd, _support_chara_ids(chara_info, partners), rainbow, rng,
                facility_level=level,
                supporter_count=_supporter_count(partners),
                link_supporters=len((grand_live.link_chara_ids() | {grand_live.LIGHT_HELLO[0]}).intersection(partners))),
            "params_inc_dec_info_array": song_bonus_params(full_state, served),
        })
    full_state[PREVIEW_KEY] = {"turn": turn,
                                     "commands": copy.deepcopy(commands)}
    return commands, True


def _support_chara_ids(chara_info: dict, positions) -> list:
    """The character ids of the SUPPORT CARDS standing in these deck positions.

    Scenario NPCs (Tazuna 101, the Director 102, the Reporter 103, ...) share the
    partner list but are NOT support cards, so they are dropped; recruited
    supporters are counted separately by _supporter_count, because they add to
    C but never earn the link bonus."""
    by_pos = {c.get("position"): c.get("support_card_id")
              for c in (chara_info.get("support_card_array") or [])}
    out = []
    for pos in positions:
        card_id = by_pos.get(pos)
        if card_id:
            out.append(grand_live.support_card_chara(card_id))
    return out


def _supporter_count(positions) -> int:
    """Recruited scenario supporters standing in the facility. They ride the
    partner array under their own chara_id (>= 1000), and they DO count toward
    C -- the capture's lone Smart Falcon pays 11 on a lvl-1 facility, not 10.
    The fixed NPCs (101-106: Director, Reporter, ...) do not."""
    return sum(1 for pos in positions if int(pos or 0) >= 1000)


def _is_rainbow_training(chara_info: dict, positions, command_id: int) -> bool:
    """Friendship (rainbow) training: a support at bond >= 80 standing in its
    OWN specialty facility. That is what doubles token throughput, so it decides
    whether this facility pays one colour or two.

    The specialty match is NOT optional -- bond >= 80 alone would call a Speed
    card parked in the Guts facility a rainbow and hand out double tokens for a
    training that isn't one. Same rule training_formula applies for the stat
    gains (`card_type_num == fac and bond >= 80`), read from the same tables so
    the two can't drift."""
    smt = _smt()
    facility = training_formula._facility_index_for(command_id)
    if facility is None:
        return False
    by_pos = {c.get("position"): c.get("support_card_id")
              for c in (chara_info.get("support_card_array") or [])}
    for pos in positions:
        if smt._bond_of(chara_info, pos) < _RAINBOW_BOND:
            continue
        card = training_formula.CARD_BY_ID.get(str(by_pos.get(pos)))
        if card is None:
            continue
        card_type = card.get("type")
        if card_type in training_formula.CARD_TYPE_NAMES and \
                training_formula.CARD_TYPE_NAMES.index(card_type) == facility:
            return True
    return False


_RAINBOW_BOND = 80


def award_tokens(full_state: dict, chara_info: dict, payload: dict) -> None:
    """Credit this turn's performance tokens after a real facility training.

    Only command_type 1 on a training facility pays: Rest, outings, the
    infirmary and races produce no tokens, which is exactly why pressing Rest is
    the scenario's actual loss condition.

    Reached as the scenario's award_training_gains hook, so it runs only for a
    Grand Live career -- the is_active guard it used to open with is now the
    registry lookup that found this scenario."""
    if payload.get("command_type") != 1:
        return
    command_id = payload.get("command_id")
    if grand_live.CAMP_BASE.get(command_id, command_id) not in grand_live.TRAINING_COMMAND_IDS:
        return
    cache = full_state.get(PREVIEW_KEY) or {}
    if cache.get("turn") != payload.get("current_turn"):
        return          # no preview was shown for this turn; promise nothing
    for entry in cache.get("commands") or ():
        if entry.get("command_id") == command_id:
            grand_live.award_tokens(full_state, entry.get("performance_inc_dec_info_array"))
            return
