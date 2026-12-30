"""
Career (URA) event system -- Stage 2, built incrementally.

The real URA career fires events every turn: a response's unchecked_event_array
queues an event; the client calls single_mode/check_event(event_id, choice) to
resolve it, which applies the event's effect (stats/skill points/etc.) and
queues the NEXT event (events chain one at a time). Choice events also call
single_mode/get_choice_reward. Confirmed against the real captures (UmaDumpy
20260720_110112 = a full career to make-debut; Icarus 20260720_111233).

This module owns the event data + resolution. It starts with the career-start
intro chain (character intro -> Tazuna, +120 skill points) and the scenario
schedule scaffold; more events/effects get filled in from the captures over
time. Effects are chara_info deltas; the handlers (single_mode_team) apply them
and thread the pending-event queue through the career state.
"""

from __future__ import annotations

import copy
import random

from .. import region
# Aliased: this module already has its own conditions() helper.
from . import conditions as conditions_mod

STAT_KEYS = ("speed", "stamina", "power", "guts", "wiz")

# Where the chained event queue for a viewer lives (on career_state["data"]).
PENDING_EVENTS_KEY = "pending_event_ids"

# Fully-built event_entry dicts queued behind whatever's currently displaying
# this response (see single_mode_team._queue_turn_event / _drain_pending).
# Multiple things can legitimately want to fire the same turn -- a scenario
# cutscene AND a training failure, a duel invite AND a support-card
# coincidence, Rest's flavor event AND an outing story -- and the real game
# plays them one after another rather than dropping all but one.
EXTRA_EVENTS_KEY = "extra_turn_events"

# event_id -> chara_info effect deltas. Sourced from the real captures; expand
# incrementally. Scenario events use chara_id 0; character events are per-uma.
EVENT_EFFECTS: dict[int, dict] = {
    3000: {"skill_point": 120},   # character intro -- grants +120 SP
    # Trackblazer's own intro beat. Same +120 SP: the three real 20260905
    # single_mode_free captures all go 0 -> 120 skill_point across the 4000 ack.
    4000: {"skill_point": 120},
    # 1001 (Tazuna's Training Tips) is purely cosmetic, no effect
}

# Career-start intro: character intro cutscene (+120 SP) -> Tazuna's tips
# (cosmetic). After this the normal turn flow begins.
INTRO_CHAIN = [3000, 1001]

# ... but not in every scenario: Trackblazer opens on the trainee's
# "Self-Introduction" beat (4000) instead of "Introducing <trainee>!" (3000).
# A scenario overrides this whole chain via Scenario.intro_chain, which is
# where that one's evidence is written up (scenarios/trackblazer/__init__.py).

# URA scenario events (chara_id 0, same for every trainee) -> their story asset
# id. From the real capture (UmaDumpy 20260720_110112).
_SCENARIO_STORY = {
    1001: 400000400,   # Tazuna's Training Tips (cosmetic)
    1013: 400001401,   # scenario story (turn 2)
    1014: 400001402,   # Director Akikawa appears (turn 3) -- her unlock cutscene
    1015: 400001403,   # scenario story (turn 4, first)
    102005: 400001422,  # Happy Meek's unlock cutscene (turn 4, SECOND event)
    1016: 400001404,   # Reporter Otonashi's unlock ("A Quirky Correspondent?") --
                       # fires the turn after the debut race (capture: won turn
                       # 12, 1016 last in turn 13's chain, is_appear from 14)
    1002: 400000009,   # Director's Appraisal (bond 0-39)   +2 SP
    1003: 400000010,   # Director's Appraisal (bond 40-69)  +3 SP
    1004: 400000011,   # Director's Appraisal (bond 70-89)  +4 SP
    1005: 400000012,   # Director's Appraisal (bond 90+)    +5 SP
    1007: 400000031,   # Reporter's Appraisal (bond 0-39)   +2 trained stat
    1008: 400000032,   # Reporter's Appraisal (bond 40-69)  +3 trained stat
    1009: 400000033,   # Reporter's Appraisal (bond 70-89)  +4 trained stat
    1010: 400000034,   # Reporter's Appraisal (bond 90+)    +5 trained stat
    # UNITY CUP: "Kashimoto's Compliments", Riko's (106) appraisal tiers.
    201001: 400002100, 201002: 400002101, 201003: 400002102, 201004: 400002103,
    1026: 400000005,
    # GRAND LIVE's ids for the same three recurring families. Straight off
    # master.mdb single_mode_story_data, whose `id` IS the event id here:
    # 202056-202060 "Training Level Up" all carry story 400000005 (one id per
    # facility -- see GrandLive.facility_levelup_event), 202061-202064 are the
    # Director's Appraisal tiers on URA's own 400000009-012, and 202065-202068
    # are the Event Producer's Appraisal, this scenario's stand-in for the
    # Reporter's, on 400003100-103.
    202056: 400000005, 202057: 400000005, 202058: 400000005,
    202059: 400000005, 202060: 400000005,
    202061: 400000009, 202062: 400000010, 202063: 400000011, 202064: 400000012,
    202065: 400003100, 202066: 400003101, 202067: 400003102, 202068: 400003103,
    # TRACKBLAZER's ids for the same two families -- same master derivation.
    203019: 400000005, 203020: 400000005, 203021: 400000005,
    203022: 400000005, 203023: 400000005,
    203046: 400000009, 203047: 400000010, 203048: 400000011, 203049: 400000012,
    # RAMEN (JP scenario 14): the Director's Appraisal tiers. Unlisted, they
    # went out as a CHARACTER event (story 0, the trainee's chara_id) and the
    # client dropped to title (JP capture: 400000009-012, chara 0, timing 6).
    214044: 400000009, 214045: 400000010, 214046: 400000011, 214047: 400000012,
    # ONSEN (JP scenario 12): the same tiers under its own ids (617 careers).
    212012: 400000009, 212013: 400000010, 212014: 400000011, 212015: 400000012,
    # NPC appraisers without their link card (sweep 2026-10-11, master story
    # ids; 212063/064 and 214069/070 captured with these stories):
    # Onsen's Kiyoko (114) and Ramen's Tazuna (101).
    212063: 400012100, 212064: 400012101, 212065: 400012102, 212066: 400012103,
    214069: 400014104, 214070: 400014105, 214071: 400014106, 214072: 400014107,
    # BEYOND DREAMS (JP scenario 13): the Director's tiers, and the advisor's
    # (Casino as NPC 115, no-Casino decks) on the scenario's own stories.
    213819: 400000009, 213820: 400000010, 213821: 400000011, 213822: 400000012,
    213823: 400013100, 213824: 400013101, 213825: 400013102, 213826: 400013103,
    # DESIGN YOUR ISLAND (JP scenario 11): the Director's tiers, and NPC
    # Tucker's praise (113, decks without her card) on the scenario's stories.
    211062: 400000009, 211063: 400000010, 211064: 400000011, 211065: 400000012,
    211080: 400011100, 211081: 400011101, 211082: 400011102, 211083: 400011103,
    # RUN! MECHA UMAMUSUME (JP scenario 9): the Director's tiers (7 careers).
    209058: 400000009, 209059: 400000010, 209060: 400000011, 209061: 400000012,
    # GRAND MASTERS (scenario 5): the Director's tiers (62 of 62 real ones; they went out with story 0).
    205113: 400000009, 205114: 400000010, 205115: 400000011, 205116: 400000012,
    # FOOD FESTIVAL (JP scenario 8): the Director's tiers (captured 400000009).
    208039: 400000009, 208040: 400000010, 208041: 400000011, 208042: 400000012,
    # UAF: the Director's tiers on URA's stories; Ryoka's (111) on her own.
    207108: 400000009, 207109: 400000010, 207110: 400000011, 207111: 400000012,
    207100: 400007100, 207101: 400007101, 207102: 400007102,
}

# play_timing per event -- the client plays it in this context. 1 = start-of-turn
# intro; 6 = post-command cutscene. The unlock cutscenes (1014/1015/102005 and
# the recurring 1002/1026) are timing 6; using the wrong timing plays them in the
# wrong context and the NPC never visually unlocks. From the real capture.
_PLAY_TIMING = {
    1014: 6, 1015: 6, 102005: 6, 1016: 6,
    1002: 6, 1003: 6, 1004: 6, 1005: 6,
    1007: 6, 1008: 6, 1009: 6, 1010: 6,
    201001: 6, 201002: 6, 201003: 6, 201004: 6,
    1026: 6,
    # Grand Live's level-up / appraisal families -- same post-command context
    # as URA's, and what the beats that used to carry them already served.
    202056: 6, 202057: 6, 202058: 6, 202059: 6, 202060: 6,
    202061: 6, 202062: 6, 202063: 6, 202064: 6,
    202065: 6, 202066: 6, 202067: 6, 202068: 6,
    203019: 6, 203020: 6, 203021: 6, 203022: 6, 203023: 6,
    203046: 6, 203047: 6, 203048: 6, 203049: 6,
    214044: 6, 214045: 6, 214046: 6, 214047: 6,
    212012: 6, 212013: 6, 212014: 6, 212015: 6,
    212063: 6, 212064: 6, 212065: 6, 212066: 6,
    214069: 6, 214070: 6, 214071: 6, 214072: 6,
    213819: 6, 213820: 6, 213821: 6, 213822: 6,
    213823: 6, 213824: 6, 213825: 6, 213826: 6,
    211062: 6, 211063: 6, 211064: 6, 211065: 6,
    211080: 6, 211081: 6, 211082: 6, 211083: 6,
    209058: 6, 209059: 6, 209060: 6, 209061: 6,
    205113: 6, 205114: 6, 205115: 6, 205116: 6,
    208039: 6, 208040: 6, 208041: 6, 208042: 6,
    207108: 6, 207109: 6, 207110: 6, 207111: 6, 207100: 6, 207101: 6, 207102: 6,
}

# exec_command current_turn -> [scenario event_ids] fired that turn (chained in
# unchecked_event_array, each resolved via check_event, next queued). Matches the
# captured URA scenario progression. Turn 4 fires TWO events: the scenario story
# (1015) THEN Happy Meek's unlock cutscene (102005), which is what visually
# introduces her. Support-card / trainee-specific events are deck/uma dependent
# and intentionally NOT scheduled here.
SCENARIO_SCHEDULE: dict[int, list[int]] = {
    1: [1013],            # opens turn 2 (27 of 27 real careers)
    3: [1014],            # Director Akikawa unlock cutscene
    4: [1015, 102005],    # scenario story -> Happy Meek unlock cutscene
}


# character event_id -> story suffix (the last 3 digits of 50<chara><nnn>).
# Confirmed from captures; expand as needed. 3000 = the career intro cutscene.
# 3000 is keyed by its REFERENCE story (100), not its short id (400):
# _wire_story_id turns 50<chara>100 into the trainee's short id when it has
# one. Newer trainees have NO short id (JP master: 1073, 1079, 1110+ ... carry
# short_story_id 0) and the real JP server serves them 50<chara>100 -- a
# hardcoded 400 named a story that doesn't exist, and the client dropped to
# title the moment the intro played (JP ramen/start capture, chara 1131).
_CHARA_EVENT_STORY_SUFFIX = {3000: 100, 4000: 900}


def _story_id_for(event_id: int, chara_id: int) -> int:
    """The story asset id for an event. Scenario events (chara_id 0) use a fixed
    captured story id; character events (per-uma) use 50<chara><nnn>."""
    if event_id in _SCENARIO_STORY:
        return _SCENARIO_STORY[event_id]
    if event_id in _CHARA_EVENT_STORY_SUFFIX and chara_id:
        return int(f"50{chara_id}{_CHARA_EVENT_STORY_SUFFIX[event_id]:03d}")
    return 0


def _wire_story_id(story_id: int) -> int:
    """event_engine.wire_story_id, imported lazily -- that module imports this
    one, so a top-level import would be a cycle."""
    from .. import event_engine
    return event_engine.wire_story_id(story_id)


def is_scenario_event(event_id: int) -> bool:
    return event_id in _SCENARIO_STORY


def event_entry(event_id: int, chara_id: int) -> dict:
    """One unchecked_event_array entry for the client to play."""
    # Scenario events (in _SCENARIO_STORY) are chara_id 0 regardless of id -- e.g.
    # 102005 is >3000 but is a scenario cutscene, not a character event.
    is_scenario = event_id in _SCENARIO_STORY
    return {
        "event_id": event_id,
        "chara_id": 0 if is_scenario else chara_id,
        "story_id": _wire_story_id(_story_id_for(event_id, chara_id)),
        "play_timing": _PLAY_TIMING.get(event_id, 1),
        "event_contents_info": {
            "support_card_id": 0, "show_clear": 0, "show_clear_sort_id": 0,
            # Real Global: Tazuna's tips and 1013 have no choice (67 of 67).
            "choice_array": [] if event_id in (1001, 1013) and region.CURRENT_REGION.get() == "global" else [{
                "select_index": 1, "receive_item_id": 0, "target_race_id": 0,
                "gain_select_id_index": 1, "select_icon": 0,
            }],
            "tips_training_partner_id": None,
        },
        "succession_event_info": None,
        "minigame_result": None,
    }


# Stat -> not_up_parameter_info status code (SingleModeDefine.
# ParameterGainLimitType), the same 1-5 numbering the gain displays use.
_STAT_STATUS_TYPE = {"speed": 1, "stamina": 2, "power": 3, "guts": 4, "wiz": 5}


def apply_effect(chara_info: dict, event_id: int) -> list:
    """Apply an event's effect deltas to chara_info in place (stats clamped to
    their caps).

    Returns the not_up_parameter_info status codes for the gains that landed on
    something ALREADY at its ceiling, which is what makes the client print
    "<stat> is in superb form" / "Energy is full." on the outcome instead of
    nothing at all (see single_mode_team._note_not_up)."""
    # Unmapped legacy story events still reach this path. In the Global careers
    # they pay nothing (1001, 1013, 1014, 1015, 102005: 0 of 84 real ones); the
    # Japan-only careers keep the unified event engine's empty-choice reward.
    eff = EVENT_EFFECTS.get(event_id, {"skill_point": 5} if int(chara_info.get("scenario_id") or 0) > 5 else {})
    not_up = []
    for key, val in eff.items():
        if key == "skill_point":
            chara_info["skill_point"] = chara_info.get("skill_point", 0) + val
        elif key in STAT_KEYS:
            cap = chara_info.get("max_wiz" if key == "wiz" else f"max_{key}", 9999)
            if val > 0 and chara_info.get(key, 0) >= cap:
                not_up.append(_STAT_STATUS_TYPE[key])
            chara_info[key] = min(chara_info.get(key, 0) + val, cap)
        elif key == "vital":
            max_vital = chara_info.get("max_vital", 100)
            if val > 0 and chara_info.get("vital", 100) >= max_vital:
                not_up.append(6)          # energy already full ("Energy is full.")
            chara_info["vital"] = max(0, min(max_vital,
                                             chara_info.get("vital", 100) + val))
    return sorted(not_up)


# Scenario NPCs that become VERSUS TRAINING PARTNERS when an event unlocks them:
# they get added to ura_data_set.evaluation_info_array (member_state 1) and are
# placed in a random facility each turn (versus_event_partner_id). Confirmed
# from the capture: Happy Meek appears from ~turn 5 after her turn-4 event.
# Director Akikawa (event 1014) is a background scenario NPC -- she never appears
# as a versus partner (member_state stays 0), so her event is cutscene-only.
# event_id -> [(target_id, chara_id)].
NPC_UNLOCKS: dict[int, list[tuple[int, int]]] = {
    1014: [(102, 9002)],      # Director Akikawa unlock cutscene (turn 3)
    102005: [(2001, 2001)],   # Happy Meek unlock cutscene (turn 4, 2nd event)
    1016: [(103, 9003)],      # Reporter Otonashi -- last in turn 13's chain
    # ...and her Unity Cup / Grand Live id. Those scenarios disable the fixed
    # schedule 1016 rides on and run their own turn-13 beat instead (event
    # 101007, story 400000100 -- the SAME story title, "A Quirky
    # Correspondent?"), so without this entry the reporter never appeared in
    # either scenario. Keyed by event_id, so URA is untouched.
    101007: [(103, 9003)],
    # UNITY CUP: Riko Kashimoto with "The Acting Director" (turn 4).
    201026: [(106, 9006)],
    # Light Hello (9008) -- GRAND LIVE's own turn-4 unlock beat, "Bring Back
    # the Grand Concert!" (scenarios.grand_live.producers.GL_UNLOCK_EVENT). Same mechanism
    # as Director/Reporter above: this event resolving is what flips her
    # evaluation row's is_appear 0->1 and fires "Light Hello can now appear in
    # training", not "joined your cause" (that message is a different flag on
    # a different array -- see grand_live's _live_members, user-corrected
    # 2026-08-20 after an earlier pass wired her through that one instead).
    # Target_id 108 is her slot in the NPC band (the one real career without
    # her card, every reply; 105 is never used).
    #
    # AND THE DIRECTOR UNLOCKS WITH HER, in this same event. Grand Live
    # disables the fixed 1013/1014/1015 schedule that introduces Akikawa in
    # URA, so 1014 never fires here and target 102 was left at is_appear 0 for
    # the WHOLE career -- while APPRAISAL_EVENTS happily kept paying her
    # 202061-202064 appraisals for a partner the training screen never showed.
    # User-reported, and the corpus is unanimous: in all three real Grand Live
    # sessions the `check_event(event_id=202002)` response flips exactly two
    # rows at once, Light Hello's own (her deck position when she is a card,
    # which she is in every capture -- support card 30052) and **102**:
    #     20260828_084012/0055  turn 4  flipped [3, 102]
    #     20260904_232507/0084  turn 4  flipped [2, 102]
    #     20260907_204921/0046  turn 4  flipped [2, 102]
    # (The reporter is separate and already right: 101007 on turn 13 flips 103
    # on turn 14, 3/3.)
    202002: [(108, 9008), (102, 9002)],
    # RAMEN (scenario 14, JP). Read off 62 real careers: resolving 214001 (turn
    # 1, the opening story) flips the Director's 102; resolving 214002 (turn 3,
    # "恩返し、始めよう！") flips Tazuna -- her deck position when her link card
    # is equipped, else her own 101 row; resolving 214048 (turn 13, the
    # Reporter's introduction) flips 103, and she is placed from turn 14.
    214001: [(102, 9002)],
    214002: [(101, 9001)],
    214048: [(103, 9003)],
    # ONSEN (scenario 12, JP): the Director trains from turn 1 (212002, the
    # opening story, resolves on turn 1) and the Reporter from turn 14
    # (212016 on turn 13) -- 617 real careers.
    212002: [(102, 9002)],
    # NPC Kiyoko (114) with 212003 (turn 3, the first spring pick): the real
    # no-Kiyoko career flips her 114 row there and places her from turn 3
    # (48 of 76 turns). With her card equipped the card row flips instead.
    212003: [(114, 9050)],
    212016: [(103, 9003)],
    # BEYOND DREAMS (scenario 13, JP): the Director with the team's forming
    # (213001, turn 1) and the Reporter on 213816 (turn 13) -- 7 real careers.
    213001: [(102, 9002)],
    213816: [(103, 9003)],
    # DESIGN YOUR ISLAND (scenario 11, JP): the Director from the opening story
    # (211006, turn 1), NPC Tucker with the island team (211079, turn 3; her
    # card's own row instead when she is in the deck) and the Reporter on
    # 211022 (closes turn 13) -- the umacap careers and 28 headless ones.
    211006: [(102, 9002)],
    211079: [(113, 9049)],
    211022: [(103, 9003)],
    # GRAND MASTERS (scenario 5, JP): the Director with 205001 (closes turn 1)
    # and the Reporter with 205034 (turn 13's 変人記者、登場！？), 7/7 careers.
    # The goddesses' card is revealed by 205002 in the scenario itself.
    205001: [(102, 9002)],
    205034: [(103, 9003)],
    # RUN! MECHA UMAMUSUME (scenario 9, JP): the Director with 209026 (1.2, the
    # research roster, turn 1) and the Reporter with 209035 (turn 13's
    # 変人記者、登場！？) -- 7/7 careers.
    209026: [(102, 9002)],
    209035: [(103, 9003)],
    # 大豊食祭 (scenario 8, JP): the Director with 208043 (turn 1, ahead of the
    # cooking friends' 208006) and the Reporter with 208053 (turn 13's close).
    208043: [(102, 9002)],
    208053: [(103, 9003)],
    # UAF READY GO! (scenario 7, JP): the Director and Ryoka (111) with 207019
    # (turn 1, 52/52 headless careers); the Reporter with the shared 101007.
    207019: [(102, 9002), (111, 9044)],
    # TRACKBLAZER (scenario 4): BOTH NPCs at once, on the opening "The Climax
    # Begins!" (203026, turn 1). captures/bot/*_icarus: the check_event that
    # resolves 203026 flips 102 and 103 to is_appear 1 together, and the
    # Reporter's 1007 appraisal fires on turn 2. The corpus agrees: 203046 and
    # 1007 both fire from turn 2 (4260 / 4117 acks over 1741 careers). There is
    # no turn-13 reporter beat in this scenario -- 1016 is never served -- so
    # without this neither NPC ever trained and neither appraisal ever fired.
    203026: [(102, 9002), (103, 9003)],
    # PROJECT L'ARC (scenario 6, JP): the Director and Satake Mei (110) with
    # 206002 (closes turn 2; Mei's row only without her card in the deck), the
    # Reporter with 206100 (closes turn 10) -- 23/23 careers.
    206002: [(102, 9002), (110, 9043)],
    206100: [(103, 9003)],
}

# The Director (102) and the Reporter (103) periodically fire an "Appraisal"
# event after you train the facility they're standing in: the Director pays
# skill points, the Reporter pays the just-trained facility's own stat. The
# reward tier follows the bond gauge via master's single_mode_evaluation
# thresholds (rows for chara 9002/9003: 0 / 40 / 70 / 90). Amounts observed
# live: tier1 +2, tier2 +3 (Director tier3 +4 observed; the +1-per-tier
# pattern extends both series to +5 at 90+).
# target_id -> [(min_bond, event_id, amount)] descending.
APPRAISAL_EVENTS: dict[int, list[tuple[int, int, int]]] = {
    102: [(90, 1005, 5), (70, 1004, 4), (40, 1003, 3), (0, 1002, 2)],
    103: [(90, 1010, 5), (70, 1009, 4), (40, 1008, 3), (0, 1007, 2)],
}
APPRAISAL_BOND_GAIN = 7   # resolving an Appraisal also deepens the bond
# ...by a different amount per NPC. Every real appraisal in the full-body
# captures (URA, Unity Cup, Grand Live, Trackblazer) moves the Director's bond
# by exactly +5 (1002, 202061-063, 203046/047: 44 of 44) and the Reporter's by
# exactly +7 (1007-1009: 55 of 55). Anyone else keeps the default.
# UAF's Ryoka (111): +5 on every one of her appraisals (headless captures).
# Ramen's Tazuna (101) and Onsen's Kiyoko (114): +5 on all 19 real ones.
# Unity Cup's Riko (106): +5 on 29 of 29 real ones.
# Grand Live's NPC Light Hello (108): +5, 5 of 5.
APPRAISAL_BOND_GAIN_BY_NPC = {102: 5, 103: 7, 111: 5, 101: 5, 114: 5, 106: 5, 108: 5}


def appraisal_bond_gain(target_id) -> int:
    return APPRAISAL_BOND_GAIN_BY_NPC.get(int(target_id or 0), APPRAISAL_BOND_GAIN)


def appraisal_for(target_id: int, bond: int, table: dict | None = None):
    """(event_id, amount) of the Appraisal this NPC fires at this bond level,
    or None if the target has no appraisal series.

    `table` is the scenario's own series (Scenario.appraisal_events); None
    means URA's, which is what every caller passed before scenarios had ids of
    their own here."""
    for min_bond, event_id, amount in (table or APPRAISAL_EVENTS).get(target_id, ()):
        if bond >= min_bond:
            return event_id, amount
    return None
# Of the unlocked NPCs, only these are VERSUS/duel partners (get the duel icon,
# ura_data_set.versus_event_partner_id). Director is a normal training partner
# (no duel), so she must NOT get it -- otherwise the duel icon lands on her /
# on whatever support card shares her facility.
VERSUS_NPCS = {2001}   # Happy Meek
# on full_state: list of [target_id, chara_id] currently appearing as partners.
UNLOCKED_NPCS_KEY = "unlocked_versus_npcs"

_URA_FACILITY_COMMANDS = [101, 105, 102, 103, 106]
# The only target_ids that may ever hold NPC evaluation rows (wire-verified).
_REAL_NPC_TARGETS = {102, 103, 2001}


def npcs_unlocked_by(event_id: int) -> list:
    return NPC_UNLOCKS.get(event_id, [])


def npc_placements(turn: int, target_ids, seed: int = 0) -> dict:
    """{facility command_id: NPC target_id} for this turn. Each NPC is away
    1 turn in 5 (real Global: 1,308 of 6,351; Japan's careers keep 1 in 6);
    at most ONE NPC per facility (0 pairs in 85,000 real facilities), so the
    later one picks among those left. Deterministic by career and turn so the
    home_info training_partner_array and ura_data_set versus_event_partner_id
    agree (a mismatch NullRefs the training cutscene)."""
    placement, away = {}, 1 / 5 if region.CURRENT_REGION.get() == "global" else 1 / 6
    for tid in target_ids or ():
        rng = random.Random((int(seed) << 24) ^ (int(turn) << 12) ^ int(tid))
        if rng.random() < away:
            continue
        placement[rng.choice([f for f in _URA_FACILITY_COMMANDS if f not in placement])] = tid
    return placement


MAX_DUELS = 5                          # up to 5 duels per career (versus_level cap)
DUEL_LAST_TURN_KEY = "duel_last_turn"  # on full_state: the turn a duel last resolved


def _has_meek(unlocked) -> bool:
    return any((n[0] if isinstance(n, (list, tuple)) else n) == 2001 for n in (unlocked or ()))


def meek_facility(turn, seed: int = 0):
    """The facility Happy Meek stands in this turn, or None: away 1 turn in 11,
    and never there at summer camp or from turn 73 (real URA, 3,963 turns)."""
    t = int(turn)
    if 37 <= t <= 40 or 61 <= t <= 64 or t >= 73:
        return None
    rng = random.Random("meek:%s:%s" % (seed, t))
    return None if rng.random() < 1 / 11 else rng.choice(_URA_FACILITY_COMMANDS)


def meek_duel_offered(turn, unlocked, versus_level: int = 1, last_duel_turn=None,
                      seed: int = 0) -> bool:
    """Whether Happy Meek CHALLENGES you to a duel this turn. She's around most
    turns, but only sometimes offers a duel (per the real game) -- and only while
    duels remain and she hasn't already dueled this turn. Deterministic by career and turn
    so the marker the player sees matches the trigger when they train it."""
    if turn is None or not _has_meek(unlocked):
        return False
    if versus_level > MAX_DUELS:
        return False
    if last_duel_turn is not None and int(turn) <= int(last_duel_turn):
        return False
    return (meek_facility(turn, seed) is not None
            and random.Random("duel:%s:%s" % (seed, int(turn))).random() < 0.417)   # 1,231 of 2,951 real ones


# Backwards-compatible name used by the check_event duel trigger: the facility to
# fire a duel in this turn, or None if no duel is offered.
def happy_meek_facility(turn, unlocked, versus_level: int = 1, last_duel_turn=None, seed: int = 0):
    if meek_duel_offered(turn, unlocked, versus_level, last_duel_turn, seed):
        return meek_facility(turn, seed)
    return None


def _reconcile_npc_appearance(data: dict, unlocked=()) -> None:
    """is_appear is STICKY: 1 from the NPC's unlock onward, 0 before -- NEVER
    placement-based. Capture-proven (20260726_174114, every response): 102
    flips to 1 at her unlock resolution and stays 1 on EVERY later turn,
    placed or not; 103 stays 0 until her own unlock. The old model reset it
    to facility placement each serve, so every re-placement re-flipped 0->1
    and the client re-announced 'X will now appear in training' at whatever
    event was on screen (debut race, claw game, ... -- the whole ghost-unlock
    saga's last head). Rows for placed-but-missing NPCs are still created."""
    ci = data.get("chara_info")
    hi = data.get("home_info")
    if not (isinstance(ci, dict) and isinstance(hi, dict)):
        return
    unlocked_ids = {(n[0] if isinstance(n, (list, tuple)) else n) for n in unlocked or ()}
    # The shared targets, plus any this scenario declares (Beyond Dreams'
    # advisor, 115) -- empty for every other scenario.
    from .. import scenarios
    real = _REAL_NPC_TARGETS | set(scenarios.for_chara(ci).npc_targets)
    # ONLY real NPC targets may have evaluation rows: the wire has exactly
    # 102 / 103 / 2001 (real capture, every response). The old 'any partner id
    # >= 100' rule minted junk rows for facility-marker ids (101/104/106
    # observed live) -- nameless to the client, which announced them as
    # ' will now appear in training.' (the blank line on Meek's cutscene).
    ev = [e for e in ci.get("evaluation_info_array") or []
          if not (isinstance(e, dict) and isinstance(e.get("target_id"), int)
                  and e["target_id"] >= 100 and e["target_id"] not in real)]
    ci["evaluation_info_array"] = ev
    seen = set()
    for e in ev:
        if isinstance(e, dict) and e.get("target_id") in real:
            e["is_appear"] = 1 if e["target_id"] in unlocked_ids else 0
            seen.add(e["target_id"])
    for pid in (unlocked_ids & real) - seen:
        ev.append({"target_id": pid, "training_partner_id": pid, "evaluation": 0,
                   "is_outing": 0, "story_step": 0, "is_appear": 1,
                   "group_outing_info_array": []})


def apply_versus_state(data: dict, turn, unlocked, versus_level: int = 1, last_duel_turn=None,
                       seed: int = 0):
    """Place Happy Meek onto a served training screen. Verified against the real
    full-career capture (UmaDumpy 110112), there are THREE separate layers:

    1. MEMBERSHIP (always, once unlocked): she must be in ura_data_set
       .evaluation_info_array at member_state 1 on EVERY turn -- even turns she's
       away or has no duel. Missing this desyncs her from chara_info.evaluation
       and the training INIT NullRefs -> the client freezes on ANY facility.
    2. APPEARANCE (her portrait, most turns): her id in home_info[fac]
       .training_partner_array + is_appear=1 in chara_info.evaluation (set by the
       reconcile below).
    3. DUEL (some turns): the ura_data_set versus_event_partner_id marker. Seeing
       her does NOT always mean a duel.

    Returns the duel facility this turn (or None)."""
    # EVERY unlocked NPC keeps a ura_data_set mapping row {target, chara,
    # member_state 0} on EVERY response -- the client resolves announcement
    # NAMES through this mapping, and a flip arriving without it rendered a
    # nameless ' will now appear in training.' line (live-reported on Meek's
    # cutscene: the Director's row re-flipped there with no mapping present).
    uds0 = data.get("ura_data_set")
    if isinstance(uds0, dict):
        # REBUILD the roster from the LIVE deck + unlocked NPCs -- never trust
        # whatever rows rode in. The persisted career and the response seeds
        # each carry rows frozen from DIFFERENT captured decks (live-hit: the
        # capture deck's Tazuna/Kiryuin/Riko charas kept flickering in and out
        # between response kinds, so the client announced 'X will now appear
        # in training' on every single event).
        ci0 = data.get("chara_info") or {}
        rows = []
        from .. import master_data as _md
        for c in ci0.get("support_card_array") or []:
            pos, sid = c.get("position"), c.get("support_card_id")
            if not pos:
                continue
            row = _md.query_one(
                "SELECT chara_id FROM support_card_data WHERE id=?", (sid,))
            rows.append({"target_id": pos,
                         "chara_id": row["chara_id"] if row else 0,
                         "member_state": 0})
        for n in unlocked or ():
            tid, cid = (n[0], n[1]) if isinstance(n, (list, tuple)) else (n, n)
            rows.append({"target_id": tid, "chara_id": cid,
                         "member_state": 1 if tid == 2001 else 0})
        uds0["evaluation_info_array"] = rows
        uds0["versus_level"] = versus_level      # the race seeds froze another run's 4
    if not _has_meek(unlocked):
        _reconcile_npc_appearance(data, unlocked)
        return None

    # (1) MEMBERSHIP -- always register her, every turn, or training NullRefs.
    uds = data.get("ura_data_set")
    if isinstance(uds, dict):
        uev = uds.setdefault("evaluation_info_array", [])
        if not any(isinstance(e, dict) and e.get("target_id") == 2001 for e in uev):
            uev.append({"target_id": 2001, "chara_id": 2001, "member_state": 1})
    ci = data.get("chara_info")
    if isinstance(ci, dict):
        cev = ci.setdefault("evaluation_info_array", [])
        if not any(isinstance(e, dict) and e.get("target_id") == 2001 for e in cev):
            cev.append({"target_id": 2001, "training_partner_id": 2001, "evaluation": 0,
                        "is_outing": 0, "story_step": 0, "is_appear": 0,
                        "group_outing_info_array": []})

    duel_fac = None
    if turn is not None:
        fac = meek_facility(turn, seed)
        # Nobody stands on a race day's locked screen (0 of 1,971 real ones).
        if any(c.get("command_id") == fac and not c.get("is_enable", 1)
               for c in (data.get("home_info") or {}).get("command_info_array") or []):
            fac = None
        # (2) APPEARANCE -- add her to her facility's partner list. (Two NPCs CAN
        # share a facility -- real capture facility 102 = [4, 102, 2001].)
        hi = data.get("home_info")
        if isinstance(hi, dict):
            for c in hi.get("command_info_array") or []:
                if isinstance(c, dict) and c.get("command_id") == fac:
                    tp = c.setdefault("training_partner_array", [])
                    if 2001 not in tp:
                        tp.append(2001)
        # (3) DUEL marker -- only some turns.
        if fac and isinstance(uds, dict) and meek_duel_offered(turn, unlocked, versus_level, last_duel_turn, seed):
            for c in uds.get("command_info_array") or []:
                if isinstance(c, dict) and c.get("command_id") == fac:
                    c["versus_event_partner_id"] = 2001
            duel_fac = fac

    # is_appear reconcile (Happy Meek just placed + Director from the build path).
    _reconcile_npc_appearance(data, unlocked)
    return duel_fac


def choice_reward(event_id: int, choice_number: int, chara_info: dict | None = None) -> dict:
    """Preview for an unmapped legacy story event.

    Keep this aligned with ``apply_effect`` so the visible reward and the
    committed Career state agree instead of showing the client ``None``.
    """
    from .. import event_engine
    eff = EVENT_EFFECTS.get(event_id, {"skill_point": 5} if int((chara_info or {}).get("scenario_id") or 0) > 5 else {})
    effects = [{"type": key, "value": f"+{value}"} for key, value in eff.items()]
    return {"choice_reward_array": event_engine.choice_reward_array(
        {"choices": [{"effects": effects}]})}


# ============ Training failure (infirmary) events ============
# On a failed training the client fires a chara-specific 2-choice event: the
# NORMAL "Get Well Soon!" (7043 / 7014, story 50<chara>713) or the WORST "Don't
# Overdo It!" (7015, story 50<chara>714); at summer camp the shared stories
# 400000043 (7048 / 7049) and 400000044 (7050) instead. Choice 1 = Top, choice
# 2 = Bottom (choice_number == the chosen gain_select_id_index). Committed via
# get_choice_reward. Verified against capture 20260721_132421.
# (Wit training never fires this -- it just fails with +5 energy, no penalty.)
NORMAL_FAIL_EVENT = 7014
WORST_FAIL_EVENT = 7015
WORST_FAIL_EVENTS = (WORST_FAIL_EVENT, 7050)
_FAIL_STORY_SUFFIX = {7043: 713, 7014: 713, 7015: 714,
                      7048: 400000043, 7049: 400000043, 7050: 400000044}
FAIL_CTX_KEY = "active_failure"   # on full_state: {event_id, worst, stat}


def roll_fail_event(rate: float, camp: bool, scenario_id: int) -> int:
    """Which failure event a training that failed at `rate` % plays. Real, 189
    failures: under 20% always the mild one (90 of 90); from 20% the worst one
    with the failure rate itself as its chance (20 of 80 at 20-79%, where the
    rates sum to 23; 19 of 19 at 99-100%)."""
    if scenario_id > 5:     # Japan-only careers: no recording, old threshold kept
        return WORST_FAIL_EVENT if rate >= 80 else NORMAL_FAIL_EVENT
    if rate < 20:
        return 7048 if camp else 7043
    if random.random() * 100 < rate:
        return 7050 if camp else WORST_FAIL_EVENT
    return 7049 if camp else NORMAL_FAIL_EVENT


def failure_event_entry(event_id: int, chara_id: int, worst: bool) -> dict:
    """The unchecked_event_array entry for a training-failure event (Top/Bottom)."""
    suffix = _FAIL_STORY_SUFFIX[event_id]
    camp = suffix > 999
    return {
        "event_id": event_id,
        "chara_id": 0 if camp else chara_id,
        "story_id": suffix if camp else int(f"50{chara_id}{suffix:03d}"),
        "play_timing": 6,
        "event_contents_info": {
            "support_card_id": 0, "show_clear": 0, "show_clear_sort_id": 0,
            "choice_array": [
                {"select_index": 2 if worst else 1, "receive_item_id": 0,
                 "target_race_id": 0, "gain_select_id_index": 1, "select_icon": 0},
                {"select_index": 1, "receive_item_id": 0,
                 "target_race_id": 0, "gain_select_id_index": 2, "select_icon": 0},
            ],
            "tips_training_partner_id": None,
        },
        "succession_event_info": None, "minigame_result": None,
    }


def resolve_failure(chara_info: dict, worst: bool, choice_number: int, trained_stat: str) -> dict:
    """Apply a failure-event choice IN PLACE. Top = choice 1, Bottom = choice 2.
    Outcomes per the guide (umareference / user):
      Normal Top: -1 mood, -5 trained. Bottom: -1 mood, -10 trained; ~15% instead
        gets 'Practice Perfect' (no loss).
      Worst Top: -3 mood, +10 energy, -10 trained, -10 to two other random stats.
        Bottom: -3 mood, -10 trained, -10 to two random; ~3% instead +10 energy +
        'Practice Perfect' (no loss).
    (Poor Practice / Practice Perfect skills themselves are a follow-up.)"""
    import random
    is_bottom = (choice_number == 2)
    others = [s for s in STAT_KEYS if s != trained_stat]
    mv = chara_info.get("max_vital", 100)

    def dock(stat, amt):
        chara_info[stat] = max(0, chara_info.get(stat, 0) - amt)

    def drop_mood(n):
        # Floor is 1, not 0. Mood is a 1-5 enum on the wire -- real
        # chara_info.motivation is 1..5 across 1,887 captured responses and is
        # never 0 -- and every other site that moves it clamps to 1..5
        # (conditions.apply_mood, event_engine, trackblazer/shop). This one
        # did not, so a mood dock at Awful put 0 on the wire, including into
        # a race entry's motivation field.
        # Through conditions.drop_mood so a JP mood guard (ポジティブ思考)
        # can take the hit.
        conditions_mod.drop_mood(chara_info, n)

    # PRACTICE PERFECT is a pure win -- it gives ONLY the condition (worst also
    # keeps its +10 energy) and NO mood/stat loss. So it must be decided BEFORE any
    # penalty is applied (previously the mood dock happened first, so Perfect still
    # cost a mood level -- the "still gives a move down" bug).
    if worst:
        if is_bottom and random.random() < 0.03:          # Bottom rare: Practice Perfect
            chara_info["vital"] = min(mv, chara_info.get("vital", 0) + 10)
            add_condition(chara_info, COND_PRACTICE_PERFECT)
            return {"outcome": "worst_bottom_perfect"}
        # -3 mood on BOTH options. A real worst failure (JP headless
        # 2026-09-30, event 211086, choice 1 = Top: +10 energy, -10 trained,
        # -10 x2) went mood 5 -> 2, and both options' previews say -3. This
        # overrides the -2 for Top from 2026-07-27; the real server wins.
        drop_mood(3)
        if not is_bottom:                                 # Top only: +10 energy
            chara_info["vital"] = min(mv, chara_info.get("vital", 0) + 10)
        dock(trained_stat, 10)
        for s in random.sample(others, 2):
            dock(s, 10)
        # Top 40%: MEASURED, not exact (user-approved 2026-10-11) -- real JP
        # 67/172 fresh worst-failure Tops gained Practice Poor (39%, 95% 32-46);
        # the old 50% was unmeasured. Bottom always (unmeasured).
        if is_bottom or random.random() < 0.40:
            add_condition(chara_info, COND_PRACTICE_POOR)
        return {"outcome": "worst_bottom" if is_bottom else "worst_top"}

    if is_bottom and random.random() < 0.20:              # Bottom: Practice Perfect (user: 20%)
        add_condition(chara_info, COND_PRACTICE_PERFECT)
        return {"outcome": "normal_bottom_perfect"}
    drop_mood(1)
    if not is_bottom:                                     # Normal Top: -5 trained; 8% Poor
        dock(trained_stat, 5)
        if random.random() < 0.08:
            add_condition(chara_info, COND_PRACTICE_POOR)
        return {"outcome": "normal_top"}
    dock(trained_stat, 10)                                # Normal Bottom: -10 trained; ~65% Poor
    if random.random() < 0.65:
        add_condition(chara_info, COND_PRACTICE_POOR)
    return {"outcome": "normal_bottom"}


# The EXACT official choice_reward_array previews for the failure events, copied
# from the real captures (7014: UmaDumpy 20260721_132421/0026; 7015: 145320/0038).
# They list EVERY possible outcome per option (select_index 1 = Top, 2 = Bottom).
# Display ids: 1 = param up (ev0 target, ev1 amount), 2 = param down (ev0 20=mood),
# 20 = the TRAINED stat down by ev0, 34 = down ev1 to ev0 random stats,
# 37 = Poor Practice status, 9 = Practice Perfect. Stat-independent (display_id 20
# means "whatever you trained"), so the same array works for any facility.
_G = lambda did, e0, e1: {"display_id": did, "effect_value_0": e0, "effect_value_1": e1, "effect_value_2": 0}
_NORMAL_FAIL_PREVIEW = [
    {"select_index": 1, "gain_param_array": [_G(2, 20, 1), _G(20, 5, 0)]},                       # Top: -1 mood, -5 trained
    {"select_index": 1, "gain_param_array": [_G(2, 20, 1), _G(37, 6, 0), _G(20, 5, 0)]},         # Top: + Poor Practice
    {"select_index": 2, "gain_param_array": [_G(2, 20, 1), _G(20, 10, 0)]},                      # Bottom: -1 mood, -10 trained
    {"select_index": 2, "gain_param_array": [_G(20, 10, 0), _G(37, 6, 0), _G(2, 20, 1)]},        # Bottom: + Poor Practice
    {"select_index": 2, "gain_param_array": [_G(9, 10, 0)]},                                     # Bottom: Practice Perfect
]
_WORST_FAIL_PREVIEW = [
    {"select_index": 1, "gain_param_array": [_G(1, 10, 10), _G(20, 10, 0), _G(34, 2, 10), _G(2, 20, 3)]},               # Top: +10 en, -10 trained, -10x2, -3 mood
    {"select_index": 1, "gain_param_array": [_G(1, 10, 10), _G(2, 20, 3), _G(20, 10, 0), _G(34, 2, 10), _G(37, 6, 0)]}, # Top: + Poor Practice
    {"select_index": 2, "gain_param_array": [_G(2, 20, 3), _G(20, 10, 0), _G(34, 2, 10), _G(37, 6, 0)]},                # Bottom: -3 mood, -10 trained, -10x2, Poor Practice
    {"select_index": 2, "gain_param_array": [_G(9, 10, 0), _G(1, 10, 10)]},                                             # Bottom: Practice Perfect, +10 en
]


def failure_preview(worst: bool, trained_stat: str = "speed",
                    chara_info: dict | None = None) -> list:
    """The Top/Bottom outcome preview (all possibilities per option), exactly as
    the official server sends it.

    With a JP guard up, the lines it would absorb are swapped for the guarded
    ones -- the real 7015 preview (headless 2026-09-30, holding 26) is this
    same array with every Poor Practice 37 (6) turned into 40 (6, 26). See
    conditions.mood_guard_preview / bad_guard_preview."""
    preview = copy.deepcopy(_WORST_FAIL_PREVIEW if worst else _NORMAL_FAIL_PREVIEW)
    poor_guard = conditions_mod.bad_guard_preview(chara_info, COND_PRACTICE_POOR)
    mood_guard = conditions_mod.mood_guard_preview(chara_info)
    for choice in preview:
        for g in choice["gain_param_array"]:
            if poor_guard and g["display_id"] == 37 and g["effect_value_0"] == COND_PRACTICE_POOR:
                g.update(display_id=40, effect_value_1=poor_guard)
            elif mood_guard and g["display_id"] == 2 and g["effect_value_0"] == 20:
                g.update(display_id=38, effect_value_2=mood_guard)
    return preview


# ============ Conditions (状態) ============
# Active conditions live in chara_info.chara_effect_id_array (a plain list of ids).
# ids/names are text_data category 142; effect_type in single_mode_chara_effect is
# 1 = good, 2 = bad. Conditions in the same exclusivity group replace each other
# (the 'practice' group: Practice Poor 6 / Practice Perfect 10/11).
CONDITION_NAMES = {
    1: "Night Owl", 2: "Slacker", 3: "Skin Outbreak", 4: "Slow Metabolism",
    5: "Migraine", 6: "Practice Poor", 7: "Fast Learner", 8: "Charming",
    9: "Hot Topic", 10: "Practice Perfect", 11: "Practice Perfect (◎)",
    12: "Under the Weather", 13: "Shining Brightly", 19: "Not Ready",
    20: "Legs of Glass", 21: "Ominous Portent",
}
COND_PRACTICE_POOR = 6
COND_PRACTICE_PERFECT = 10
# Mutually-exclusive groups (single_mode_chara_effect.effect_group_id): adding
# one member removes the others. Group 6 = Practice Poor/Perfect/Perfect ◎;
# group 7 = 切れ者 (Fast Learner) / 勉強家 (JP trainer skill 8's lesser twin).
_COND_EXCLUSIVE_GROUP = {6: "practice", 10: "practice", 11: "practice",
                         7: "learner", 40: "learner"}


def conditions(chara_info: dict) -> list:
    return chara_info.setdefault("chara_effect_id_array", [])


def has_condition(chara_info: dict, cond_id: int) -> bool:
    return cond_id in (chara_info.get("chara_effect_id_array") or [])


def add_condition(chara_info: dict, cond_id: int) -> None:
    """Add a condition to chara_effect_id_array, replacing any exclusive-group
    peer (e.g. Practice Perfect overwrites Practice Poor)."""
    arr = conditions(chara_info)
    # A JP bad-condition guard (幸運体質) stops it before it lands -- and
    # before it can evict an exclusive peer (Practice Poor over Perfect).
    if cond_id not in arr and conditions_mod.blocks_bad_condition(chara_info, cond_id):
        return
    grp = _COND_EXCLUSIVE_GROUP.get(cond_id)
    if grp:
        arr[:] = [c for c in arr if _COND_EXCLUSIVE_GROUP.get(c) != grp]
    if cond_id not in arr:
        arr.append(cond_id)


def remove_condition(chara_info: dict, cond_id: int) -> None:
    arr = chara_info.get("chara_effect_id_array")
    if arr and cond_id in arr:
        arr.remove(cond_id)


# ============ Happy Meek versus duel ============
# Training in Happy Meek's versus facility fires this 3-choice event. Every rule
# below is from 155 recorded offers, 367 recorded reward previews and 34
# recorded results of the real Global server.
DUEL_EVENT_ID = 102001
_DUEL_STORY_ID = 400001418
DUEL_CTX_KEY = "active_duel"          # on full_state: {versus_level, options: [[choice, icon], ...]}
VERSUS_LEVEL_KEY = "versus_level"     # on full_state

_STAT_IDX_TO_KEY = {1: "speed", 2: "stamina", 3: "power", 4: "guts", 5: "wiz"}
_DUEL_ENERGY = 6   # the choice contested on energy; 1-5 are the stats
_RACING_SPIRIT = {1: 210091, 2: 210101, 3: 210111, 4: 210121, 5: 210131, 6: 210141}

# choice_array[].select_icon, best first: 1 double circle (certain: its preview
# has no lose side, 58 of 58), 2 circle, 3 triangle, 4 cross. It depends only on
# the trainee's own value and the versus level: icon 1 from the first number up,
# 2 from the second, 3 from the third. Not one of 436 stat choices disagrees.
# Bounds nobody has seen yet: level 3's 600 (over 556), level 4's 800 (over 540)
# and 300 (256-361), and all of level 5.
_DUEL_ICON_FLOORS = {1: (300, 200, 100), 2: (500, 200, 100), 3: (600, 400, 200),
                     4: (800, 400, 300), 5: (1000, 600, 400)}
# Energy choice: 63 and up is icon 3 (6 of 6), 55 and down icon 4 (23 of 23).
_DUEL_ENERGY_FLOORS = (100, 80, 60)
# Wins per icon, recordings and 180 bot careers: 120 of 200 on 2, 73 of 192 on 3,
# 5 of 13 on 4 (too few, kept below 3).
_DUEL_WIN_ODDS = {1: 1.0, 2: 0.60, 3: 0.38, 4: 0.30}
# Stat paid per versus level (3 to 5 from 34 duels of the same bot careers); a win also pays +4 to the stat's cap (max energy
# for the energy choice), 30 SP and a Racing Spirit hint, a loss 15 SP.
_DUEL_WIN_STAT = {1: 10, 2: 12, 3: 15, 4: 18, 5: 20}
_DUEL_LOSE_STAT = {1: 5, 2: 5, 3: 5, 4: 10, 5: 10}
_DUEL_WIN_SP = 30
_DUEL_LOSE_SP = 15


def duel_icon(chara_info: dict, choice: int, versus_level: int) -> int:
    key = _STAT_IDX_TO_KEY.get(choice, "vital")
    floors = (_DUEL_ENERGY_FLOORS if choice == _DUEL_ENERGY
              else _DUEL_ICON_FLOORS[min(versus_level, MAX_DUELS)])
    return 1 + sum((chara_info.get(key, 0) or 0) < f for f in floors)


def duel_options(trained_stat: str) -> list:
    """The 3 choices offered: the trained facility's stat first (155 of 155),
    then two other stats in order, or one and the energy choice (29 of 155)."""
    first = STAT_KEYS.index(trained_stat) + 1
    others = [i for i in _STAT_IDX_TO_KEY if i != first]
    if random.random() < 0.19:
        return [first, random.choice(others), _DUEL_ENERGY]
    return [first] + sorted(random.sample(others, 2))


def duel_event_entry(options: list, chara_info: dict, versus_level: int) -> dict:
    """The duel's unchecked_event_array entry. chara_id is 0 -- it's a scenario
    event, NOT a character event (chara_id 2001 made the choices non-selectable).
    The client commits with the picked gain_select_id_index.

    Each choice is rolled here: its select_index is the story arm, 1 won and 3
    lost (the real commit reply names those), which _resolve_duel reads back."""
    choices = []
    for c in options:
        icon = duel_icon(chara_info, c, versus_level)
        choices.append({"select_index": 1 if random.random() < _DUEL_WIN_ODDS[icon] else 3,
                        "receive_item_id": 0, "target_race_id": 0,
                        "gain_select_id_index": c, "select_icon": icon})
    return {
        "event_id": DUEL_EVENT_ID, "chara_id": 0, "story_id": _DUEL_STORY_ID,
        "play_timing": 6,
        "event_contents_info": {
            "support_card_id": 0, "show_clear": 0, "show_clear_sort_id": 0,
            "choice_array": choices,
            "tips_training_partner_id": None,
        },
        "succession_event_info": None, "minigame_result": None,
    }


def _duel_gains(choice: int, won: bool, versus_level: int) -> list:
    """The gain_param_array for a duel outcome."""
    level = min(versus_level, MAX_DUELS)
    energy = choice == _DUEL_ENERGY
    gains = [
        {"display_id": 14 if energy else 1, "effect_value_0": 1 if energy else choice,   # 14: a random stat
         "effect_value_1": (_DUEL_WIN_STAT if won else _DUEL_LOSE_STAT)[level], "effect_value_2": 0},
        {"display_id": 1, "effect_value_0": 30,
         "effect_value_1": _DUEL_WIN_SP if won else _DUEL_LOSE_SP, "effect_value_2": 0},
    ]
    if won:
        gains.insert(0, {"display_id": 1, "effect_value_0": 11 if energy else 50 + choice,  # 11: max energy
                         "effect_value_1": 4, "effect_value_2": 0})
        gains.append({"display_id": 6, "effect_value_0": _RACING_SPIRIT[choice],
                      "effect_value_1": 1, "effect_value_2": 0})
    return gains


def duel_preview(ctx: dict) -> list:
    """choice_reward_array shown when the duel event appears: each option's win
    and lose gains; a certain win has no lose side."""
    level = ctx.get("versus_level", 1)
    return [{"select_index": c, "gain_param_array": _duel_gains(c, won, level)}
            for c, icon in ctx.get("options") or ()
            for won in ((True,) if icon == 1 else (True, False))]


def resolve_duel(chara_info: dict, choice: int, versus_level: int, won: bool) -> None:
    """Pay the chosen option's outcome into chara_info (in place)."""
    from .. import event_engine
    level = min(versus_level, MAX_DUELS)
    key = _STAT_IDX_TO_KEY.get(choice) or random.choice(STAT_KEYS)
    if won:
        cap = "max_vital" if choice == _DUEL_ENERGY else f"max_{key}"
        chara_info[cap] = chara_info.get(cap, 0) + 4
        event_engine._apply_skill_hint(chara_info, _RACING_SPIRIT[choice], 1)
    chara_info[key] = min(chara_info.get(key, 0) + (_DUEL_WIN_STAT if won else _DUEL_LOSE_STAT)[level],
                          chara_info.get(f"max_{key}", 9999))
    chara_info["skill_point"] = chara_info.get("skill_point", 0) + (_DUEL_WIN_SP if won else _DUEL_LOSE_SP)
