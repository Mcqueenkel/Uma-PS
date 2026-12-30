"""Career simulator: plays whole careers headlessly on the server's OWN career
code and reports which decisions produce the best trainee. URA (scenario 1,
Global data) or Grand Masters (scenario 5, JP data: set "scenario": 5).

Everything that decides a turn's outcome is the server's real code
(server/app/handlers/single_mode_team.py + training_formula.py):
  * where the support cards stand each turn       (_roll_distribution)
  * the training screen's gains and failure rates (_build_training_command_info)
  * failure outcomes, rest / outing / summer camp (resolve_failure, _roll_rest_outcome, ...)
  * facility level-ups, bond gain, starting stats (_record_facility_train, _init_bonds, ...)
  * goal races vs real NPC fields, race rewards   (_simulate_career_race, _race_reward_for)
  * the final rating                              (rating_formula.get_rating)
What this file adds is only the turn loop and the decision policies.

Grand Masters ("scenario": 5) runs on server/app/scenarios/venus, the server's own
GM code, against the JP client's master.mdb:
  * goddess fragments per command, fusion, the Goddess' Wisdom   (impl.roll_offers, add_fragment)
  * goddess levels and their passives in every preview           (formula.home_gains, bonus_params)
  * facility levels from scenario points, not training count     (impl.owed_levels / raise_facility)
  * the special races T24/48/72 vs their named fields + rewards  (impl.announce, race_field, reward_effects)
  * the T77 legacy pick and the GM final at T78                  (producers.legacy_effects, final chain)
and adds one decision: WHEN to use a ready wisdom ("wisdom" / "wisdom_hold" knobs).

    python tools/career_sim.py career.json                       # compare all policies
    python tools/career_sim.py career.json -n 200 --policy balanced cautious
    python tools/career_sim.py career.json --sweep rest_at=20,30,40,50
    python tools/career_sim.py career.json --trace               # one career, turn by turn
    python tools/career_sim.py career.json --advise-turn 30      # Monte Carlo: best action at turn 30
    python tools/career_sim.py career.json --search 60 -n 24 --rank UF   # the knobs with the best chance of UF
    python tools/career_sim.py --find-card "kitasan"             # look up card ids
    python tools/career_sim.py career_gm_example.json            # Grand Masters (JP)

career.json:
    {"trainee": 100101, "stars": 3, "scenario": 5,               # scenario: 1 URA (default) / 5 Grand Masters
     "deck": [30028, 30016, [20023, 2], 30010, 30022, 30024],   # id (max limit break) or [id, LB 0-4]
     "policy": {"rest_at": 35},                                  # optional overrides for every policy
     "parents": [                                                # optional: inheritance (2 parents)
       {"card": 100201, "sparks": ["speed 3", "mile 2", "unique 2", "skill 200332 1"],
        "grandparents": [{"card": 100301, "sparks": ["speed 3"]}, {"card": 100401, "sparks": ["power 2"]}]},
       {"card": 101301, "sparks": ["stamina 3", "long 2"]}]}
    Sparks: "<speed|stamina|power|guts|wit|turf|dirt|front|pace|late|end|short|mile|middle|long> <stars>",
    "unique <stars>" (that uma's own unique skill), "skill <skill_id> <stars>" (a white spark), or a
    raw succession_factor id. The server's own inheritance applies them: blue/red/green at the start
    (_apply_inheritance) and the turn 31/55 inspirations (_roll_inspiration, compatibility included).
    A parent or grandparent may also list "wins": [win saddle ids]: every G1 two of them both won adds
    affinity, so their sparks fire more often (tools/parent_lab.py measures what that is worth).

Not modelled (so absolute numbers run low; comparisons between policies are
still fair): inheritance when "parents" is left out, the paid JP two-roll
inspiration pick (one roll, as a free account), voluntary races (only the
"extra_races" of a real career run), a missed fan or grade goal, and conditions
other than the failure ones; in URA also the trainee's own story events and goals.

Skills: hints come from the server's own sources (support-card '!' hints on
training, support events, GM race/legacy/Godolphin payouts); the shop is every
hinted skill plus the trainee's awakening skills, priced by the server's
_skill_purchase_cost (hint discount). What a skill is WORTH is MEASURED in the
real race engine before the batch: the trainee at the target stats runs the
career's final race and its last 3 other goal races (--skill-races seeds each),
with and without the skill and with +50 speed / stamina / power, on common random
numbers; a skill's worth is its finish-time gain in points of the stat a point of
which gains the most there (so a heal on a stamina-starved long race is weighed
against stamina, not against speed that can't be used). Measured once
per trainee/deck/parents and cached (%TEMP%/umaps_career_sim/skill_values_*.json).
--no-skill-measure, or the "skills_guess" policy, uses the old effect-size heuristic.

The best player is POLICIES["value"] (Grand Masters): it scores every option, rests and outings included, by
the change it makes to a learned value of the state (tools/gm_value.json, see option_delta). Against the
hand-tuned "rating" player it finishes about 1,400 rank-score points higher over 34 real decks, about 1,300 on
the 13 it never learned from. Every report states the chance of reaching UG / UF / UE (where those ranks start) with
its standard error; --search --rank UF looks for the knobs that maximise that chance instead of the mean.
"""

from __future__ import annotations

import argparse
import copy
import functools
import hashlib
import json
import operator
import os
import random
import re
import statistics
import sys
import tempfile
import threading
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

SERVER = Path(__file__).resolve().parents[1] / "server"
STATS = ("speed", "stamina", "power", "guts", "wiz")
LABEL = {101: "Speed", 105: "Stamina", 102: "Power", 103: "Guts", 106: "Wit",
         601: "Speed*", 602: "Stamina*", 603: "Power*", 604: "Guts*", 605: "Wit*",
         701: "Rest", 301: "Outing", 304: "Camp rest", 801: "Infirmary", 390: "Goddess outing"}

# Grand Masters' goddess card 30137: what each goddess-outing story pays. The server has no event
# data for 8301370xx (it pays only their knowledge fragment and 021's Pure Passion), so these are
# measured from the per-event payout rows of 13 real MQA careers (2026-12-12 logs, check_event rows:
# identical in every career; energy = the uncapped ones). The 390 command
# itself pays only +1 mood. (spd, sta, pow, gut, wit, energy, SP, hints)
ANCESTOR_PAY = {6: (12, 0, 0, 0, 12, 32, 0, (200682, 200992)),   # 1st, Godolphin 9041 (21076)
                7: (0, 8, 8, 8, 0, 32, 0, (201702, 200742)),     # 2nd, Byerley 9042 (21077)
                5: (0, 0, 0, 0, 0, 45, 24, (201591, 200362)),    # 3rd, Darley 9040 (21075)
                20: (24, 0, 0, 0, 24, 45, 0, ()),               # 21078; energy from 5 uncapped real rows
                21: (9, 9, 9, 9, 9, 52, 36, ((202551, 3),))}     # 21079, then grants Pure Passion
FIRST_MEETING = (3, 3, 3, 3, 3, 10)  # 830137001: stats, energy
UNLOCK_PAY = (6, 6, 6, 6, 6, 12)     # 830137002, the outing unlock (+ Pure Passion): stats, SP
NEW_YEAR_PAY = (36, 20, ((201571, 1), (202551, 3)))  # 830137032 arriving at T25, if unlocked: SP, energy, hints
MAX_VITAL_PAY = {7: 4}               # 830137007 also raises max energy (13/13 real careers)
ANCESTOR_ORDER = (9041, 9042, 9040)  # the real order (#1 Godolphin in 94% of careers)

# Decision policies. Each is a set of knobs for one rule (see choose()):
#   outing_mood  go on an outing when mood (1 awful .. 5 great) is at or below this
#   rest_at      rest when energy is below this ...
#   max_fail     ... or when the best training's failure % is above this (no effect at rest_at >= 47: above
#                that energy no board shows more than 8%)
#   low_gap      ... but still train when that beats the rest (or the free Wit training) by this many points
#                and fails at most low_fail % (0 = never)
#   bond         value of +bond on a card not yet at 80 (rainbow), until turn bond_until
#   sp           value of 1 skill point
#   fail_cost    value a failed training is assumed to cost
#   objective    "targets": a stat point is worth its weight until the stat reaches its target,
#                a quarter of that after (race-ready build); "rating": the game's rank score
#   targets / weights   per-stat, for "targets" (override in career.json's "policy")
#   skills       "races": before every race buy skills worth >= skill_eff stat points per SP, then
#                spend everything before the last race; "final": only before the last race; "none"
#   own_golds    0 = never buy the trainee's own golds, the ones that evolve at the finish (MQA's rule)
#   awakening    the trainee card's awakening level (unlocks its own skills in the shop)
#   skill_value  "rank": the skill's rank-score points per SP (measured best for the score); "measured"
#                (race-engine table, see measure_skills: mostly noise at 16 races) or "heuristic" (skill_guess)
#   speed_first  with card 30134 (+4% training per speed skill owned, up to 5): buy 5 speed skills by ~T30
#   anc_target   Grand Masters: take the goddess outings left once this turn is reached (MQA's
#                OUTING_TARGET), and any time they'd replace a rest / plain outing or mood just dropped;
#                anc_slack: also when the free turns left before it are within this many of the outings
#                left; 0 = never take one
#   rank_w       stat points one rank-score point of a skill is worth when buying (the rank counts
#                every skill's grade, race use or not); 0 = race value only
#   hint_v       value of one skill-hint level when picking a support event's choice
#   pre_sta      stamina to have before a 2400 m goal race (Derby, Oaks), scaled by distance for the LONGEST one
#                still to come (Kikuka Sho 3000 m: x1.25, chased from turn 1): until that race, each stamina point below it is worth pre_sta_w
#                more (0 = off). Real 103102 careers race the
#                Derby at ~268 stamina and meet it 61/61; the sim's Derby wins 30% at 268, 82% at 368
#   wisdom       Grand Masters: "asap" uses a ready wisdom at once (measured best: a held wisdom blocks
#                new fragment offers); "smart" holds it for a turn it adds >= wisdom_min to the best
#                option, at most wisdom_hold turns
#   frag         Grand Masters: value of one knowledge fragment a training offers (x2 when doubled);
#                frag_g {"9040" Darley, "9041" Godolphin, "9042" Byerley}: extra for that goddess's colour
#   steer        Grand Masters: value of a fragment in the goddess colour wanted next (target_goddess) when it
#                decides the wisdom's colour (slots 1 and 5), less in the other slots
#   phases       per-year overrides of any knob above: {"1": {...}} junior T1-24, "2" classic, "3" senior
#   objective "value" (POLICIES["value"], the best player so far, Grand Masters only): every option, rests,
#                outings and goddess outings included, is scored by the change it makes to a LEARNED value of
#                the state (tools/gm_value.json, see option_delta); rest_at, max_fail, outing_mood, low_gap,
#                bond, sp, fail_cost, hint_v, anc_* and pre_sta are not used then (goal_risk() looks after
#                the long goal races). skills and speed_first are.
#   value_mul    with "value": {feature: factor} scales that feature's learned weight (what --search varies)
BASE = dict(pre_sta=0, pre_sta_w=2, rank_w=0.3, anc_target=36, anc_slack=4, hint_v=8, outing_mood=2, rest_at=35, max_fail=20, bond=3, bond_until=36, sp=0.3, fail_cost=30,
            wisdom="asap", wisdom_min=15, wisdom_hold=3, skills="races", skill_eff=0.25, awakening=5,
            skill_value="measured",
            objective="targets", targets={"speed": 1100, "stamina": 700, "power": 800, "guts": 350, "wiz": 500},
            weights={"speed": 1.3, "stamina": 1.0, "power": 1.0, "guts": 0.7, "wiz": 0.9})
POLICIES = {
    "balanced":   BASE,
    "rating":     {**BASE, "objective": "rating", "skill_value": "rank", "skills": "final", "speed_first": 1,
                   "low_gap": 100, "low_fail": 10},
    "value":      {**BASE, "objective": "value", "skill_value": "rank", "skills": "final", "speed_first": 1},
    "speed":      {**BASE, "weights": {"speed": 2.0, "stamina": 1.0, "power": 1.0, "guts": 0.5, "wiz": 0.8}},
    "friendship": {**BASE, "bond": 9, "bond_until": 48},
    "aggressive": {**BASE, "outing_mood": 1, "rest_at": 15, "max_fail": 45},
    "cautious":   {**BASE, "outing_mood": 3, "rest_at": 55, "max_fail": 8},
    "random":     dict(random=True),
    "skills_late": {**BASE, "skills": "final"},
    "no_skills":  {**BASE, "skills": "none"},
    "skills_guess": {**BASE, "skill_value": "heuristic"},
    "wisdom_hold": {**BASE, "wisdom": "smart"},  # Grand Masters only
    "no_goddess_outings": {**BASE, "anc_target": 0},  # Grand Masters only
}
GM_ONLY = {"value", "wisdom_hold", "no_goddess_outings"}

G = None  # the server modules, loaded once per process by boot()
GM = False  # Grand Masters career (config "scenario": 5); set by boot() in every process


def boot():
    """Import the server's career code, isolated from any real save."""
    global G, GM
    if G is not None:
        return G
    # main() sets UMA_REGION=jp for a Grand Masters config (JP-only scenario: JP master.mdb, JP rules);
    # the worker processes inherit it.
    GM = os.environ.get("UMA_REGION") == "jp"
    os.environ.setdefault("UMA_DATA_ROOT", str(Path(tempfile.gettempdir()) / "umaps_career_sim"))
    os.environ.setdefault("UMA_ADMIN_ENABLED", "0")
    if os.environ.get("UMA_SIM_CALIB"):
        load_calib()
    if not (SERVER / "race_engine_rs/target/release").exists():
        os.environ.setdefault("UMA_DISABLE_RACE_ENGINE_RS", "1")
    sys.path.insert(0, str(SERVER))
    import logging
    logging.disable(logging.WARNING)
    from app.simulation import race_exact_engine
    exact = SERVER / "race_exact_rs/target/release" / ("race_exact_rs.exe" if os.name == "nt" else "race_exact_rs")
    if not (exact.exists() and (SERVER / "data/race_param_define_global.json").exists()):
        # ponytail: the replay-exact Rust engine isn't built/extracted here, so races fall
        # through to the server's Python engine (same rules, not bit-exact). The launcher builds it.
        race_exact_engine.run_simulation = lambda *a, **k: None
    # ponytail: speed only, results unchanged (checked on 6 careers). Nobody watches the races, so
    # skip encoding the client's replay; master.mdb is read-only here, so cache its queries.
    from app import master_data
    from app.simulation import race_simulator
    race_simulator.build_race_scenario = lambda *a, **k: ("", 0, 0)
    race_simulator.result_row = lambda *a: {}  # the server reads it from that replay after a Global race
    # ... nor needs the race's frames, or the runners still on the course once the trainee (horse 0)
    # is home: the engine runs the same race and returns only its result. Other runners' places
    # behind hers are not real.
    build_input = race_exact_engine.build_input

    def results_only(*a, **k):
        race, order = build_input(*a, **k)
        return {**race, "results_only": True, "stop_at": order.index(0)}, order
    race_exact_engine.build_input = results_only
    race_exact_engine.encode_snapshot = lambda snapshot: ""
    # ... and no hang guard per race (a thread each): the engine stops by itself after a tick limit.
    race_exact_engine.threading = argparse.Namespace(
        Lock=threading.Lock, Timer=lambda *a: argparse.Namespace(start=lambda: None, cancel=lambda: None))
    race_simulator._final_stretch_overtakes = lambda course, frames, results: [0] * len(results)
    for name in ("query", "query_one"):
        fn, memo = getattr(master_data, name), {}
        def cached(sql, params=(), _fn=fn, _memo=memo):
            key = (sql, tuple(params))
            if key not in _memo:
                _memo[key] = _fn(sql, params)
            v = _memo[key]
            return list(v) if isinstance(v, list) else v
        setattr(master_data, name, cached)
    from app import config, rating_formula, training_formula
    if not os.environ.get("UMA_SIM_PS_CONFIG"):
        # Real game rules: ignore client_config.json's testing knobs (force_failure_rate,
        # energy_cost_multiplier, ...) unless --ps-config asks to mirror this server's settings.
        config.load = lambda: {}
    # speed only: card lookups are fixed by master.mdb, which cannot change during a run
    import functools
    def remember(mod, *names):
        for name in names:
            setattr(mod, name, functools.lru_cache(maxsize=100_000)(getattr(mod, name)))
    remember(training_formula, "_card_meta", "_unique_rows", "unique_params", "bond_gated_effect", "unique_effect",
             "level_cap_for", "card_level", "master_effect", "_facility_base_failure", "card_type_index",
             "_unique_conditional_training_bonus", "friendship_energy_down", "_friendship_stack_bonus",
             "_low_energy_friendship_bonus", "_deck_card_type_count")
    training_formula._deck_card_type_count = lambda ids, _fn=training_formula._deck_card_type_count: _fn(tuple(ids or ()))
    from app import event_engine, scenarios
    from app.handlers import collection, conditions, pal_cards, single_mode_events, single_mode_team
    # the random support event looks through every card there is, one query per story: read both tables once
    event_engine.event_title = {r["i"]: r["text"] for r in master_data.query(
        "SELECT [index] AS i, text FROM text_data WHERE category=181")}.get
    event_engine._story_row_exists = {r["story_id"] for r in master_data.query(
        "SELECT story_id FROM single_mode_story_data")}.__contains__
    remember(event_engine, "card_chara_id", "_parse_value")
    # what the client shows of an event's reward: nobody looks at it here
    event_engine._encode_gains = lambda *a: []
    event_engine.not_up_snapshot = event_engine.not_up_info = lambda *a: {}
    remember(scenarios, "get")
    scenarios.for_chara = lambda ci: scenarios.get(ci.get("scenario_id") if isinstance(ci, dict) else None)
    # no player is stored here, so skip asking the save file on every race
    from app import state as state_store
    if state_store.get_state("0") is None:
        state_store.get_state = lambda viewer_id: None
    import gc
    gc.freeze()  # what is loaded by now stays: don't walk it again and again
    gc.set_threshold(100_000, 20, 100)
    # her goal races stay as they are at the start (chapters()): play() reads them once, "extra_races" holds what a
    # real career ran. Stopped here, not by the look of an effect: one story hides its change in a mood branch
    single_mode_team.switch_route_race = single_mode_team.cancel_route_race = \
        single_mode_team.restrict_racing = lambda *a, **k: False
    # every state copied here is plain JSON data, which marshal copies several times faster
    import marshal
    slow = copy.deepcopy

    def fast(x, memo=None):
        try:
            return marshal.loads(marshal.dumps(x))
        except ValueError:  # something that isn't plain data
            return slow(x, memo)
    copy.deepcopy = fast
    G = argparse.Namespace(s=single_mode_team, tf=training_formula, ev=single_mode_events, rating=rating_formula,
                           cond=conditions, engine=event_engine, collection=collection, pal=pal_cards)
    if os.environ.get("UMA_REGION") == "jp":
        from app.scenarios.ramen import formula as home
        from app.scenarios.venus import formula, impl, master, producers
        G.scen, G.impl, G.M, G.prod = scenarios.get(5), impl, master, producers
        # a career's state holds every key from its first look on: hand it out without checking them again
        impl.state = lambda fs, _fn=impl.state: fs.get(impl.STATE_KEY) or _fn(fs)
        impl.CE.career_salt = lambda fs, _fn=impl.CE.career_salt: (fs.get(impl.CE.STATE_KEY) or {}).get("salt") or _fn(fs)
        impl._smt = lambda: single_mode_team
        remember(home, "_own_effects", "_conditional_types")
        remember(master, "spirit_id", "passive", "slot_value")
        per_board(home, "deck", "bonds")
        per_board(single_mode_team, "_support_card_levels")
        # the training's gains and the goddess bonus on top both start from the same home line and energy
        for name in ("home_line", "energy"):
            def shared(ci, cmd, level, partners, *a, _fn=getattr(formula, name), **k):
                memo = BOARD.get(id(ci))
                if memo is None:
                    return _fn(ci, cmd, level, partners, *a, **k)
                key = (_fn, cmd, level, tuple(partners), *a[1:], *k.items())  # a[0]: the deck's levels, one per board
                if key not in memo:
                    memo[key] = _fn(ci, cmd, level, partners, *a, **k)
                return memo[key]
            setattr(formula, name, shared)
        G.scen.hint_partners = lambda *a, _fn=G.scen.hint_partners: a[-1] if a[-1] is LATER else _fn(*a)
    # each "!" is a random stream of its own, and only the facility trained on pays its hint: a policy known not
    # to read them (random, "targets", "rating") has them rolled for that facility alone (training_hints)
    G.hinting = single_mode_team._hinting_partners
    single_mode_team._hinting_partners = lambda ci, turn, partners: (
        G.hinting(ci, turn, partners) if P_NOW.get("model") or ci["scenario_id"] not in (1, 5)
        or P_NOW.get("objective") not in (None, "targets", "rating") else LATER)
    remember(single_mode_team, "_skill_hint_chance")
    per_board(single_mode_team, "_deck_support_card_levels", "career_seed")
    return G


LATER = ...  # a facility's tips_event_partner_array not rolled yet; len() of it fails, so no policy can misread it
BOARD: dict = {}  # {id(trainee), id(save): {function: result}} while options() builds a board, else empty


def per_board(mod, *names) -> None:
    """speed only: the server asks for the deck, its bonds, its cards' levels again at every facility. Nothing they
    read moves while one board is built, so each answer is kept until options() returns."""
    def wrap(fn):
        def once(who):
            memo = BOARD.get(id(who))
            if memo is None:
                return fn(who)
            try:
                return memo[fn]
            except KeyError:
                return memo.setdefault(fn, fn(who))
        return once
    for name in names:
        setattr(mod, name, wrap(getattr(mod, name)))


# --- career state ------------------------------------------------------------

SPARK_GROUP = {"speed": 1, "stamina": 2, "power": 3, "guts": 4, "wit": 5, "turf": 11, "dirt": 12,
               "front": 21, "pace": 22, "late": 23, "end": 24, "short": 31, "mile": 32, "middle": 33, "long": 34}


@functools.lru_cache(maxsize=None)
def spark_id(text, card: int) -> int:
    """'speed 3' / 'unique 2' / 'skill 200332 1' / 1003 -> a succession_factor id (group * 100 + stars)."""
    from app import master_data
    if isinstance(text, int):
        fid = text
    else:
        *what, stars = str(text).lower().split()
        if what == ["unique"]:
            group = card
        elif what and what[0] == "skill":
            row = skill_row(int(what[1]))
            group = row["group_id"] if row else 0
        else:
            group = SPARK_GROUP.get(" ".join(what), 0)
        fid = group * 100 + int(stars)
    if not master_data.query_one("SELECT 1 FROM succession_factor WHERE factor_id=?", (fid,)):
        sys.exit(f"spark {text!r} (factor {fid}) is not in master.mdb")
    return fid


def lineage(cfg: dict) -> dict:
    """The config's parents as the trained-chara entries the server reads (_roster_by_trained_id)."""
    def member(m):
        return [{"factor_id": spark_id(x, int(m["card"]))} for x in m.get("sparks") or ()]
    roster = {}
    for i, p in enumerate(cfg.get("parents") or (), 1):
        roster[i] = {"trained_chara_id": i, "card_id": int(p["card"]), "factor_info_array": member(p),
                     "win_saddle_id_array": list(p.get("wins") or ()),  # G1s won in common raise affinity
                     "succession_chara_array": [{"position_id": pos, "card_id": int(g["card"]),
                                                 "factor_info_array": member(g),
                                                 "win_saddle_id_array": list(g.get("wins") or ())}
                                                for pos, g in zip((10, 20), p.get("grandparents") or ())]}
    return roster


def use_parents(cfg: dict) -> dict:
    """Make the server read the sim's parents instead of a save's collection (in this process)."""
    roster = lineage(cfg)
    G.s._roster_by_trained_id = lambda viewer_id: roster
    return roster


def stage(st: dict, name: str) -> None:
    """Common random numbers: every part of every turn gets its own random stream, so two policies on one
    seed meet the same boards, events and races again after they have played differently."""
    if "seed" in st:
        random.seed(f"{st['seed']}|{st['ci']['turn']}|{name}")


def new_career(cfg: dict) -> dict:
    s = boot().s
    card = int(cfg["trainee"])
    rd = s._card_rarity_row(card, cfg.get("stars", 3))
    if rd is None:
        sys.exit(f"trainee card {card} not found in master.mdb (try --find-card)")
    deck = [d if isinstance(d, list) else [d, 4] for d in cfg["deck"]]
    scenario = int(cfg.get("scenario", 1))
    ci = {"card_id": card, "chara_id": card // 100, "rarity": int(cfg.get("stars", 3)), "talent_level": int(cfg.get("awakening", 5)), "scenario_id": scenario, "start_time": str(random.random()), "turn": 1, "vital": 100, "max_vital": 100,
          "motivation": 3, "fans": 1, "skill_point": START_SP if scenario == 5 else 0, "skill_array": [], "chara_effect_id_array": [],
          "support_card_array": [{"position": i + 1, "support_card_id": int(sid), "limit_break_count": lb,
                                  "exp": 10 ** 9} for i, (sid, lb) in enumerate(deck)],
          "evaluation_info_array": [{"target_id": i + 1, "evaluation": 0, "is_appear": 1} for i in range(len(deck))]}
    from app.scenarios import cap_bonus_for_scenario
    caps = cap_bonus_for_scenario(scenario)  # per scenario: Grand Masters is 1500/1400/1500/1300/1300
    for stat, col in s._STAT_TO_RARITY_COL.items():
        ci[stat] = rd[col]
        ci[f"max_{stat}"] = rd[f"max_{col}"] + caps[stat]
    for apt in s._APTITUDE_FIELDS:
        ci[apt] = rd[apt]
    ci["route_id"], ci["route_race_id_array"] = s._career_route(scenario, card // 100, ci)
    s._grant_unique_skill(ci)
    s._init_bonds(ci)
    s._apply_initial_stats(ci)
    roster = use_parents(cfg)
    start = {f"succession_trained_chara_id_{i}": i for i in roster}
    s._apply_inheritance(ci, 0, start)
    # The career as the server stores it: full_state[STATE_KEY]["data"] holds chara_info,
    # home_info and race_history, which the scenario hooks read back.
    cd = {"chara_info": ci, "home_info": {"command_info_array": []}, "race_history": []}
    fs = {s.STATE_KEY: {"data": cd},
          G.collection.SUPPORT_CARD_KEY: [{"support_card_id": int(sid), "limit_break_count": lb, "exp": 10 ** 9}
                                          for sid, lb in deck]}
    return {"ci": ci, "cd": cd, "fs": fs, "fired": set(), "history": cd["race_history"], "failed_goal": None,
            "fails": 0, "rests": 0, "outings": 0, "infirmary": 0, "events": 0, "rainbows": 0,
            "trained": {b: 0 for b in (101, 105, 102, 103, 106)}, "races": [], "sprace": [], "gm_won": None,
            "wisdom_log": [], "hints": 0, "bought": [], "sp_spent": 0, "start": start, "sparks": 0,
            "cfg": cfg, "ancestor": 0, "passion_turns": 0, "goals": set(), "chapters": set()}


def rating(ci: dict) -> int:
    return _rating(tuple([ci[k] for k in STATS]))


@functools.lru_cache(maxsize=4096)  # the same trainee is rated again for every option and event choice
def _rating(stats: tuple) -> int:
    return boot().rating.get_rating(stats)


def options(st: dict, dist=None) -> list:
    """The turn's enabled commands exactly as the server builds the training screen."""
    global FS_NOW
    ci, fs = st["ci"], st["fs"]
    FS_NOW = fs if GM else None
    if GM:
        G.scen.settle(fs, ci)  # the fragment table empties on the command after a wisdom
        if ci["turn"] in st["goals"]:  # a goal race's screen is locked, its facilities empty: only its offers count
            st.get("salt") or random.getrandbits(30)
            G.impl.roll_offers(fs, ci, ci["turn"], [{"command_type": 1, "command_id": c} for c in st["trained"]])
            return []
    BOARD.update({id(ci): {}, id(fs): {}})
    try:
        return _options(st, dist)
    finally:
        BOARD.clear()


def _options(st: dict, dist) -> list:
    s = G.s
    ci, turn = st["ci"], st["ci"]["turn"]
    fs = st["fs"] if GM else None  # with full_state the scenario's own preview hooks run
    dist = dist or s._roll_distribution(ci, turn, salt=st.get("salt") or random.getrandbits(30), full_state=fs)
    cmds = s._build_training_command_info(
        ci, [], dist, turn=turn, facility_levels=s._facility_levels(st["cd"]), camp=s._is_camp_turn(turn),
        support_card_levels=s._deck_support_card_levels(ci), full_state=fs)
    st["cd"]["home_info"]["command_info_array"] = cmds  # the screen trained from (hint reveals read it)
    if GM:
        # Rolls this turn's goddess bonus line + fragment offers; exec_command pays the bonus on top.
        G.impl.state(fs)["preview"] = {}  # last turn's: nobody asks here whether the new one differs
        G.scen.command_info(fs, ci, cmds)
        OFFERS[:] = (G.impl.state(fs).get("offers") or {}).get("rows") or []
        for c in cmds:
            if c["command_type"] == 1:
                c["screen_params"] = c["params_inc_dec_info_array"]  # what home_info shows (MQA logs this)
                c["params_inc_dec_info_array"] = s._merge_preview_params(
                    c["params_inc_dec_info_array"], G.scen.training_award_bonus(fs, ci, c["command_id"]))
    # ponytail: voluntary races (401) aren't offered.
    opts = [c for c in cmds if c["is_enable"] and c["command_id"] in LABEL and c["command_id"] != 390]
    anc = GM and next((c for c in cmds if c["is_enable"] and c["command_id"] == 390), None)
    partners = {p for p, card in s._outing_partners(fs, ci) if card == G.M.LINK_CARD} if anc else ()
    entry = s._pal_card_entry(fs, G.M.LINK_CARD) if GM else {}
    partner = next((p for p in ANCESTOR_ORDER if p in partners  # the first goddess with a story left
                    and G.pal.outing_story(G.M.LINK_CARD, p, s._member_step(entry, p))), None)
    if partner and turn < 72:  # MQA's OUTING_DEADLINE
        left = 5 - sum((entry.get("steps") or {}).values())
        target = P_NOW.get("anc_target", 36)
        free = sum(1 for t in range(turn, target) if t not in st["goals"] and t not in (24, 48, 72)
                   and not s._is_camp_turn(t))
        opts.append({**anc, "command_type": 3, "partner": partner, "left": left, "free": free,
                     "training_partner_array": [], "params_inc_dec_info_array": [], "failure_rate": 0})
    if G.cond.any_negative(ci) and not s._is_camp_turn(turn):
        opts.append({"command_type": 8, "command_id": 801, "training_partner_array": [],
                     "params_inc_dec_info_array": [], "failure_rate": 0})
    return opts


def gains_of(cmd: dict) -> dict:
    g = {"sp": 0, "energy": 0}
    for p in cmd["params_inc_dec_info_array"]:
        tt, v = p["target_type"], p["value"]
        if 1 <= tt <= 5:
            g[STATS[tt - 1]] = v
        elif tt == 30:
            g["sp"] = v
        elif tt == 10:
            g["energy"] = v
    return g


def _pos_to_sid(ci):
    return {c["position"]: c["support_card_id"] for c in ci["support_card_array"]}


def is_rainbow(ci, cmd) -> bool:
    s, tf = G.s, G.tf
    fac = tf._facility_index_for(s._CAMP_BASE_BY_ID.get(cmd["command_id"], cmd["command_id"]))
    sids = _pos_to_sid(ci)
    return any(p in sids and tf.card_type_index(sids[p]) == fac and s._bond_of(ci, p) >= 80
               for p in cmd["training_partner_array"])


def apply(st: dict, cmd: dict) -> str:
    """Commit one command the way exec_command does. Returns a short result note."""
    s, tf, ev = G.s, G.tf, G.ev
    ci, cid = st["ci"], cmd["command_id"]
    if cmd["command_type"] == 1:
        base = s._CAMP_BASE_BY_ID.get(cid, cid)
        sids = _pos_to_sid(ci)
        partners = [p for p in cmd["training_partner_array"] if p in sids]
        fail = cmd["failure_rate"]
        if random.random() * 100 < fail:
            st["fails"] += 1
            if base == 106:
                ci["vital"] = min(ci["max_vital"], ci["vital"] + 5)
            else:
                worst = ev.roll_fail_event(fail, False, ci["scenario_id"]) in ev.WORST_FAIL_EVENTS
                ev.resolve_failure(ci, worst, 1, s._COMMAND_TRAINED_STAT[base])
            return "FAILED"
        st["rainbows"] += is_rainbow(ci, cmd)
        g = gains_of(cmd)
        for k in STATS:
            ci[k] = min(ci[f"max_{k}"], ci[k] + g.get(k, 0))
        ci["skill_point"] += g["sp"]
        ci["vital"] = max(0, min(ci["max_vital"], ci["vital"] + g["energy"]))
        for p in partners:
            s._set_bond(ci, p, min(100, s._bond_of(ci, p) + G.cond.bond_gain(ci, s.training_bond_gain(sids[p]))))  # +2 while Charming
        st["card_trained"] = st.get("card_trained") or any(sids[p] == 30137 for p in partners)
        if GM:  # fragment + facility points (GM levels facilities from points, not training count)
            G.scen.award_training_gains(st["fs"], ci, {"current_turn": ci["turn"], "command_type": 1,
                                                       "command_id": cid})
        elif base == cid:  # camp trainings don't level facilities
            s._record_facility_train(st["cd"], base, ci)
        st["trained"][base] += 1
        training_hints(st, cid)
        return "ok"
    if cid == 390:
        return ancestor_outing(st, cmd)
    if GM and cid in (701, 301):  # an outing / rest earns its offered fragment (a knowledge event)
        G.scen.award_training_gains(st["fs"], ci, {"current_turn": ci["turn"], "command_type": cmd["command_type"],
                                                   "command_id": cid})
    if cid == 701:
        out = s._roll_rest_outcome()
        s._apply_rest_outcome(ci, out)
        st["rests"] += 1
        return f"+{out['energy']} energy"
    if cid == 301:
        s._apply_recreation(ci, ci["vital"])
        st["outings"] += 1
        return "mood up"
    if cid == 304:
        s._apply_camp_rest(ci, ci["vital"])
        st["rests"] += 1
        return "+40 energy, mood up"
    if cid == 801:
        ci["vital"] = min(ci["max_vital"], ci["vital"] + s._INFIRMARY_ENERGY)
        cured = G.cond.cure_one_negative(ci, s._INFIRMARY_CURE_CHANCE)
        st["infirmary"] += 1
        return "cured" if cured else "+20 energy"
    return "?"


def ancestor_outing(st: dict, cmd: dict) -> str:
    """A goddess outing as exec_command 390 + its story's check_event: the knowledge fragment, the
    server's outing bookkeeping (steps, 020/021 after all three goddesses), the measured story payout,
    then on_event_resolved (021 = 21079 grants Pure Passion)."""
    s, pc, ci, fs = G.s, G.pal, st["ci"], st["fs"]
    card, partner = G.M.LINK_CARD, cmd["partner"]
    G.scen.award_training_gains(fs, ci, {"current_turn": ci["turn"], "command_type": 3, "command_id": 390})
    sid = pc.outing_story(card, partner, s._member_step(s._pal_card_entry(fs, card), partner))
    if sid is None:  # a goddess with no story left: a plain outing, its knowledge event only
        ci["motivation"] = min(5, ci["motivation"] + 1)
        st["ancestor"] += 1
        return f"goddess outing with {partner} (no story left)"
    fs[s.PAL_EVENT_CTX_KEY] = [{"card_id": card, "story_id": sid, "kind": "outing", "partner": partner}]
    passion = copy.deepcopy(fs.get(s.PURE_PASSION_KEY))
    ci["turn"] += 1  # the story resolves at check_event, on the arrived turn (as Pure Passion grants count it)
    s._commit_pal_event(fs, ci, 1, story_id=sid)
    # 30137 grants no Pure Passion when all three goddesses are done (real logs: only the unlock, card003 (c)
    # and 021 do); _commit_pal_event's generic group finale would
    fs[s.PURE_PASSION_KEY] = passion if passion is not None else {}
    fs[s.PAL_EVENT_CTX_KEY] = []
    *stats, energy, sp, hints = ANCESTOR_PAY.get(sid - pc.story_base(card), (0,) * 7 + ((),))
    pay(st, [{"type": k, "value": f"+{v}"} for k, v in zip(("speed", "stamina", "power", "guts", "wiz"), stats) if v]
        + [{"type": "skill_points", "value": f"+{sp}"}]
        + [{"type": "skill_hint", "skill_id": h[0] if isinstance(h, tuple) else h,
            "value": h[1] if isinstance(h, tuple) else 1} for h in hints])
    ci["max_vital"] += MAX_VITAL_PAY.get(sid - pc.story_base(card), 0)
    ci["vital"] = min(ci["max_vital"], ci["vital"] + energy)
    ci["motivation"] = min(5, ci["motivation"] + 1)
    for pos, sid_ in _pos_to_sid(ci).items():
        if sid_ == card:  # every goddess outing: the card's bond +5 (319/329 real ones)
            s._set_bond(ci, pos, min(100, s._bond_of(ci, pos) + 5))
    G.scen.on_event_resolved(fs, ci, (pc.wire_ids(card, sid) or (0,))[0])
    ci["turn"] -= 1
    s._pure_passion_effects(fs, ci, ci["turn"])
    st["ancestor"] += 1
    return f"goddess outing with {partner} (story {sid})"


def link_card_upkeep(st: dict) -> None:
    """The goddess card's state as the server's turn upkeep keeps it: met at the T2 reveal (205002),
    then the per-turn outing-unlock roll (which grants Pure Passion), and Pure Passion's expiry."""
    s, ci, fs, turn = G.s, st["ci"], st["fs"], st["ci"]["turn"]
    entry = s._pal_card_entry(fs, G.M.LINK_CARD)
    pos = next((c["position"] for c in ci["support_card_array"] if c["support_card_id"] == G.M.LINK_CARD), None)
    if pos is None:
        return
    if turn == 2:  # 205002 is served at played == 2: the card trains from T3
        G.prod._world(fs, ci, None, 1)
    if turn == 25:  # the New Year date (21080 / 830137032) rides the T25 beat (paid on arrival, below)
        entry["new_year_fired"] = 1
    if not entry.get("met"):
        if st.pop("card_trained", False):  # 21072, the first meeting, on the first training with the card
            entry["met"] = 1
            *stats, energy = FIRST_MEETING
            s._set_bond(ci, pos, min(100, s._bond_of(ci, pos) + 10))  # 64 of 65 real first meetings: +14 with the training's 4
            pay(st, [{"type": k, "value": f"+{v}"} for k, v in zip(STATS, stats)])
            ci["vital"] = min(ci["max_vital"], ci["vital"] + energy)
    elif not entry.get("unlocked") and random.random() < s.pal_unlock_chance(G.M.LINK_CARD, s._bond_of(ci, pos)):
        entry["unlocked"] = 1
        s._grant_pure_passion(fs, ci, G.M.LINK_CARD, turn + 1)
        *stats, sp = UNLOCK_PAY
        pay(st, [{"type": k, "value": f"+{v}"} for k, v in zip(STATS, stats)] + [{"type": "skill_points", "value": f"+{sp}"}])
    if turn == 24 and entry.get("unlocked"):  # 830137032 arrives at T25: real logs count it in T24 -> T25
        sp, energy, hints = NEW_YEAR_PAY
        pay(st, [{"type": "skill_points", "value": f"+{sp}"}]
            + [{"type": "skill_hint", "skill_id": h, "value": v} for h, v in hints])
        ci["vital"] = min(ci["max_vital"], ci["vital"] + energy)
    s._pure_passion_effects(fs, ci, turn + 1)
    st["passion_turns"] += G.M.PURE_PASSION in (ci.get("chara_effect_id_array") or ())


def tip_levels(ci: dict) -> dict:
    return {(t["group_id"], t["rarity"]): t["level"] for t in ci.get("skill_tips_array") or ()}


def hint_gain(a: dict, b: dict) -> int:
    """Skill-hint levels gained between two {(group, rarity): level} snapshots."""
    return sum(max(0, v - a.get(k, 0)) for k, v in b.items())


# Support-card events fire on 25-30% of command turns through turn 71 (the server's own
# bot-log measurement, see single_mode_team._SUPPORT_EVENT_CHANCE); ~80% are the card's
# next chain event, the rest a random one. ponytail: deck cards only, and trainee/outing
# story events aren't produced -- the server fires those inline in exec_command.
START_SP = 120  # the opening story event (3000): +120 SP in 476/476 real Grand Masters careers


def support_event(st: dict, P: dict, after_race: bool = False):
    """Maybe fire one support-card event (the server's own roll), taking the best choice."""
    s, engine = G.s, G.engine
    ci = st["ci"]
    if not GM:
        after_race = False  # Global rolls the same after a race
        turn = ci["turn"] + 1
        own = [h for h in s._roll_chara_random({**ci, "turn": turn}, st["fired"]) if h and h[0][0] % 1000 != 523]
        if own or turn in s._CALENDAR_TURNS[ci["scenario_id"]]:
            st["fired"] |= {random.choice(h)[0] for h in own}
            return None  # her own story or the career's took the turn (its reward is not modelled)
    if after_race and random.random() >= s._POST_RACE_SUPPORT_CHANCE:
        return None
    st["fs"][engine.FIRED_EVENTS_KEY] = list(st["fired"])
    ci["turn"] += 1  # the server rolls on the turn the action arrives at
    hit = s.roll_support_pick(st["fs"], ci, force=after_race)
    ci["turn"] -= 1
    if not hit:
        return None
    card, story_id, title, event, _ = hit
    st["fired"].add(story_id)
    st["events"] += 1
    return f"event: {title} ({best_choice(st, P, event, card)})"


def best_choice(st: dict, P: dict, event: dict, card: int | None) -> str:
    """Resolve an event with its most valuable choice (each one tried on a copy)."""
    engine, ci = G.engine, st["ci"]
    n = max(1, len(event.get("choices") or ()))
    best, best_v, tips = 1, None, tip_levels(ci)
    for i in range(1, n + 1) if n > 1 else ():
        trial = copy.deepcopy(ci)
        # all a choice writes in the save is that a card's chain ended
        save = {**st["fs"], engine.CHAIN_ENDED_KEY: list(st["fs"].get(engine.CHAIN_ENDED_KEY) or ())}
        engine.apply_choice(trial, event, i, source_card_id=card, full_state=save)
        if P.get("objective") == "value":
            v = (state_value(trial, P) - state_value(ci, P)
                 + weights(ci["turn"] + 1, P)[0][VNAMES.index("hint")] * hint_gain(tips, tip_levels(trial)))
        else:
            v = (rating(trial) - rating(ci) + P.get("sp", 0.3) * (trial["skill_point"] - ci["skill_point"])
                 + 0.5 * (trial["vital"] - ci["vital"]) + 15 * (trial["motivation"] - ci["motivation"])
                 + P.get("hint_v", 8) * hint_gain(tips, tip_levels(trial)))
        if best_v is None or v > best_v:
            best, best_v = i, v
    engine.apply_choice(ci, event, best, source_card_id=card, full_state=st["fs"])
    return f"choice {best}/{n}"


def chapters(st: dict, P: dict, turn: int):
    """The trainee's own story chapters due on `turn`, paid as the server pays them: 50 trainees' real
    careers played 1211 of 1211 on these turns, about +32 stats a career (24 to 57 by trainee). And her fan or
    grade goal whose deadline was the turn before: 138 of 138 real ones were met and paid then."""
    from app import career_branches
    s, ci = G.s, st["ci"]
    if any(g[0] == turn - 1 and g[2] in (2, 3) for g in s._route_all_goals(tuple(ci["route_race_id_array"]))):
        pay(st, [{"type": k, "value": f"+{s._scale_race_reward(v, ci, st['fs'])}"}
                 for k, v in (("all_stats", s._GOAL_CLEAR_STATS), ("skill_points", s._GOAL_CLEAR_SP))])
    for story, due in career_branches.chapter_stories(ci["chara_id"]):
        # ponytail: a chapter that needs an earlier choice or race story is skipped (nothing here records those),
        # and one that changes the goal races pays without the change (boot() stops it)
        if due == turn and career_branches.gate_met(story, st["chapters"], {}):
            st["chapters"].add(story)
            event = G.engine.resolve(story, G.engine.event_title(story), ci["card_id"])
            if event and event.get("choices"):
                best_choice(st, P, {"choices": event["choices"]}, None)  # no support card's story: no card's or Byerley's bonus


def finish_of(r: dict | None, pid) -> int:
    """The trainee's place. The server answers None when a race broke; that must not count as a win."""
    if not r or not r.get("player_finish_order"):
        raise RuntimeError(f"race program {pid} could not be simulated (see the server log)")
    return r["player_finish_order"]


GOAL_RACES = 3  # runs of a goal race under strict goals, for the chance of losing it (one when the first is won)
FINAL_TRIES = 4  # a lost GM final is run again (alarm clocks); no recorded career needed more tries


def clocks(st: dict) -> int:
    """Alarm-clock retries of a lost goal race: career.json "clocks" (default 1; at most GOAL_RACES - 1).
    Real 103102 careers: 0 of 104 ended on a lost goal."""
    return min(GOAL_RACES - 1, int(st["cfg"].get("clocks", 1)))


def end_score(st: dict) -> int:
    """The rank score of the career if it ended here, with its SP spent."""
    trial = copy.deepcopy(st)
    buy_skills(trial, P_NOW, final=True)
    return rank_score(trial["ci"])


def rank_score(ci: dict) -> int:
    return rating(ci) + round(skill_points(ci["skill_array"], ci))


EVOLVE_RATE = 62 / 70  # real Grand Masters finishes (165): a trainee's own awakening gold evolved when she had it


@functools.lru_cache(maxsize=None)
def evolutions(card: int) -> dict:
    """{her own gold: the skill it evolves into at the finish screen}, awakening Lv5 (JP only)."""
    from app import master_data
    if not GM:
        return {}
    return {int(r["base"]): int(r["skill_id"]) for r in master_data.query(
        "SELECT a.skill_id AS base, d.skill_id FROM skill_upgrade_description d JOIN available_skill_set a "
        "ON a.available_skill_set_id=d.card_id AND a.need_rank=d.rank JOIN skill_data s ON s.id=a.skill_id "
        "WHERE d.card_id=? AND d.rank<=5 AND s.rarity=2", (card,))}


def skill_points(skills, ci: dict) -> float:
    """The game's skill part of the rank score, own golds at their expected value after evolution."""
    score, evo = G.rating.get_skill_score, evolutions(ci["card_id"])
    ids = [x["skill_id"] if isinstance(x, dict) else x for x in skills]
    return SKILL_RATIO * (score(skills, ci) + EVOLVE_RATE * sum(score([evo[i]], ci) - score([i], ci) for i in ids if i in evo))


def race_turn(st: dict, row: tuple, sim_races: bool) -> str:
    """A mandatory goal race: the real NPC field and race engine, then the goal check."""
    s = G.s
    ci = st["ci"]
    turn, _, _, need = row
    extra = (st.get("extra_races") or {}).get(turn)  # a race off her route as a real career ran it: (program, placing, goal?)
    race = {"program_id": extra[0], "race_instance_id": 0} if extra else s._race_for_turn(ci, turn, st["history"])
    if race is None:
        return "no race"
    st["race_buys"] = buy_skills(st, P_NOW, final=turn == LAST_RACE_TURN)
    pid = race["program_id"]
    finals = s._finals_round_for_program(pid)
    rank = 1
    if extra:
        rank = extra[1] or 1
    elif sim_races:
        ranks = []
        if GM and G.M.is_special_program(pid):
            need = 0  # losing the GM final ends nothing: it is paid less (gm_final_rewards)
        final = GM and G.M.is_special_program(pid)
        for k in range(FINAL_TRIES if final else GOAL_RACES if need and STRICT_GOALS else 1):
            stage(st, f"race{k}")
            ranks.append(finish_of(s._simulate_career_race(ci, 0, race["race_instance_id"], program_id=pid,
                                                           with_happy_meek=finals == 3), pid))
            if ranks[-1] == 1 if final else need and ranks[0] <= need and clocks(st):
                break  # a retry follows only a loss: see `out`
        rank = ranks[-1] if final else ranks[0]
        lost = sum(r > need for r in ranks) if need else 0
        if lost and STRICT_GOALS:
            # Expected value instead of one coin flip: the career goes on, its score weighted by the chance
            # that not every try (1 + the config's "clocks" retries) loses: the first try lost (0 or 1 here)
            # times the share of ways to pick the retries from the other runs that lose too. Unbiased, the
            # runs being independent. Without retries, the share of all runs lost.
            out = 1.0
            for j in range(min(1, clocks(st)), 1 + clocks(st)):
                out *= max(0, lost - j) / (len(ranks) - j)
            st["lost_score"] = st.get("lost_score", 0) + st.get("alive", 1.0) * out * end_score(st)
            st["alive"] = st.get("alive", 1.0) * (1 - out)
            if out < 1:
                rank = next((r for r in ranks if r <= need), need)
        stage(st, "reward")
    st["history"].append({"program_id": pid, "turn": turn, "result_rank": rank})
    st["races"].append((turn, race.get("story_name") or f"finals {finals}", rank, need))
    if GM:
        G.scen.on_race_result(st["fs"], ci, {"turn": turn, "program_id": pid}, rank)  # knowledge owed / final
        if G.M.is_special_program(pid):
            st["gm_won"] = rank == 1
            gm_final_rewards(st, rank == 1)
            return f"GM final: {rank}"
    if need and rank > need:
        st["failed_goal"] = st["failed_goal"] or (turn, race.get("story_name") or f"URA finals {finals}", rank, need)
        st["goals_lost"] = st.get("goals_lost", 0) + 1
        if STRICT_GOALS:
            return f"LOST goal: {rank} (needed top {need})"
        note = f"LOST goal: {rank} (needed top {need}) -- career continues"
    else:
        note = f"placed {rank}"
    if extra and not any(extra[2:]):  # not a goal: one random stat, SP, a chance of a hint, and energy
        st["fs"].setdefault(G.ev.UNLOCKED_NPCS_KEY, [[s._ETSUKO_TARGET, s._ETSUKO_CHARA]])  # in from the debut on
        # the first option: -15 energy for a win, what the two outcomes (-20 and -5) cost on average
        G.engine.apply_choice(ci, s._voluntary_race_event(st["fs"], ci, pid, rank)[1], 1, full_state=st["fs"])
        return note
    reward = s._race_reward_for(ci, pid, finals, rank, st["fs"] if GM else None)  # Darley's wisdom: +35%
    n = 5 if finals else s._GOAL_RACE_STAT_COUNT.get(s._race_grade_of(pid), s._GOAL_RACE_STAT_COUNT_DEFAULT)
    for k in random.sample(STATS, n):
        ci[k] = min(ci[f"max_{k}"], ci[k] + reward["stats"])
    ci["skill_point"] += reward.get("sp", 0)
    return note


# --- Grand Masters -------------------------------------------------------------

def pay(st: dict, effects: list) -> None:
    """Apply an event's effect lines through the server's event engine."""
    G.engine.apply_choice(st["ci"], {"choices": [{"effects": effects}]}, 1, full_state=st["fs"])


def gm_final_rewards(st: dict, won: bool) -> None:
    """The GM final's chain (producers.final_events): win line, after-race line, trainee ending."""
    s, P, ci, fs = G.s, G.prod, st["ci"], st["fs"]
    if won:
        pay(st, [{"type": "all_stats", "value": f"+{s._scale_race_reward(P.FINAL_WIN_BASE[0], ci, fs)}"},
                 {"type": "skill_points", "value": f"+{s._scale_race_reward(P.FINAL_WIN_BASE[1], ci, fs)}"}])
    stats, sp = P.FINAL_AFTER_WIN if won else P.FINAL_AFTER_LOSS
    pay(st, [{"type": "all_stats", "value": f"+{stats}"}, {"type": "skill_points", "value": f"+{sp}"}])
    pay(st, s.reporter_issue_effects(ci))  # the Twinkle Monthly issue
    if G.impl.link_card(ci):  # the goddess card's ending: every member's chain walked, or not
        st_, sp_ = P.CARD_ENDING_PAY[bool(s._pal_state(fs).get(str(G.M.LINK_CARD), {}).get("finale")) or st["ancestor"] >= 4]
        pay(st, [{"type": "all_stats", "value": f"+{st_}"}, {"type": "skill_points", "value": f"+{sp_}"}])
    if won:
        pay(st, [{"type": "all_stats", "value": "+5"}, {"type": "skill_points", "value": "+20"}])


def special_race(st: dict, turn: int, sim_races: bool) -> str:
    """A GM special race (T24 GUR / T48 WBC / T72 SWBC) after the turn's command."""
    s, impl, M, ci, fs = G.s, G.impl, G.M, st["ci"], st["fs"]
    sp = impl.announce(fs, ci, turn)
    pid, group = sp["program_id"], sp["group"]
    st["race_buys"] = buy_skills(st, P_NOW, final=False)
    style = s._player_running_style(fs, ci)
    rank = 1
    if sim_races:
        rank = finish_of(s._simulate_career_race(ci, 0, M.program_instance(pid), running_style=style,
                                                 program_id=pid), pid)
    won = rank == 1
    if group != 50001:  # WBC / SWBC count toward the GM final's category
        st["history"].append({"program_id": pid, "turn": turn, "result_rank": rank})
    impl.add_race_points(fs, won)
    pay(st, impl.reward_effects(fs, ci, group, won, style, turn))
    impl.state(fs)["done_races"].append(turn)
    name = {50001: "GUR", 50002: "WBC", 50003: "SWBC"}.get(group, str(group))
    st["sprace"].append((turn, name, rank))
    return f"special race {name} (program {pid}): {rank}"


def gm_upkeep(st: dict, sim_races: bool) -> list:
    """What the GM event calendar resolves after a turn: knowledge fragments owed, the
    goddess card's training fragment, facility level-ups, special races, the T77 legacy."""
    impl, M, ci, fs = G.impl, G.M, st["ci"], st["fs"]
    vs, turn, notes = impl.state(fs), ci["turn"], []
    for due in vs["due"]:
        impl.add_fragment(fs, int(due["spirit_id"]), int(due["count"]))
    vs["due"] = []
    if int(vs.get("card003_due") or 0) == turn:
        vs["card003_due"] = 0
        ev = G.prod.card_training_event(fs, ci, turn)
        i = M.GODDESSES.index(target_goddess(vs, turn))  # as MQA picks
        pay(st, [e for e in ev.choices[i].effects if not e["type"].startswith("venus_")])
        impl.add_fragment(fs, M.spirit_id(M.GODDESSES[i], random.randint(1, 6)), 1)
        if ev.payload.get("variant") == "c":
            G.s._grant_pure_passion(fs, ci, M.LINK_CARD, turn + 1)  # resolved on the arrived turn
            for cond in (G.cond.NIGHT_OWL, G.cond.SLACKER):
                G.cond.remove(ci, cond)
    link_card_upkeep(st)
    god = vs.get("godolphin") or {}
    if int(god.get("turn") or 0) == turn:  # Godolphin's wisdom: every card on the facility pays its hint
        ev = G.prod.godolphin_event(fs, ci, int(god["command_id"]), god.get("partners") or (), turn)
        if ev:
            pay(st, ev.choices[0].effects)
    vs["godolphin"] = {}
    if turn in M.sprace_turns() and turn not in vs["done_races"]:
        notes.append(special_race(st, turn, sim_races))
    for cmd, lv in impl.owed_levels(fs):
        impl.raise_facility(fs, ci, cmd, lv)
        notes.append(f"{LABEL[cmd]} facility -> Lv{lv}")
    if turn == 77:  # 400005105: one goddess's legacy; the highest-level one pays stats at Lv4+
        g_index, g = max(enumerate(M.GODDESSES, 1), key=lambda x: impl.level(vs, x[1]))
        lv = impl.level(vs, g)
        pay(st, G.prod.legacy_effects(vs, 2 * g_index - 1 if lv >= 4 else 2 * g_index))
        notes.append(f"legacy: goddess {g} (Lv{lv})")
    return notes


def target_goddess(vs: dict, turn: int) -> int:
    """Whose wisdom to build next (MQA's grandmasters.target_goddess): Godolphin to Lv3 in junior year, then
    the goddess furthest below the year's level; Darley first in the 8 turns before the year's race."""
    D, GO, B = G.M.GODDESSES
    held = G.impl.slot(vs, G.M.WISDOM_SLOT)
    lv = {g: G.impl.level(vs, g) + bool(held and held[0] == g) for g in (D, GO, B)}
    year = min(4, (turn - 1) // 24 + 1)
    if year == 4:
        low = [g for g in (B, GO, D) if lv[g] < 3]
        return min(low, key=lv.get) if low else D
    goal = {1: {D: 1, GO: 3, B: 1}}.get(year) or {g: year for g in lv}
    need = {g: goal[g] - lv[g] for g in lv}
    if year == 1 and need[GO] > 0:
        return GO
    red = year * 24 - turn <= 8
    if max(need.values()) <= 0 or (red and need[D] > 0 and not (held and held[0] == D)):
        return D
    return max((D, GO, B) if red else (GO, D, B) if year == 1 else (B, GO, D), key=need.get)


def steer_value(vs: dict, turn: int, spirit: int, count: int) -> float:
    """How much a fragment does for the wanted wisdom, 0..1+: slots 1 and 5 name its two candidates, the
    other slots only settle which of the two wins."""
    if G.M.goddess_of(spirit) != target_goddess(vs, turn):
        return 0.0
    n = G.impl.fragments_held(vs)
    first, fifth = (G.M.goddess_of(x[0]) if x else 0 for x in (G.impl.slot(vs, 1), G.impl.slot(vs, 5)))
    rest = 0.0 if first and first == fifth else 0.25
    return sum(1.0 if k in (1, 5) else rest for k in range(n + 1, min(8, n + count) + 1))


def wisdom_check(st: dict, P: dict, race: bool = False):
    """A ready wisdom: use it now or hold it? Returns (options for the turn, note)."""
    global FS_NOW
    impl, ci = G.impl, st["ci"]
    G.scen.settle(st["fs"], ci)  # as options() does, before asking whether one is ready
    vs = impl.state(st["fs"])
    first, now = "wisdom_since" not in st, race or P.get("random") or P.get("wisdom") == "asap"
    if impl.wisdom_ready(vs) and now and (P.get("random") or not first or impl.slot(vs, G.M.WISDOM_SLOT)[0] != G.M.BYERLEY):
        opts = []  # used whatever the board shows, and the board after it is the one to play: don't build two
        st.get("salt") or random.getrandbits(30)
    else:
        opts = options(st)
    if not impl.wisdom_ready(vs):
        return opts, None
    st.setdefault("wisdom_since", ci["turn"])
    if first and not P.get("random") and impl.slot(vs, G.M.WISDOM_SLOT)[0] == G.M.BYERLEY and (
            race or choose(ci, opts, {**P, "prev_mood": st.get("prev_mood", 0)})["command_type"] != 1):
        return opts, None  # Byerley's effect needs a training: wait one turn for it, as MQA does
    use = now or ci["turn"] - st["wisdom_since"] >= P["wisdom_hold"]
    if not use:  # try it on a copy: does the wisdom's one-turn effect make this turn better?
        held, trial = turn_value(ci, opts, P), copy.deepcopy(st)
        impl.use_wisdom(trial["fs"], trial["ci"], ci["turn"])
        use = turn_value(trial["ci"], options(trial), P) - held >= P["wisdom_min"]
        FS_NOW = st["fs"]  # options(trial) left the copy's
    if not use:
        return opts, None
    g = impl.use_wisdom(st["fs"], ci, ci["turn"])
    st.pop("wisdom_since")
    st["wisdom_log"].append((ci["turn"], g))
    return options(st), f"wisdom: goddess {g} -> levels {dict(vs['levels'])}"


def turn_value(ci: dict, opts: list, P: dict) -> float:
    pick = choose(ci, opts, P)
    if P["objective"] == "value":  # the energy and mood a wisdom of Darley's gives at once count too
        return state_value(ci, P) + value(ci, pick, P)
    return value(ci, pick, P) if pick["command_type"] == 1 else 0.0


def inspiration(st: dict):
    """Turn 31/55 arrival: the lineage's sparks roll (_roll_inspiration) and pay (_apply_inspiration)."""
    s, ci = G.s, st["ci"]
    if ci["turn"] not in s._INSPIRATION_EVENTS or not st["start"]:
        return None
    roll = s._roll_inspiration(ci, 0, st["start"], ci["turn"])
    if not roll:
        return None
    s._apply_inspiration(ci, roll, st["fs"])
    n = sum(1 for f in roll["factors"] for x in f["factor_info_array"] if x["factor_id"] // 100 > 5)  # non-blue: blues nearly always fire
    st["sparks"] += n
    eff = ", ".join(f"{e['type']} {e.get('skill_id', '')}+{e['value']}".replace(" +", "+") for e in roll["effects"])
    return (f"inspiration: {n} sparks{' (gold)' if roll['gold'] else ''}: {eff or 'nothing'}"
            + (f"; aptitude {roll['aptitudes']}" if roll["aptitudes"] else "")
            + (f"; caps {roll['caps']}" if roll["caps"] else ""))


# --- skills --------------------------------------------------------------------

def roll_marks(st: dict, cid: int) -> None:
    """The '!' marks of one facility, if options() left them for LATER. The career's seeds give them and the screen
    has shown them: whatever gives the career another future (a rollout) rolls them first."""
    ci = st["ci"]
    cmd = next(c for c in st["cd"]["home_info"]["command_info_array"] if c["command_id"] == cid)
    if cmd["tips_event_partner_array"] is LATER:
        partners = cmd["training_partner_array"]
        hinting = G.hinting(ci, ci["turn"], partners)
        cmd["tips_event_partner_array"] = G.scen.hint_partners(
            st["fs"], ci, G.s._CAMP_BASE_BY_ID.get(cid, cid), partners, hinting) if GM else hinting


def training_hints(st: dict, cid: int) -> None:
    """The support cards' '!' hints on the facility just trained (_build_hint_reveals)."""
    s, ci, fs = G.s, st["ci"], st["fs"]
    roll_marks(st, cid)
    reveals = s._build_hint_reveals(ci, fs[s.STATE_KEY], cid, ci["turn"])
    if GM:
        reveals = G.scen.hint_reveals(fs, ci, cid, reveals)
    for _entry, effects in reveals:
        pay(st, effects)
        st["hints"] += 1


@functools.lru_cache(maxsize=None)
def skill_row(sid: int):
    from app import master_data
    r = master_data.query_one("SELECT s.*, n.need_skill_point FROM skill_data s JOIN single_mode_skill_need_point n "
                              "ON n.id = s.id WHERE s.id=?", (sid,))
    return dict(r) if r else None


@functools.lru_cache(maxsize=None)
def tip_skills(group: int, rarity: int) -> tuple:
    """The buyable skills a hint (group, rarity) discounts: o and its double-o, or the gold."""
    from app import master_data
    return tuple(int(r["id"]) for r in master_data.query(
        "SELECT s.id FROM skill_data s JOIN single_mode_skill_need_point n ON n.id = s.id "
        "WHERE s.group_id=? AND s.rarity=? AND s.group_rate > 0", (group, rarity)))


@functools.lru_cache(maxsize=None)
def awakening_skills(card: int, level: int) -> tuple:
    from app import master_data
    return tuple(int(r["skill_id"]) for r in master_data.query(
        "SELECT skill_id FROM available_skill_set WHERE available_skill_set_id=? AND need_rank<=?", (card, level)))


@functools.lru_cache(maxsize=None)
def skill_name(sid: int) -> str:
    from app import master_data
    r = master_data.query_one("SELECT text FROM text_data WHERE category=47 AND [index]=?", (sid,))
    return r["text"] if r else str(sid)


def tier(r: dict) -> tuple:
    return (r["rarity"], r["group_rate"])


SPEED_TYPES, ACCEL, HEAL, STAT_TYPES = {21, 22, 27}, 31, 9, {1, 2, 3, 4, 5, 32}
APT = {"distance_type": ("proper_distance_short", "proper_distance_mile", "proper_distance_middle",
                         "proper_distance_long"),
       "ground_type": ("proper_ground_turf", "proper_ground_dirt")}


MISSES: set = set()  # shop skills with no measurement in this process (heuristic used)


def skill_worth(ci: dict, sid: int, style: int, P: dict) -> float:
    """A skill's worth in stat-point equivalents: measured in the race engine when the
    table has it, else the effect-size heuristic."""
    if P.get("skill_value") == "rank":  # MQA's end-of-career buying: rank points only (shop() adds them)
        return 0.0
    if P.get("skill_value", "measured") == "measured":
        table = measured_table()
        if sid in table:
            return table[sid]
        if table:  # the heuristic's scale is far more generous: don't rank the two against each other
            MISSES.add(sid)
            return 0.0
    return skill_guess(ci, sid, style, P)


def skill_guess(ci: dict, sid: int, style: int, P: dict) -> float:
    """A skill's worth in stat points from its effect size. ponytail: rough; the measured
    table (measure_skills) replaces it for every skill the career can be offered."""
    return _skill_guess(sid, style, ci["stamina"] < P.get("targets", BASE["targets"])["stamina"],
                        tuple(tuple(int(ci.get(f) or 0) >= 6 for f in fs) for fs in APT.values()))


@functools.lru_cache(maxsize=None)
def _skill_guess(sid: int, style: int, short: bool, apt: tuple) -> float:
    r = skill_row(sid)
    if not r:
        return 0.0
    cond = f"{r['precondition_1'] or ''}&{r['condition_1'] or ''}"
    for key, wanted in (("running_style", {style}),
                        *((k, {i + 1 for i, ok in enumerate(oks) if ok}) for k, oks in zip(APT, apt))):
        named = {int(v) for v in re.findall(rf"{key}==(\d)", cond)}
        if named and not named & wanted:
            return 0.0  # only fires for another style / distance / ground (B aptitude or better counts)
    secs = max(0, r["float_ability_time_1"]) / 10000
    v = 0.0
    for j in (1, 2, 3):
        a, x = r[f"ability_type_1_{j}"], r[f"float_ability_value_1_{j}"] / 10000
        if not a or x <= 0 or r[f"target_type_1_{j}"] != 1:
            continue  # debuffs on others and no-ops score nothing
        if a in SPEED_TYPES:
            v += 110 * x * secs   # white 0.15 x 2.4s ~ 40, gold 0.35 x 2.4s ~ 92
        elif a == ACCEL:
            v += 70 * x * secs
        elif a == HEAL:
            v += 1000 * x * (2 if short else 1)  # 3.5% ~ 35, doubled while stamina is under target
        elif a in STAT_TYPES:
            v += 0.5 * x          # conditional greens (season, weather, track direction)
    return v


@functools.lru_cache(maxsize=None)
def skill_cost(sid: int, hint: int, conds: tuple) -> int:
    """The server's price of a skill at a hint level, under the trainee's conditions."""
    r = skill_row(sid)
    return G.s._skill_purchase_cost(sid, {(r["group_id"], r["rarity"]): hint}, conds)


@functools.lru_cache(maxsize=None)
def _rank_points(skills: tuple, fit: tuple) -> float:
    return skill_points(skills, dict(fit))


@functools.lru_cache(maxsize=None)
def _tiers_below(sid: int, hint1: int, hint2: int, conds: tuple, have: tuple) -> int:
    """SP for the tiers of sid's group above `have` (the best one owned) and below sid: a double-o or gold
    comes with every tier below it not owned yet (real: Crescent Gale = 150 + 130 + 140). hint1 / hint2 are
    the hint levels of the group's o / oo tiers, which set their price."""
    r = skill_row(sid)
    group = r["group_id"]
    return sum(skill_cost(x, (hint1, hint2)[skill_row(x)["rarity"] - 1], conds)
               for x in {*tip_skills(group, 1), *tip_skills(group, 2)} if have < tier(skill_row(x)) < tier(r))


def shop(ci: dict, P: dict, style: int) -> list:
    """[(skill_id, total SP cost, marginal worth, [skills it replaces])] on sale now."""
    owned = {x["skill_id"] for x in ci.get("skill_array") or ()}
    tips = {(t["group_id"], t["rarity"]): t.get("level", 0) for t in ci.get("skill_tips_array") or ()}
    ids = {sid for (g, rar) in tips for sid in tip_skills(g, rar)}
    ids |= set(awakening_skills(ci["card_id"], min(int(P.get("awakening", 5)), ci["talent_level"])))
    if not P.get("own_golds", 1):
        ids -= set(evolutions(ci["card_id"]))
    conds = tuple(ci.get("chara_effect_id_array") or ())
    cost_of = lambda r: skill_cost(r["id"], tips.get((r["group_id"], r["rarity"]), 0), conds)  # noqa: E731
    fit = tuple([(k, ci.get(k)) for k in ("card_id", "rarity", *G.rating._APTITUDE_TAGS.values())])  # all a skill's points read
    out, mine = [], {}
    for x in owned:
        mine.setdefault((skill_row(x) or {}).get("group_id"), []).append(x)
    for sid in ids - owned:
        r = skill_row(sid)
        if not r or r["group_rate"] <= 0:
            continue
        group = mine.get(r["group_id"], [])
        if any(tier(skill_row(x)) >= tier(r) for x in group):
            continue  # already own this or better
        have = max((tier(skill_row(x)) for x in group), default=(0, 0))
        cost = cost_of(r) + _tiers_below(sid, tips.get((r["group_id"], 1), 0), tips.get((r["group_id"], 2), 0), conds, have)
        worth = skill_worth(ci, sid, style, P) - max((skill_worth(ci, x, style, P) for x in group), default=0)
        # its rank-score points (the game's count: SKILL_RATIO x grade_value), in stat-point equivalents
        worth += P.get("rank_w", 0) * (_rank_points((sid,), fit) - _rank_points(tuple(group), fit))
        out.append((sid, cost, worth, group))
    return out


def buy_skills(st: dict, P: dict, final: bool) -> list:
    """Spend SP before a race: best worth-per-SP first; before the last race spend it all."""
    mode = P.get("skills", "races")
    if mode == "none" or (mode == "final" and not final):
        return []
    ci = st["ci"]
    style = G.s._player_running_style(st["fs"], ci)
    bought = []
    while True:
        ok = [(w / c, sid, c, grp) for sid, c, w, grp in shop(ci, P, style)
              if w > 0 and 0 < c <= ci["skill_point"] and (final or w / c >= P.get("skill_eff", 0.25))]
        if not ok:
            return bought
        _, sid, c, grp = max(ok)
        ci["skill_point"] -= c
        st["sp_spent"] += c
        ci["skill_array"] = [x for x in ci["skill_array"] if x["skill_id"] not in grp] + [{"skill_id": sid, "level": 1}]
        st["bought"].append((ci["turn"], sid))
        bought.append(f"{skill_name(sid)} ({c} SP)")


def buy_speed_skills(st: dict, P: dict) -> None:
    """MQA with card 30134 in the deck (training +4% per speed skill owned, up to 5): the cheapest speed
    skills first, all five by about T30 (126 real careers: 4.1 at T24, 5.0 at T36)."""
    ci = st["ci"]
    if ci["turn"] > 36 or 30134 not in _pos_to_sid(ci).values():
        return
    speed = lambda sid: 1 in G.tf.skill_categories(sid)  # noqa: E731
    if sum(speed(x["skill_id"]) for x in ci["skill_array"]) >= 5:
        return
    offers = [(c, sid, grp) for sid, c, w, grp in shop(ci, P, G.s._player_running_style(st["fs"], ci))
              if speed(sid) and not grp and c <= ci["skill_point"]]
    if offers:
        c, sid, _ = min(offers)
        ci["skill_point"] -= c
        st["sp_spent"] += c
        ci["skill_array"] = ci["skill_array"] + [{"skill_id": sid, "level": 1}]
        st["bought"].append((ci["turn"], sid))


# --- measured skill values -------------------------------------------------------

def reference_programs(cfg: dict) -> list:
    """The career's final race + its last 3 other distinct goal races, resolved in turn
    order so group races (URA finals, the GM final) pick their category from the route."""
    s = G.s
    ci = new_career(cfg)["ci"]
    history = []
    for row in s._route_goal_rows(tuple(ci["route_race_id_array"])):
        race = s._race_for_turn(ci, row[0], history)
        if race:
            history.append({"program_id": race["program_id"], "turn": row[0], "result_rank": 1})
    pids = [h["program_id"] for h in history]
    others = []
    for pid in reversed(pids[:-1]):
        if pid != pids[-1] and pid not in others:
            others.append(pid)
    return pids[-1:] + others[:3]


def reference_horse(cfg: dict) -> dict:
    """The trainee (inheritance applied) at the policy's target stats, mood good, unique skill only."""
    ci = new_career(cfg)["ci"]
    targets = {**BASE["targets"], **((cfg.get("policy") or {}).get("targets") or {})}
    for k in STATS:
        ci[k] = min(ci[f"max_{k}"], int(targets[k]))
    ci["motivation"] = 4
    return ci


def race_time(ci: dict, pid: int, seed: int) -> float:
    """The trainee's RAW finish time in one race, the field and engine seeded by `seed`
    (common random numbers across variants); the career's own random stream is untouched."""
    from app.simulation import race_exact_engine, race_simulator
    s = G.s
    info = s._race_info_for_program(pid) or {}
    instance = info.get("race_instance_id") or (G.M.program_instance(pid) if GM else 0)
    keep, display, adapt = random.getstate(), race_simulator._display_times, race_exact_engine.adapt_result
    # no clamp to the course's shown range, in either engine
    race_simulator._display_times = lambda raw, cs, sd: [x * 1.18 for x in raw]

    def unclamped(*a):
        r = adapt(*a)
        for h in r["results"]:
            h["finishTimeDisplay"] = h["finishTimeRaw"] * 1.18
        return r
    race_exact_engine.adapt_result = unclamped
    random.seed(seed)
    try:
        # start_time seeds the field and the weather: vary them with the seed, reproducibly
        r = s._simulate_career_race({**ci, "start_time": f"ref{seed}"}, 0, instance, program_id=pid)
    finally:
        race_simulator._display_times, race_exact_engine.adapt_result = display, adapt
        random.setstate(keep)
    return (r or {}).get("player_finish_time", 0) / 10000


def measure_job(job) -> float:
    ref, pid, seed, variant = job
    boot()
    ci = copy.deepcopy(ref)
    if isinstance(variant, str):  # "stamina+50": a stat probe
        stat, plus = variant.split("+")
        ci[stat] += int(plus)
    elif variant:
        ci["skill_array"] = ci["skill_array"] + [{"skill_id": variant, "level": 1}]
    return race_time(ci, pid, seed)


def spark_skills(cfg: dict) -> set:
    """Skills the parents' green / white sparks can hint."""
    from app import master_data
    fids = [f["factor_id"] for m in lineage(cfg).values()
            for f in [*m["factor_info_array"], *(x for g in m["succession_chara_array"] for x in g["factor_info_array"])]]
    out = set()
    for fid in fids:
        r = master_data.query_one(
            "SELECT e.value_1 FROM succession_factor f JOIN succession_factor_effect e ON e.factor_group_id = "
            "f.factor_group_id AND e.target_type = 41 WHERE f.factor_id=? AND f.factor_type IN (3, 4)", (fid,))
        if r and r["value_1"]:
            out.add(int(r["value_1"]))
    return out


def skill_universe(cfg: dict, ci: dict, style: int) -> list:
    """Every buyable skill this career can be offered: awakening skills, the deck's hint pools
    and support events, the starting hints, the parents' sparks, GM's legacy / race hints."""
    ev = G.engine
    found = set(awakening_skills(ci["card_id"], int((cfg.get("policy") or {}).get("awakening", BASE["awakening"]))))

    def walk(x):
        if isinstance(x, dict):
            if isinstance(x.get("skill_id"), int):
                found.add(x["skill_id"])
            for v in x.values():
                walk(v)
        elif isinstance(x, (list, tuple)):
            for v in x:
                walk(v)
    for c in ci["support_card_array"]:
        sid = c["support_card_id"]
        found.update(int(g[1]) for g in ev.card_hint_groups(sid) if g[0] == "skill")
        walk(ev.support_events(sid))
    for tip in ci.get("skill_tips_array") or ():
        found.update(tip_skills(tip["group_id"], tip["rarity"]))
    found |= spark_skills(cfg)
    if GM:
        found.update(x for pair in G.prod.LEGACY_SKILLS.values() for x in pair)
        found.update((G.prod.FINAL_GOLD, G.prod.CUP_GOLD))
        found.update(G.impl.style_hints(ci, style, 999, random.Random(0)))
    out = set()
    for sid in found:
        r = skill_row(sid)
        if r:
            out.update(tip_skills(r["group_id"], r["rarity"]))
    return sorted(x for x in out if (skill_row(x) or {}).get("group_rate", 0) > 0)


@functools.lru_cache(maxsize=1)
def measured_table() -> dict:
    path = os.environ.get("UMA_SIM_SKILL_TABLE")
    if not path or not Path(path).exists():
        return {}
    return {int(k): v for k, v in json.loads(Path(path).read_text(encoding="utf-8"))["values"].items()}


def code_key() -> str:
    """Changes with the simulator, the learned player's table, the server's career code or the race engine: cached
    results die with it."""
    files = [Path(__file__), VALUE_FILE, *sorted((SERVER / "app").rglob("*.py")), *sorted(SERVER.glob("race_exact_rs/target/release/race_exact_rs*"))]
    return hashlib.sha1("".join(f"{f.name}{f.stat().st_size}{f.stat().st_mtime_ns}" for f in files if f.is_file()).encode()).hexdigest()[:10]


def measure_skills(cfg: dict, races: int, workers: int) -> None:
    """Measure every skill the career can be offered in the real race engine (cached), and
    point skill_worth -- in this process and the workers -- at the table."""
    ref = reference_horse(cfg)
    programs = reference_programs(cfg)
    style = G.s._player_running_style({}, ref)
    key = json.dumps([os.environ.get("UMA_REGION", "global"), cfg["trainee"], cfg.get("stars", 3), cfg["deck"],
                      cfg.get("parents"), (cfg.get("policy") or {}).get("awakening", BASE["awakening"]),
                      programs, [ref[k] for k in STATS], races, "probes-v4", code_key()], sort_keys=True)
    path = Path(os.environ["UMA_DATA_ROOT"]) / f"skill_values_{hashlib.sha1(key.encode()).hexdigest()[:12]}.json"
    if path.exists():
        data = json.loads(path.read_text(encoding="utf-8"))
        print(f"Skill values: cached ({len(data['values'])} skills, {path.name})")
    else:
        skills = skill_universe(cfg, ref, style)
        probes = ["speed+50", "stamina+50", "power+50"]
        variants = [None, *probes, *skills]
        cells = [(pid, 1000 + k) for pid in programs for k in range(races)]
        print(f"Measuring {len(skills)} skills on programs {programs} x {races} seeds "
              f"({len(variants) * len(cells)} races) on {workers} workers...")
        t0 = time.time()
        with ProcessPoolExecutor(workers, initializer=boot) as ex:
            times = list(ex.map(measure_job, [(ref, pid, seed, v) for v in variants for pid, seed in cells],
                                chunksize=4))
        n = len(cells)
        col = lambda i: times[i * n:(i + 1) * n]  # noqa: E731
        base = col(0)
        # seconds one point of each stat gains on these races; a skill is priced in the best one
        rates = {pr.split("+")[0]: statistics.mean(b - x for b, x in zip(base, col(1 + j))) / 50
                 for j, pr in enumerate(probes)}
        rate = max(1e-4, *rates.values())  # floored so noise can't flip or explode the scale
        values = {sid: statistics.mean(b - w for b, w in zip(base, col(1 + len(probes) + i))) / rate
                  for i, sid in enumerate(skills)}
        data = {"values": values, "programs": programs, "stat_rates_ms": {k: v * 1000 for k, v in rates.items()},
                "seconds": round(time.time() - t0)}
        path.write_text(json.dumps(data), encoding="utf-8")
        print(f"Measured in {data['seconds']} s; one stat point gains (ms per race): "
              + ", ".join(f"{k} {v:.2f}" for k, v in data["stat_rates_ms"].items()) + f"; cached as {path.name}")
    os.environ["UMA_SIM_SKILL_TABLE"] = str(path)  # inherited by the career workers
    measured_table.cache_clear()
    top = sorted(((v, int(k)) for k, v in data["values"].items()), reverse=True)[:12]
    print("Reference races: " + ", ".join(
        str((G.s._race_info_for_program(pid) or {}).get("story_name") or pid) for pid in data["programs"]))
    print("Top measured skills (worth in stat points | base SP):")
    for v, sid in top:
        print(f"  {skill_name(sid):<36}{v:>7.1f}{(skill_row(sid) or {}).get('need_skill_point', 0):>6}")
    print()


# --- decisions ---------------------------------------------------------------

def value(ci: dict, cmd: dict, P: dict) -> float:
    """Expected worth of a training option, in rating points."""
    if P["objective"] == "value":
        return option_value(ci, cmd, P)
    g = gains_of(cmd)
    if P["objective"] == "rating":
        v = _rating(tuple([min(ci["max_" + k], ci[k] + g.get(k, 0)) for k in STATS])) - rating(ci)
    else:
        v = 0.0
        for k in STATS:
            room = max(0, P["targets"][k] - ci[k])
            gain = g.get(k, 0)
            v += P["weights"][k] * (min(gain, room) + 0.25 * max(0, gain - room))
    if P.get("pre_sta") and (room := P["pre_sta"] * max((m for t, m in STA_GOALS if t >= ci["turn"]), default=0)
                             - ci["stamina"]) > 0:
        v += P.get("pre_sta_w", 2) * min(g.get("stamina", 0), room)
    v += P["sp"] * g["sp"]
    if ci["turn"] <= P["bond_until"]:
        sids = _pos_to_sid(ci)
        v += P["bond"] * sum([min(7, 80 - b) / 7 for p in cmd["training_partner_array"]
                              if p in sids and (b := G.s._bond_of(ci, p)) < 80])
    if GM and (P.get("frag") or P.get("frag_g") or P.get("steer")):
        v += frag_value(cmd, P)
    p = cmd["failure_rate"] / 100
    return (1 - p) * v - p * P["fail_cost"]


def frag_value(cmd: dict, P: dict) -> float:
    """frag per knowledge fragment the training offers (x2 when doubled), plus frag_g[goddess id]."""
    base = G.s._CAMP_BASE_BY_ID.get(cmd["command_id"], cmd["command_id"])
    for r in OFFERS:
        if r[0] == 1 and r[1] == base:
            return (1 + r[3]) * (P.get("frag", 0) + (P.get("frag_g") or {}).get(str(G.M.goddess_of(r[2])), 0)) \
                + P.get("steer", 0) * STEER.get(base, 0.0)
    return 0.0


# --- the learned player ("objective": "value") -------------------------------------------------
# An option is scored by the change it is expected to make to a learned value of the state: weight x feature,
# summed over VNAMES. The weights (tools/gm_value.json) were fitted by regressing the final rank score of
# simulated careers (21 real decks, every trainee) on the state at the start of each turn. The fit's weights
# drift over the career, but one round number each for all 78 turns plays as well (+80 +- 77, 408 pairs): the
# file is that table, short enough for a bot to follow. In rank points: SP 2.2 each; energy 6.5 a point below
# 50, 4 below 75, 2 above; a mood level 170; a bond point 4 up to the rainbow (80), the goddess card's 6 up to
# 100; a fragment 22, but the one that completes the eight -58 (a held wisdom blocks new offers); a facility
# level point 5/3/4/5/10 (Speed..Wit) until Lv5; a hint level 11; a goddess outing 40 for using one up. A stat
# point is worth .7/.7/.7/1/.8 of the rank-score slope at the stat the trainee is PROJECTED to end at (now +
# the stat's pace x turns left, at half, full and 1.5x pace, capped): early points of a stat that hits its cap
# anyway are worth little, late points of a high stat a lot. ponytail: one table for every trainee and deck.
# Those careers were played without races, so the weights know nothing of goal races: goal_risk() adds what a
# training does for the chance of surviving the long ones (it replaces pre_sta for this player).
VALUE_FILE = Path(__file__).with_name("gm_value.json")
VNAMES = ("spd", "sta", "pow", "gut", "wit", "sp", "e50", "e75", "e100", "mood", "mood5", "bond", "lbond", "anc",
          "frag", "ready", "lpS", "lpT", "lpP", "lpG", "lpW", "hint", "lost")
FACILITIES = (101, 105, 102, 103, 106)


@functools.lru_cache(maxsize=1)
def value_file() -> dict:
    return json.loads(VALUE_FILE.read_text(encoding="utf-8"))


@functools.lru_cache(maxsize=None)
def value_coef(turn: int) -> tuple:
    """(weight per VNAMES feature, pace per stat) at this turn: a row is one number, or linear between the knots."""
    d = value_file()
    k = d["knots"]
    t = min(max(turn, k[0]), k[-1])
    i = min(max(j for j in range(len(k)) if k[j] <= t), len(k) - 2)
    f = (t - k[i]) / (k[i + 1] - k[i])
    at = lambda w: w[i] * (1 - f) + w[i + 1] * f if isinstance(w, list) else w  # noqa: E731
    return tuple(at(d["W"][n]) for n in VNAMES), tuple(d["pace"])


def stat_value(pace: float, stat: int, cap: int, turn: int) -> float:
    """Rank score the stat is projected to end at: now + pace x turns left, at half, full and 1.5x pace, capped."""
    fut = pace * (78 - turn)
    return sum(G.rating.get_stat_score(min(cap, int(stat + fut * x))) for x in (.5, 1, 1.5)) / 3


def option_delta(ci: dict, cmd: dict, pace: tuple) -> list:
    """The option's expected change of every VNAMES feature (a training's weighted by its chance of success)."""
    s, t, cid = G.s, ci["turn"], cmd["command_id"]
    e, m, mv = ci["vital"], ci["motivation"], ci["max_vital"]
    d = [0.0] * len(VNAMES)

    def energy(x, w=1.0):
        if t >= 77:  # the last command: energy has no further use
            return
        a = max(0, min(mv, e + x))
        d[6] += w * (min(a, 50) - min(e, 50))
        d[7] += w * (min(a, 75) - min(e, 75))
        d[8] += w * (a - e)

    def mood(x, w=1.0):
        a = max(1, min(5, m + x))
        d[9] += w * (a - m)
        d[10] += w * ((a == 5) - (m == 5))

    def stats(gains, w=1.0):
        for i, (k, x) in enumerate(zip(STATS, gains)):
            if x:
                cap = ci[f"max_{k}"]
                d[i] += w * (stat_value(pace[i], min(cap, ci[k] + x), cap, t + 1) - stat_value(pace[i], ci[k], cap, t + 1))
    vs = G.impl.state(FS_NOW)
    held, ready = G.impl.fragments_held(vs), G.impl.wisdom_ready(vs)
    base, ct = s._CAMP_BASE_BY_ID.get(cid, cid), cmd["command_type"]
    offer = next((r for r in OFFERS if (r[1] == base if r[0] == 1 else r[0] == ct)), None)
    count = 0 if ready or not offer else 1 + offer[3]
    q = 1 - cmd["failure_rate"] / 100 if ct == 1 else 1.0
    if count:
        d[14] += q * (min(8, held + count) - held)
        d[15] += q * (held < 8 <= held + count)
    if ct == 1:
        g = gains_of(cmd)
        stats([g.get(k, 0) for k in STATS], q)
        d[5] += q * g["sp"]
        energy(g["energy"], q)
        sids = _pos_to_sid(ci)
        for p in cmd["training_partner_array"]:
            if p in sids:
                b, gain = s._bond_of(ci, p), G.cond.bond_gain(ci, s.training_bond_gain(sids[p]))
                if sids[p] == 30137:
                    d[12] += q * (min(100, b + gain) - b)
                else:
                    d[11] += q * max(0, min(80, b + gain) - b)
        d[21] += q * len(cmd.get("tips_event_partner_array") or ())
        if base == cid and G.impl.facility_level(FS_NOW, base) < 5:  # camp trainings don't level facilities
            d[16 + FACILITIES.index(base)] += q * (5 + 3 * count)
        if base != 106:  # a failed training: mood -1 (a failed Wit training only costs the turn)
            mood(-1, 1 - q)
    elif cid == 701:  # _roll_rest_outcome's tiers
        energy(70, .247)
        energy(50, .605)
        energy(30, .148)
    elif cid == 304:
        energy(40)
        mood(1)
    elif cid == 301:  # _apply_recreation's outings
        mood(2, .35)
        mood(1, .65)
        energy(10, .5)
        energy(20, .1)
        energy(30, .05)
    elif cid == 801:
        energy(20)
    elif cid == 390:
        entry = s._pal_card_entry(FS_NOW, G.M.LINK_CARD)
        sid = G.pal.outing_story(G.M.LINK_CARD, cmd["partner"], s._member_step(entry, cmd["partner"]))
        *pay5, en, sp, hints = ANCESTOR_PAY.get(sid - G.pal.story_base(G.M.LINK_CARD), (0,) * 7 + ((),))
        stats(pay5)
        d[5] += sp
        energy(en)
        mood(2)
        d[13] = 1
        d[12] += 5
        d[21] += len(hints)
    return d


@functools.lru_cache(maxsize=None)
def year_coef(turn: int) -> tuple:
    """value_coef, each weight times the file's "year" factor (junior, classic, senior) for a choice made the turn
    before. The factors were tuned over 250,000 careers on 28 Dec 2026 (tools/out/run500k): +534 +/- 22 rank-score
    points on 25 real decks."""
    c, pace = value_coef(turn)
    y = min(2, max(0, turn - 2) // 24)
    f = value_file().get("year") or {}
    return tuple(w * f[n][y] if n in f else w for w, n in zip(c, VNAMES)), pace


def weights(turn: int, P: dict) -> tuple:
    """year_coef at the turn, each weight scaled by the policy's value_mul (if any)."""
    c, pace = year_coef(turn)
    mul = P.get("value_mul")
    return (tuple(w * mul.get(n, 1) for w, n in zip(c, VNAMES)) if mul else c), pace


def goal_risk(ci: dict, gains: dict, P: dict) -> float:
    """Rank score expected to be lost at the long goal races still to come, were `gains` added to the stats now.
    One run of such a race is lost with a chance that is logistic in the stamina, power and guts she has at
    the race (the value file's "risk": a row per distance from 2400 m, fitted on 11,600 simulated goal races
    of the learning decks and checked on two unseen ones); the stats at the race are today's plus the file's
    pace per turn; the career ends when every try is lost (1 + the config's clocks), and then gives up "lost"
    (what a career ending at that turn misses of the final rank score). Stamina still missing can also be
    trained later: up to "extra" points per turn left, each costing "wait" (what a stamina point costs in other
    gains when it is trained on purpose); the cheapest mix of waiting and risk counts, so a point is worth
    "wait" while the race is far and the gap can be closed, more once it cannot. ponytail: every 3000 m goal
    in the data is the classic Kikuka Sho and every 3200 m one the senior Tenno Sho, so distance and year are
    one effect here; races under 2400 m (sprint goals are lost on speed and power, 5% of runs) are not modelled."""
    t, total = ci["turn"], 0.0
    risk, pace = value_file()["risk"], value_coef(t)[1]
    for turn, dist, need in RISK_GOALS:
        row = next((risk["rows"][d] for d in sorted(risk["rows"], key=int, reverse=True) if dist >= int(d)), None)
        if turn > t and row:
            z = row[0] + row[4] * (need == 1) + sum(
                row[j] * min(ci[f"max_{k}"], ci[k] + gains.get(k, 0) + pace[i] * (turn - t))
                for j, i, k in ((1, 1, "stamina"), (2, 2, "power"), (3, 3, "guts")))
            lost = weights(turn, P)[0][VNAMES.index("lost")]
            total += min(risk["wait"] * x + lost / (1 + 2.718281828 ** -(z + row[1] * x)) ** (1 + CLOCKS)
                         for x in (risk["extra"] * (turn - t) * i / 16 for i in range(17)))
    return total


def option_value(ci: dict, cmd: dict, P: dict) -> float:
    """The learned player's score of an option: weights(next turn) . option_delta, plus what a training does
    for the goal races to come."""
    c, pace = weights(ci["turn"] + 1, P)
    v = sum(a * b for a, b in zip(c, option_delta(ci, cmd, pace)) if b)
    if cmd["command_type"] == 1 and RISK_GOALS:
        v += (1 - cmd["failure_rate"] / 100) * (goal_risk(ci, {}, P) - goal_risk(ci, gains_of(cmd), P))
    elif cmd["command_id"] == 801:
        v += 200  # ponytail: a bad condition's cost is no feature; the infirmary nearly always wins anyway
    return v


def state_value(ci: dict, P: dict) -> float:
    """The learned value of a state (a support event's choices are compared by it)."""
    c, pace = weights(ci["turn"] + 1, P)
    e, m = ci["vital"], ci["motivation"]
    v = sum(c[i] * stat_value(pace[i], ci[k], ci[f"max_{k}"], ci["turn"] + 1) for i, k in enumerate(STATS))
    v += c[5] * ci["skill_point"] + c[6] * min(e, 50) + c[7] * min(e, 75) + c[8] * e + c[9] * m + c[10] * (m == 5)
    for card in ci["support_card_array"]:
        b = G.s._bond_of(ci, card["position"])
        v += c[12] * min(100, b) if card["support_card_id"] == 30137 else c[11] * min(80, b)
    return v


def choose(ci: dict, opts: list, P: dict):
    if P.get("random"):
        return random.choice(opts)
    if P["objective"] == "value":  # the learned player weighs rests, outings and goddess outings like trainings
        return max(opts, key=lambda c: value(ci, c, P))
    by_id = {c["command_id"]: c for c in opts}
    if 801 in by_id and P.get("cure", 1):  # a bad condition (e.g. Slow Metabolism) costs more than a turn
        return by_id[801]
    pick = _choose(ci, opts, P, by_id)
    anc = by_id.get(390)
    if anc and P.get("anc_target", 36) and (  # MQA's rule (grandmasters.py _scheduled_recreation)
            (pick["command_id"] in (701, 301) and ci["vital"] >= 20) or ci["motivation"] < P.get("prev_mood", 0)
            or ci["motivation"] < (3 if ci["turn"] <= 24 else 4)
            or ci["turn"] >= P.get("anc_target", 36) or anc["free"] <= anc["left"] + P.get("anc_slack", 4)):
        return anc
    return pick


def option_features(stats, energy, mood, turn, cid, gains, fail, partners, bonds, rainbow, boost, hints=0) -> list:
    """One option as the decision model sees it -- the same numbers from a real MQA log row and from the sim.
    `gains` = the home screen's (5 stats, SP, energy); `boost` = 0 no fragment, 1 fragment, 2 double."""
    base = {601: 101, 602: 105, 603: 102, 604: 103, 605: 106}.get(cid, cid)
    late, e = turn > 36, energy / 100
    train = base in (101, 105, 102, 103, 106)
    f = [gains[i] / 10 for i in range(5)] + [gains[i] / 10 * stats[i] / 1000 for i in range(5)]
    f += [gains[i] / 10 * late for i in range(5)] + [gains[5] / 10, gains[6] / 10, gains[6] / 10 * e]
    f += [fail / 100, (fail / 100) ** 2, float(fail > 20)]
    f += [float(base == b) for b in (105, 102, 103, 106)] + [float(base == b) * late for b in (105, 102, 103, 106)]
    f += [(base == 106) * e, (base == 106) * (turn > 60)]
    new = sum(1 for p in partners if p <= 6 and bonds.get(p, 0) < 80)
    f += [new * (not late), new * late, float(rainbow), float(rainbow) ** 2 / 4, float(boost > 0), float(boost > 1)]
    rest, out = cid == 701 or cid == 304, cid == 301
    f += [float(rest), rest * e, rest * e * e, rest * (cid == 304), rest * late, rest * (turn > 72)]
    f += [float(out), out * e, out * float(mood), out * late, float(rest) * mood]
    f += [out * float(mood <= 3), out * float(mood == 4), out * float(turn <= 3), out * float(turn <= 12)]
    f += [float(hints > 0), float(hints > 0) * late, float(hints > 1)]
    return f if train or rest or out else [0.0] * len(f)


def model_pick(ci: dict, opts: list, w: list):
    """Sample a command from the conditional logit fitted to real decisions."""
    rows = {r[1]: 1 + r[3] for r in OFFERS}
    sids, stats = _pos_to_sid(ci), [ci[k] for k in STATS]
    bonds = {p: G.s._bond_of(ci, p) for p in sids}
    opts = [c for c in opts if c["command_type"] == 1 or c["command_id"] in (701, 304, 301)]
    z = []
    for c in opts:
        g = gains_of({"params_inc_dec_info_array": c.get("screen_params", c["params_inc_dec_info_array"])})
        base = G.s._CAMP_BASE_BY_ID.get(c["command_id"], c["command_id"])
        fac = G.tf._facility_index_for(base) if c["command_type"] == 1 else None
        rb = sum(1 for p in c["training_partner_array"] if p in sids and bonds[p] >= 80
                 and G.tf.card_type_index(sids[p]) == fac) if c["command_type"] == 1 else 0
        f = option_features(stats, ci["vital"], ci["motivation"], ci["turn"], c["command_id"],
                            [g.get(k, 0) for k in STATS] + [g["sp"], g["energy"]], c["failure_rate"],
                            c["training_partner_array"], bonds, rb, rows.get(c["command_id"], rows.get(base, 0)),
                            len(c.get("tips_event_partner_array") or ()))
        z.append(sum(map(operator.mul, w, f)))
    top = max(z)
    return random.choices(opts, [2.718281828 ** (x - top) for x in z])[0]


def _choose(ci: dict, opts: list, P: dict, by_id: dict):
    if P.get("model"):
        return model_pick(ci, opts, P["model"])
    trains = [c for c in opts if c["command_type"] == 1]
    rest = by_id.get(701) or by_id.get(304)
    if ci["motivation"] <= P["outing_mood"] and (by_id.get(301) or by_id.get(304)):
        return by_id.get(301) or by_id.get(304)
    best = max(trains, key=lambda c: value(ci, c, P)) if trains else None
    if rest and (best is None or ci["vital"] < P["rest_at"] or best["failure_rate"] > P["max_fail"]):
        # A zero-risk Wit training also recovers energy -- take it over resting when it's worth something.
        wit = next((c for c in trains if c["command_id"] in (106, 605) and c["failure_rate"] == 0), None)
        alt = wit if wit and ci["vital"] >= P["rest_at"] - 10 and value(ci, wit, P) > 10 else rest
        # A strong enough training beats the rest; on T77, the last command, energy has no further use.
        gap, fail = (1, 30) if ci["turn"] >= 77 else (P.get("low_gap", 0), P.get("low_fail", 10))
        if gap and best and best["failure_rate"] <= fail \
                and value(ci, best, P) - (value(ci, alt, P) if alt is wit else 0) >= gap:
            return best
        return alt
    return best


# --- running careers -----------------------------------------------------------

STRICT_GOALS = False  # set by --strict-goals (the default): a lost goal ends the career, as in the real game
P_NOW, LAST_RACE_TURN = BASE, 78  # the policy playing, the career's last race (set by play())
OFFERS: list = []  # this turn's goddess fragment offers [command_type, command_id, spirit, boost] (set by options())
FS_NOW: dict = {}  # the career's full state while choose() runs (set by options(); the learned player reads it)
STEER: dict = {}  # {base training: steer_value of its fragment} this turn (set by play())
STA_GOALS: tuple = ()  # (turn, distance / 2400) of every 2400 m+ goal race (pre_sta), set by play()
RISK_GOALS: tuple = ()  # (turn, distance, placing needed) of the 2400 m+ goal races that can end the career
CLOCKS = 1  # the career's retries of a lost goal race (goal_risk), set by play()


def phase_policy(P: dict, turn: int) -> dict:
    """P with its "phases" overrides for the turn's year: {"1": {...}} junior T1-24, "2" classic T25-48,
    "3" senior T49 on (finals included)."""
    over = (P.get("phases") or {}).get(str(min(3, (turn - 1) // 24 + 1)))
    return {**P, **over} if over else P


def play(st: dict, P: dict, sim_races: bool, until: int = 78, trace=None) -> dict:
    s = G.s
    global P_NOW, LAST_RACE_TURN, STA_GOALS, RISK_GOALS, CLOCKS
    use_parents(st["cfg"])  # a rollout worker never ran new_career
    P0 = P_NOW = P
    goals = {row[0]: row for row in s._route_goal_rows(tuple(st["ci"]["route_race_id_array"]))}
    st["extra_races"] = {t: r for t, r in (st["cfg"].get("extra_races") or {}).items() if t not in goals}
    LAST_RACE_TURN = max(goals, default=78)
    st["goals"] = set(goals)
    prog = lambda t: (s._race_for_turn(st["ci"], t, st["history"]) or {}).get("program_id")  # noqa: E731
    dist = lambda t: s._program_race(prog(t)).get("distance") or 0  # noqa: E731
    STA_GOALS = tuple((t, d / 2400) for t in goals if (d := dist(t)) >= 2400)
    RISK_GOALS = tuple((t, dist(t), goals[t][3]) for t in goals  # the GM final ends nothing (race_turn)
                       if goals[t][3] and dist(t) >= 2400 and not (GM and G.M.is_special_program(prog(t))))
    CLOCKS = clocks(st)
    while st["ci"]["turn"] <= until and not (STRICT_GOALS and st["failed_goal"]):
        ci = st["ci"]
        turn = ci["turn"]
        P = P_NOW = phase_policy(P0, turn)
        stage(st, "arrive")
        if "seed" in st:
            st["salt"] = random.getrandbits(30) | 1  # one board per turn: using a wisdom doesn't move the cards
        if random.random() < UNIQUE_LEVEL_RATE.get(turn, 0):  # the arrival's event: before T72's race
            s._level_unique_skill(ci)
        note = inspiration(st)  # before `start`: calibration leaves inspiration out on both sides; after the
        # unique roll so that roll's random number is the same whatever the family's sparks do (paired runs)
        start, fails0, kind, preview = [ci[k] for k in STATS] + [ci["skill_point"], st["sp_spent"], tip_levels(ci), ci["vital"]], \
            st["fails"], "race", {}
        if note and trace:
            trace(f"      {note}")
        if P.get("model") or P.get("speed_first"):
            buy_speed_skills(st, P)
        if turn in goals or turn in st["extra_races"]:
            if GM:  # the race command's fragment offer is rolled with the screen; a held wisdom blocks offers
                wisdom_check(st, P, race=True)
            note = race_turn(st, goals.get(turn) or (turn, 0, 0, 0), sim_races)
            stage(st, "event")
            support_event(st, P, after_race=True)
            if trace:
                if st.get("race_buys"):
                    trace(f"      skills: {', '.join(st['race_buys'])}")
                trace(f"T{turn:>2} RACE  {st['races'][-1][1]:<32} {note}")
            st["race_buys"] = []
        else:  # T24/48/72 too: MQA trains, then runs GUR / WBC / SWBC (gm_upkeep), 13/13 new real logs
            before = (ci["vital"], ci["motivation"])
            opts, wis = wisdom_check(st, P) if GM else (options(st), None)
            start[:5], start[5], start[8] = [ci[k] for k in STATS], ci["skill_point"], ci["vital"]  # after the wisdom
            if GM:
                vs = G.impl.state(st["fs"])
                OFFERS[:] = (vs.get("offers") or {}).get("rows") or []
                STEER.clear()
                STEER.update({r[1]: steer_value(vs, turn, r[2], 1 + r[3]) for r in OFFERS if r[0] == 1}
                             if P.get("steer") else {})
            pick = choose(ci, opts, {**P, "prev_mood": st.get("prev_mood", 0)})
            if wis and pick["command_id"] in (701, 304) and st["wisdom_log"][-1][1] != G.M.DARLEY and not P.get("random"):
                # Godolphin's / Byerley's one-turn effect needs a training: a riskless Wit instead of the rest
                pick = next((c for c in opts if c["command_id"] in (106, 605) and c["failure_rate"] == 0), pick)
            if "advise" in st:  # --advise-turn: stop at the board, or play the option under test on a new seed
                want = st.pop("advise")
                if want is None:
                    st["board"] = (opts, pick)
                    return st
                if opts[want[0]]["command_type"] == 1:
                    roll_marks(st, opts[want[0]]["command_id"])
                pick, st["seed"] = opts[want[0]], want[1]
                st.pop("story", None)  # the story events to come are not known, nor are
                ci["start_time"] = str(want[1])  # hint marks, race fields and weather,
                if GM:  # or the goddesses' streams (the next turns' offers, the wisdom's coin): their salt is in the save
                    G.impl.CE.state(st["fs"])[G.impl.CE.CAREER_SALT_KEY] = want[1] + 1  # 0 would mean "not drawn yet"
            st["prev_mood"] = ci["motivation"]  # MQA compares with the mood at its previous decision
            stage(st, "act")
            note = apply(st, pick)
            stage(st, "event")
            kind = ("train" if st["fails"] == fails0 else None) if pick["command_type"] == 1 else \
                {701: "rest", 304: "outing", 301: "outing", 390: "ancestor"}.get(pick["command_id"], "other")
            # measured against the home_info screen, as real_turns does: the goddess bonus (a second
            # array, venus_data_set) counts as extra on both sides
            preview = gains_of({"params_inc_dec_info_array": pick.get("screen_params", pick["params_inc_dec_info_array"])}) \
                if kind == "train" else {}
            event = support_event(st, P) if pick["command_id"] != 390 or GM else None  # the story is the turn's event
            if trace:
                if wis:
                    trace(f"      {wis}")
                trace(describe_turn(turn, before, opts, pick, note, ci))
                if event:
                    trace(f"      {event}")
        if GM and turn in (24, 48, 72):  # MQA snapshots T24/48/72 after the command or goal race: measure the rest
            start = [ci[k] for k in STATS] + [ci["skill_point"], st["sp_spent"], tip_levels(ci), ci["vital"]]
        if GM:
            stage(st, "upkeep")  # in other scenarios nothing draws between "event" and "story"
            for n in gm_upkeep(st, sim_races):
                if trace:
                    if st.get("race_buys"):
                        trace(f"      skills: {', '.join(st['race_buys'])}")
                        st["race_buys"] = []
                    trace(f"      {n}")
        stage(st, "story")
        if STORY:
            if "story" not in st:
                st["story"] = recorded_stories(ci["card_id"])
            for T, d, hints in st["story"]:
                if T == turn:
                    story_event(st, d, hints)
        if GM:
            chapters(st, P, turn + 1)
        special = GM and turn in (24, 48, 72)  # after the command: the GM race and its upkeep
        calibrate_turn(st, "special" if special else kind, turn, start, {} if special else preview)
        ci["turn"] += 1
    if until >= 78:  # the finish screen (also after a lost goal): spend what's left (real careers end ~20 SP)
        buy_skills(st, P, final=True)
    return st


# --- calibration against real careers ---------------------------------------------
# What a turn gains beyond what this file models (story events, outings, scenario payouts the
# server code lacks...), measured as "real minus simulated" per kind of turn (train: beyond the
# training screen; race / special (T24/48/72) / other: the whole turn) and 12-turn block, from
# real MQA career logs (--calibrate). Added to every turn of that kind when <config>.calib.json
# exists (--no-calib skips it). ponytail: mean only, per kind x block x stat; resample real
# turns instead if the spread of outcomes ever matters more than their mean.
CALIB: dict = {}
CALIB_KEY = "nocal"  # short hash of the loaded calibration file (search() cache names)
SKILL_RATIO = 1.0  # the calibration's measured ratio of the game's skill score to the server formula's
SHARED_CALIB = Path(__file__).with_name("grandmasters.calib.json")
REAL_STATS = ("speed", "stamina", "power", "guts", "wit")  # MQA's names, in STATS order


STORY: list = []  # real careers' trainee and scenario story events: [trainee card, [(turn, gains, hint levels), ...]]


def recorded_stories(card: int) -> list:
    """One real career's story events, of the same trainee when the logs hold some: what they pay differs from
    trainee to trainee (260 careers of 50: sd 17 stats, 16 SP, 15 energy) about half as much as from career to
    career (sd 32), so her own n careers are drawn n times in n + 3.5.
    ponytail: whole careers resampled. The server's own roll of a trainee's random stories
    (single_mode_team._roll_chara_random) could take over: play them through best_choice() as chapters() does,
    and leave stories x5xx and x8xx out of gm_real_targets.story_events."""
    own = [x for x in STORY if x[0] == card]
    return random.choice(own if random.random() * (len(own) + 3.5) < len(own) else STORY)[1]


def load_calib() -> None:
    """Read the calibration file UMA_SIM_CALIB names: boot() once, gm_calibrate.py again when a pass rewrote it."""
    global SKILL_RATIO, CALIB_KEY
    raw = Path(os.environ["UMA_SIM_CALIB"]).read_text(encoding="utf-8")
    data = json.loads(raw)
    CALIB_KEY = hashlib.sha1(raw.encode()).hexdigest()[:8]
    CALIB.clear()
    CALIB.update(data["add"])
    STORY[:] = data.get("story") or []
    SKILL_RATIO = float(data.get("skill_ratio", 1.0))
    _rank_points.cache_clear()  # they hold the ratio


# Unique skill +1 at T51 / T55 / T72: how often real careers met the server's fan and Akikawa-bond
# conditions (single_mode_team._UNIQUE_LEVEL_EVENTS agrees with all 465 real careers; the sim tracks neither).
UNIQUE_LEVEL_RATE = {51: 0.88, 55: 0.61, 72: 0.98}


def story_event(st: dict, d: list, hints: int) -> None:
    """One trainee / scenario story event as a real career got it: 5 stats, SP, energy, mood."""
    ci = st["ci"]
    for k, v in zip(STATS, d):
        ci[k] = max(0, min(ci[f"max_{k}"], ci[k] + v))
    ci["skill_point"] = max(0, ci["skill_point"] + d[5])
    ci["vital"] = max(0, min(ci["max_vital"], ci["vital"] + d[6]))
    ci["motivation"] = max(1, min(5, ci["motivation"] + d[7]))
    add_hints(st, hints)


def add_hints(st: dict, n: int) -> None:
    """+1 hint level n times, on skills this career can be offered."""
    if n > 0:
        if "pool" not in st:  # ponytail: uniformly over the pool, not the event's own skill
            st["pool"] = skill_universe(st["cfg"], st["ci"], G.s._player_running_style(st["fs"], st["ci"]))
        pay(st, [{"type": "skill_hint", "skill_id": random.choice(st["pool"]), "value": 1} for _ in range(n)])


def calibrate_turn(st: dict, kind, turn: int, start: list, preview: dict) -> None:
    """Record this turn's gain beyond the model (stats, SP, hint levels), then add the calibrated
    extra: stats and SP as they are, hint levels as +1 hints on skills this career can be offered."""
    if turn == 77:  # the real T77 -> T78 snapshot holds T77's command AND the GM final: kind "final"
        st["t77"] = (start, preview)
        return
    if turn == 78:
        if "t77" not in st:
            return
        (start, preview), kind = st.pop("t77"), "final"
    if not kind:
        return
    ci, key = st["ci"], f"{kind}|{(turn - 1) // 12}"
    gained = [ci[k] - a - preview.get(k, 0) for k, a in zip(STATS, start)]
    gained.append(ci["skill_point"] - start[5] + st["sp_spent"] - start[6] - preview.get("sp", 0))
    gained.append(hint_gain(start[7], tip_levels(ci)))
    gained.append(ci["vital"] - start[8] - preview.get("energy", 0))
    resid = st.setdefault("resid", {})
    resid[key] = _add_row(resid.get(key), gained, True, True)
    add = CALIB.get(key) or CALIB.get(kind) or CALIB.get(f"all|{(turn - 1) // 12}")  # all|: gm_calibrate.py
    if not add:
        return
    carry = st.setdefault("calib_carry", [0.0] * 8)
    for i, k in enumerate((*STATS, "skill_point", "hints", "vital")[:len(add)]):
        carry[i] += add[i]
        whole = int(carry[i])
        carry[i] -= whole
        if k == "hints":
            add_hints(st, whole)
        elif k == "skill_point":
            ci[k] = max(0, ci[k] + whole)
        elif k == "vital":
            ci[k] = max(0, min(ci["max_vital"], ci[k] + whole))
        else:
            ci[k] = max(0, min(ci[f"max_{k}"], ci[k] + whole))


def _add_row(row, d, sp_ok, hint_ok):
    """Running sums [5 stats, SP, hint levels, energy, turns, turns with a known SP gain, ... known hints]."""
    row = row or [0] * 11
    return [*(a + b for a, b in zip(row[:5], d[:5])), row[5] + (d[5] if sp_ok else 0),
            row[6] + (d[6] if hint_ok else 0), row[7] + d[7], row[8] + 1, row[9] + int(sp_ok), row[10] + int(hint_ok)]


def real_turns(job) -> dict | None:
    """{kind|block: _add_row sums} of one real MQA career log of `card` (0 = any)."""
    path, card = job
    try:
        with open(path, encoding="utf-8") as fh:
            if not re.search(r'"scenario_id":\s*5\b', fh.read(4000)):  # MQA writes compact JSON now
                return None
            fh.seek(0)
            log = json.load(fh)
    except Exception:
        return None
    summ = log.get("summary") or {}
    if (card and (log.get("identity") or {}).get("card_id") != card) or summ.get("outcome") != "completed":
        return None
    turns = {t["turn"]: t for t in log.get("turns") or [] if t.get("stats")}
    tips = {T: {(r.get("group_id"), r.get("tip_rarity")): int(r.get("hint_level") or 0)
                for r in t.get("skill_rows_enriched") or ()} for T, t in turns.items()}
    out = {}
    for T in range(1, 78):  # T77 -> T78 also holds the GM final: kind "final" (the sim measures T77 + T78)
        t, nxt = turns.get(T), turns.get(T + 1)
        if not t or not nxt or T in (30, 54):  # the T31/T55 snapshots include that turn's inspiration
            continue
        d = [nxt["stats"][k] - t["stats"][k] for k in (*REAL_STATS, "skill_point")] + [hint_gain(tips[T], tips[T + 1]),
                                                                                        nxt["stats"]["hp"] - t["stats"]["hp"]]
        hint_ok = bool(tips[T]) and bool(tips[T + 1])
        sp_ok = d[5] >= 0 and not any(x.get("skill_buy_attempts") or x.get("bot_skill_selected") for x in (t, nxt))
        cmd, act = t.get("current_command") or {}, t.get("selected_action")
        if T == 77:
            board = next((b for b in t.get("server_command_board") or [] if b.get("command_id") == cmd.get("command_id")),
                         {}) if int(cmd.get("command_type") or 0) == 1 else {}
            g = [int((board.get("gains") or {}).get(k) or 0) for k in (*REAL_STATS, "skill_point")] + [0, int((board.get("gains") or {}).get("energy") or 0)]
            kind, d = "final", [a - b for a, b in zip(d, g)]
        elif T in (24, 48, 72):  # MQA snapshots these after the turn's command: T -> T+1 is the GM race alone
            kind = "special"
        elif T in (23, 47, 71) and any(x.get("action") == "command" for x in nxt.get("decisions") or []):
            continue  # T -> T+1 also holds T+1's command (and its events): no clean row for either kind
        elif act == "race":
            kind = "race"
        elif act == "command" and int(cmd.get("command_type") or 0) == 1:
            board = next((b for b in t.get("server_command_board") or [] if b.get("command_id") == cmd.get("command_id")), {})
            g = [int((board.get("gains") or {}).get(k) or 0) for k in (*REAL_STATS, "skill_point")] + [0, int((board.get("gains") or {}).get("energy") or 0)]
            tr = t.get("training_result")
            if tr.get("failed") if tr else sum(d[:5]) < 0.6 * sum(g[:5]):
                continue  # a failed training (explicit in logs since 2026-12-12)
            kind, d = "train", [a - b for a, b in zip(d, g)]
        elif act == "command":
            kind = "ancestor" if cmd.get("command_group_id") == 390 else \
                {7: "rest", 3: "outing"}.get(int(cmd.get("command_type") or 0), "other")
        else:
            continue
        for key in (f"{kind}|{(T - 1) // 12}", kind):
            out[key] = _add_row(out.get(key), d, sp_ok, hint_ok)
    return out


def finish_skill_ratio(job) -> list:
    """The game's skill part of rank_score over the server formula's, for every finished trained uma in one
    captured MQA api_library finish*.jsonl (their final skill_array and rank_score, after the last buys)."""
    found, out = [], []

    def walk(o):
        if isinstance(o, dict):
            if "rank_score" in o and "skill_array" in o and "speed" in o:
                found.append(o)
            for v in o.values():
                walk(v)
        elif isinstance(o, list):
            for v in o:
                walk(v)
    for line in open(job, encoding="utf-8"):
        if '"rank_score"' in line:
            walk(json.loads(line))
    for o in {(o.get("trained_chara_id"), o["rank_score"]): o for o in found if o["rank_score"]}.values():
        flat = G.rating.get_skill_score(o["skill_array"], o)
        if flat:
            out.append((o["rank_score"] - G.rating.get_rating([o[k] for k in STATS])) / flat)
    return out


def calibrate(cfg: dict, logdir: str, a, out_path: Path) -> None:
    """Build <config>.calib.json: real (MQA logs of this trainee) minus simulated per-turn gains."""
    import glob
    files = glob.glob(os.path.join(logdir, "career_log_*.json"))
    card = 0 if a.calib_all else int(cfg["trainee"])
    with ProcessPoolExecutor(a.workers, initializer=boot) as ex:
        real = [r for r in ex.map(real_turns, [(f, card) for f in files], chunksize=8) if r]
        if card and len(real) < 10:
            print(f"only {len(real)} completed careers of {card} in the logs: using every Grand Masters career")
            real = [r for r in ex.map(real_turns, [(f, 0) for f in files], chunksize=8) if r]
    os.environ.pop("UMA_SIM_CALIB", None)  # measure the simulator uncalibrated
    n = max(a.n, 120)
    jobs = [(cfg, POLICIES["balanced"], 777_000 + i, True, False) for i in range(n)]
    with ProcessPoolExecutor(a.workers, initializer=boot) as ex:
        sim = [r["resid"] for r in ex.map(run_one, jobs, chunksize=2)]

    def table(rows):  # per key: ([5 stat means, SP mean, hint-level mean], turns)
        tot = {}
        for r in rows:
            for k, v in r.items():
                if not k.startswith("_"):
                    tot[k] = [x + y for x, y in zip(tot.get(k, [0] * 11), v)]
        return {k: ([x / v[8] for x in v[:5]] + [v[5] / max(1, v[9]), v[6] / max(1, v[10]), v[7] / v[8]], v[8], v[9], v[10])
                for k, v in tot.items() if v[8]}

    R = table(real)
    for r in sim:  # the simulator's whole-kind rows, as real_turns makes them
        for k in list(r):
            if "|" in k:
                kind = k.split("|")[0]
                r[kind] = [x + y for x, y in zip(r.get(kind, [0] * 11), r[k])]
    S = table(sim)
    ok = lambda k, i: i in (0, 1, 2, 3, 4, 7) or R[k][i - 3] >= 20  # SP / hints: enough real turns with a known value
    add = {k: [round(x - y, 2) if ok(k, i) else 0.0 for i, (x, y) in enumerate(zip(R[k][0], S[k][0]))]
           for k in R if k in S and R[k][1] >= 20}
    finishes = glob.glob(os.path.join(logdir, "..", "api_library", "single_mode_venus", "finish*.jsonl"))
    with ProcessPoolExecutor(a.workers, initializer=boot) as ex:
        ratios = sorted(x for r in ex.map(finish_skill_ratio, finishes) for x in r)
    # ponytail: without captured finishes, the server's own measurement (rating_formula.get_skill_score)
    skill_ratio = round(ratios[len(ratios) // 2], 3) if ratios else 1.128
    per_kind = {k: (R[k][1] / len(real), S[k][1] / n) for k in R if "|" not in k and k in S}
    out_path.write_text(json.dumps({"trainee": card or "all", "real_careers": len(real), "sim_careers": n,
                                    "turns_per_career_real_sim": per_kind, "skill_ratio": skill_ratio, "add": add}, indent=1), encoding="utf-8")
    print(f"{len(real)} real careers, {n} simulated. Skill score x{skill_ratio} (the game's count over the server"
          f" formula's, {len(ratios)} real finished umas). Added per turn (speed/stamina/power/guts/wit/SP/hint levels/energy):")
    for k in ("train", "race", "special", "final", "ancestor", "rest", "outing", "other"):
        if k in add:
            print(f"  {k:<8}" + " ".join(f"{x:>6.1f}" for x in add[k])
                  + f"   turns per career real {per_kind[k][0]:.1f} / sim {per_kind[k][1]:.1f}")
    print(f"Saved {out_path}; " + ("every Grand Masters config without its own .calib.json now uses it"
                                   if out_path == SHARED_CALIB else "every run of this config now uses it")
          + " (--no-calib to skip).")


def describe_turn(turn, before, opts, pick, note, ci) -> str:
    cells = []
    for c in opts:
        if c["command_type"] != 1:
            continue
        g = gains_of(c)
        stat = "/".join(f"{k[:3]}+{g[k]}" for k in STATS if g.get(k))
        rb = "R" if is_rainbow(ci, c) else ""
        cells.append(f"{LABEL[c['command_id']]}{rb}[{len(c['training_partner_array'])}] {stat} f{c['failure_rate']}%")
    return (f"T{turn:>2} en{before[0]:>3} mood{before[1]}  -> {LABEL[pick['command_id']]:<9} {note:<16}"
            f" | {'; '.join(cells)}")


def build_score(ci: dict, P: dict) -> float:
    """Final stats scored the way the targets objective values them (race-ready build)."""
    T, W = P.get("targets", BASE["targets"]), P.get("weights", BASE["weights"])
    return sum(W[k] * (min(ci[k], T[k]) + 0.25 * max(0, ci[k] - T[k])) for k in STATS)


def summary(st: dict, P: dict) -> dict:
    ci = st["ci"]
    alive, final = st.get("alive", 1.0), rank_score(ci)  # score = expected over losing a goal race on the way
    return {**{k: ci[k] for k in STATS}, "rating": rating(ci), "score": round(st.get("lost_score", 0) + alive * final),
            "final_score": final, "finish": alive, "build": build_score(ci, P), "sp": ci["skill_point"],
            "fails": st["fails"], "rests": st["rests"], "outings": st["outings"], "rainbows": st["rainbows"],
            "infirmary": st["infirmary"], "events": st["events"], "goals_lost": st.get("goals_lost", 0),
            "skills": len(st["bought"]), "sp_spent": st["sp_spent"], "hints": st["hints"], "sparks": st["sparks"],
            "ancestor": st["ancestor"], "passion_turns": st["passion_turns"],
            "skill_ids": [sid for _, sid in st["bought"]], "misses": sorted(MISSES),
            "trained": st["trained"], "failed_goal": st["failed_goal"], "races": st["races"], "resid": st.get("resid", {}),
            **(gm_summary(st) if GM else {})}


def gm_summary(st: dict) -> dict:
    vs = G.impl.state(st["fs"])
    return {"gm_won": st["gm_won"], "sprace": st["sprace"], "wisdom_uses": vs["wisdom_uses"],
            "fragments": vs["fragments_total"], "levels": [G.impl.level(vs, g) for g in G.M.GODDESSES],
            "wisdom_log": st["wisdom_log"]}


def run_one(job):
    global STRICT_GOALS
    cfg, P, seed, sim_races, STRICT_GOALS = job
    boot()
    random.seed(seed)
    st = new_career(cfg)
    st["seed"] = seed
    return summary(play(st, P, sim_races), P)


def rollout(job):
    """Advisor: replay the turn with option `i`, then play out the career on seed `seed`."""
    global STRICT_GOALS
    st, i, P, seed, sim_races, STRICT_GOALS = job
    boot()
    st = copy.deepcopy(st)
    st["advise"] = (i, seed)
    return summary(play(st, P, sim_races), P)


# --- reports ---------------------------------------------------------------------

def pct(xs, q):
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(q * len(xs)))]


def mean_se(xs) -> tuple:
    return statistics.mean(xs), statistics.stdev(xs) / len(xs) ** .5 if len(xs) > 1 else 0.0


RANKS = {"UG": 19600, "UF": 23900, "UE": 28800}  # master.mdb single_mode_rank, ids 19 / 29 / 39: where each rank starts (24,300 is UF1)


def reached(r: dict, bar: int) -> float:
    """Whether the career finished with a rank score of at least `bar` (weighted by its chance of finishing)."""
    return r["finish"] * (r["final_score"] >= bar)


def chance(rs, bar: int) -> tuple:
    """Share of careers that reach `bar`, with its standard error."""
    return mean_se([reached(r, bar) for r in rs])


def report(results: dict) -> None:
    base_name, base_rs = next(iter(results.items()))
    print(f"\n{'Policy':<26}{'Score':>7}{'+/-se':>6}{'Finish':>8}{'vs ' + base_name:>22}")
    scores = {}
    for name, rs in results.items():
        scores[name], se = mean_se([r["score"] for r in rs])
        d, dse = mean_se([r["score"] - b["score"] for r, b in zip(rs, base_rs)])
        diff = "" if name == base_name else f"{d:+.0f} +/- {dse:.0f}{'' if abs(d) > 2 * dse else ' (tie)'}"
        print(f"{name:<26}{scores[name]:>7.0f}{se:>6.0f}{statistics.mean(r['finish'] for r in rs):>8.1%}{diff:>22}")
    print("Score = the game's rank score (stats + skills), expected over losing a goal race on the way; Finish = chance of "
          "finishing.\nThe last column is the same-seed difference: under 2 standard errors it is a tie, not a result.")
    print("\nChance of reaching a rank (" + ", ".join(f"{k} from {v:,}" for k, v in RANKS.items()) + "):")
    for name, rs in results.items():
        print(f"  {name:<24}" + "   ".join(f"{k} {m:5.1%} +/- {se:.1%}" for k, bar in RANKS.items() for m, se in [chance(rs, bar)]))
    print(f"\n{'Policy':<26}{'AllGoals':>9}{'Lost':>6}{'Build':>7}{'StatPts':>8}{'Sc.p10':>7}{'Sc.p90':>7}"
          + "".join(f"{k[:5]:>7}" for k in STATS)
          + f"{'SP':>6}{'Fail':>6}{'Rest':>6}{'Inf':>5}{'Rbow':>6}{'Evts':>6}{'Hint':>6}{'Skl':>5}")
    for name, rs in results.items():
        ok = statistics.mean(r["finish"] if STRICT_GOALS else r["failed_goal"] is None for r in rs)
        lost = statistics.mean(r["goals_lost"] for r in rs)
        if STRICT_GOALS:  # a career cut short has no final build: average the finished ones
            rs = [r for r in rs if r["failed_goal"] is None] or rs
        finals = [r["final_score"] for r in rs]
        m = lambda k: statistics.mean(r[k] for r in rs)  # noqa: E731
        print(f"{name:<26}{ok:>8.0%}{lost:>6.1f}{m('build'):>7.0f}{m('rating'):>8.0f}{pct(finals, .1):>7}{pct(finals, .9):>7}"
              + "".join(f"{m(k):>7.0f}" for k in STATS)
              + f"{m('sp'):>6.0f}{m('fails'):>6.1f}{m('rests'):>6.1f}{m('infirmary'):>5.1f}"
              + f"{m('rainbows'):>6.1f}{m('events'):>6.1f}{m('hints'):>6.1f}{m('skills'):>5.1f}")
    if STRICT_GOALS:
        print("\nA career stops at a goal race it cannot win; Build, StatPts and the columns after them average "
              "the careers that finished.")
    print("\nAllGoals = careers that placed well enough in every goal race; Lost = goal races lost per career. Fail/Rest/Inf/Rbow/Evts = "
          "failed trainings, rests, infirmary visits, rainbow trainings, support events,\nskill hints gained, skills bought "
          "(per career). SP = left unspent at the end.")
    missed = {x for rs in results.values() for r in rs for x in r["misses"]}
    if missed:
        print(f"\n{len(missed)} shop skills had no measurement (heuristic used): "
              + ", ".join(skill_name(x) for x in sorted(missed)[:10]) + ("..." if len(missed) > 10 else ""))
    print("\nMost bought skills:")
    for name, rs in results.items():
        count = {}
        for r in rs:
            for sid in r["skill_ids"]:
                count[sid] = count.get(sid, 0) + 1
        top = sorted(count.items(), key=lambda kv: -kv[1])[:6]
        print(f"  {name:<20}" + (", ".join(f"{skill_name(sid)} {100 * n // len(rs)}%" for sid, n in top) or "none"))
    print("\nTraining split (share of trainings):")
    for name, rs in results.items():
        tot = {b: sum(r["trained"][b] for r in rs) for b in (101, 105, 102, 103, 106)}
        n = sum(tot.values()) or 1
        print(f"  {name:<20}" + "  ".join(f"{LABEL[b]} {100 * v / n:>3.0f}%" for b, v in tot.items()))
    print("\nFirst goal race lost (most common):")
    any_fail = False
    for name, rs in results.items():
        fails = {}
        for r in rs:
            if r["failed_goal"]:
                key = f"T{r['failed_goal'][0]} {r['failed_goal'][1]}"
                fails[key] = fails.get(key, 0) + 1
        if fails:
            any_fail = True
            print(f"  {name:<20}" + ", ".join(f"{k} x{v}" for k, v in sorted(fails.items(), key=lambda kv: -kv[1])))
    if not any_fail:
        print("  none")
    if GM:
        print("\nGrand Masters:")
        print(f"  {'Policy':<20}{'GMwin':>7}{'GUR':>6}{'WBC':>6}{'SWBC':>6}{'Wisdom':>8}{'Frags':>7}  Goddess Lv (Darley/Godolphin/Byerley)")
        for name, rs in results.items():
            done = [r for r in rs if not STRICT_GOALS or r["failed_goal"] is None] or rs
            win = lambda race: sum(any(n == race and k == 1 for _, n, k in r["sprace"]) for r in rs) / len(rs)  # noqa: E731
            lv = "/".join(f"{statistics.mean(r['levels'][i] for r in done):.1f}" for i in range(3))
            print(f"  {name:<20}{sum(bool(r['gm_won']) for r in rs) / len(rs):>7.0%}{win('GUR'):>6.0%}{win('WBC'):>6.0%}"
                  f"{win('SWBC'):>6.0%}{statistics.mean(r['wisdom_uses'] for r in done):>8.1f}"
                  f"{statistics.mean(r['fragments'] for r in done):>7.1f}  {lv}")
        print("  GMwin / GUR / WBC / SWBC = share of ALL careers that WON the GM final / each special race.")
    best = max(scores, key=scores.get)
    print(f"\nBest: {best} (highest score: {scores[best]:.0f}).")
    print("Build = stats scored against the policy targets (worth full weight up to the target, a quarter after);"
          "\nStatPts = the stats' part of Score alone, without the skills' 5,000 to 6,000 points: do not compare it with a rank."
          "\nSc.p10 / Sc.p90 = the Score one career in ten stays under / goes over. Unspent SP is in none of them.")


def random_policy(rng: random.Random, base: dict) -> dict:
    """A random point in the policy space around `base` (knobs as in BASE). What only pays in races (pre_sta, the
    learned player's "lost") stays the base's: search() screens without races. Sweep those with races on."""
    if base.get("objective") == "value":  # the learned player: scale some of its weights
        return {**base, "value_mul": {k: round(2 ** rng.gauss(0, .5), 2) for k in VNAMES if k != "lost" and rng.random() < .4}}
    return {**base,
            "objective": rng.choice(("targets", "rating")),
            "rest_at": rng.randrange(25, 60, 5), "max_fail": rng.randrange(5, 45, 5),
            "low_gap": rng.choice((0, 50, 100, 150)), "low_fail": rng.choice((5, 10, 15, 20)),
            "steer": rng.choice((0, 10, 20, 40)),
            "outing_mood": rng.choice((1, 2, 3)), "anc_target": rng.choice((24, 36, 48, 60)),
            "anc_slack": rng.choice((0, 2, 4, 8)), "rank_w": rng.choice((0, 0.15, 0.3, 0.6)),
            "hint_v": rng.choice((0, 4, 8, 16)), "bond": rng.choice((0, 1.5, 3, 6, 9, 15)),
            "bond_until": rng.choice((24, 36, 48, 60)), "sp": rng.choice((0, 0.15, 0.3, 0.6)),
            "fail_cost": rng.choice((10, 30, 60, 100)), "skill_eff": rng.choice((0.1, 0.25, 0.5, 1.0)),
            "skills": rng.choice(("races", "races", "final")),
            "targets": {k: rng.randrange(lo, hi, 50) for k, (lo, hi) in
                        {"speed": (900, 1450), "stamina": (400, 1100), "power": (600, 1350),
                         "guts": (250, 900), "wiz": (300, 1250)}.items()},
            "weights": {k: round(rng.uniform(0.5, 2.0), 2) for k in STATS}}


def search(cfg: dict, base: dict, a, sim_races: bool) -> None:
    """Random search with successive halving: a.search policies play a.n careers on the same seeds WITHOUT races
    (6x faster), the worse half is dropped, the rest play a.n more, and so on until 8 are left; those (and the
    base) play 4 x a.n fresh careers with races, then the winner meets the base on 16 x a.n fresh ones (the
    number to quote: the earlier stages pick whoever got lucky too). Maximises the expected rank score (stats +
    skills), or with --rank the chance of reaching that rank. ponytail: plain random candidates; a smarter
    proposer only if this stops finding better."""
    rng = random.Random(a.seed)
    cands = {"base": base, **{f"p{i:03}": random_policy(rng, base) for i in range(a.search)}}

    out_dir = Path(tempfile.gettempdir()) / "umaps_career_sim"

    key = hashlib.sha1(json.dumps([cfg, base, a.rank, sim_races, STRICT_GOALS, code_key()], sort_keys=True).encode()).hexdigest()[:8]
    bar = RANKS.get(a.rank or "")
    metric = (lambda r: reached(r, bar)) if bar else (lambda r: r["score"])
    fmt = (lambda m: f"{m:.1%}") if bar else (lambda m: f"{m:.0f}")

    ex = ProcessPoolExecutor(a.workers, initializer=boot)  # one for all the stages: starting it costs a second each

    def batch(pols, n, seed0, races=sim_races):
        # ponytail: a stage's results are saved whole, so a run killed mid-stage redoes that stage only
        saved = out_dir / f"search_{a.seed}_{a.search}x{a.n}_{seed0}_{n}_{int(races)}_{CALIB_KEY}_{key}.json"
        if saved.exists():
            print(f"  loaded {saved.name}", flush=True)
            return {k: [{**r, "trained": {int(b): x for b, x in r["trained"].items()}} for r in rs]  # JSON made the ids text
                    for k, rs in json.loads(saved.read_text()).items()}
        jobs = [(cfg, P, seed0 + i, races, STRICT_GOALS) for P in pols.values() for i in range(n)]
        t = time.time()
        out = list(ex.map(run_one, jobs, chunksize=2))
        print(f"  {len(jobs)} careers in {time.time() - t:.0f}s", flush=True)
        res = {name: out[i * n:(i + 1) * n] for i, name in enumerate(pols)}
        saved.write_text(json.dumps(res))
        return res

    def score(rs):
        return mean_se([metric(r) for r in rs])

    print(f"Stage 1: {len(cands)} policies, {a.n} careers each on shared seeds without races, the worse half dropped each round"
          + (f", by the chance of {a.rank}" if bar else ""), flush=True)
    r1, alive, seed = {k: [] for k in cands}, list(cands), a.seed * 100_000
    while True:
        for k, rs in batch({k: cands[k] for k in alive}, a.n, seed, False).items():
            r1[k] += rs
        seed += a.n
        ranked = sorted((k for k in alive if k != "base"), key=lambda k: -score(r1[k])[0])
        if len(ranked) <= 8:
            break
        alive = ["base", *ranked[:max(8, len(ranked) // 2)]]
        print(f"  {len(alive)} left after {len(r1['base'])} careers each; best " + ", ".join(f"{k} {fmt(score(r1[k])[0])}" for k in alive[1:4])
              + f" | base {fmt(score(r1['base'])[0])}", flush=True)
    top = ranked[:8]
    print("  best:", ", ".join(f"{k} {fmt(score(r1[k])[0])}" for k in top), f"| base {fmt(score(r1['base'])[0])}", flush=True)
    finalists = {k: cands[k] for k in dict.fromkeys(["base", *top])}
    print(f"Stage 2: {len(finalists)} finalists x {4 * a.n} fresh careers{' with races' if sim_races else ''}", flush=True)
    r2 = batch(finalists, 4 * a.n, a.seed * 100_000 + 50_000)
    report(r2)
    print(f"\n{'Policy':<8}{'Score':>7}{'+/-se':>6}{'stage1':>7}  knobs")
    for k in sorted(r2, key=lambda k: -score(r2[k])[0]):
        m, se = score(r2[k])
        P = finalists[k]
        knobs = {x: P.get(x) for x in ("objective", "rest_at", "max_fail", "outing_mood", "bond", "bond_until",
                                       "sp", "fail_cost", "skills", "skill_eff", "rank_w", "hint_v",
                                       "anc_target", "anc_slack", "low_gap", "low_fail", "steer", "value_mul")}
        print(f"{k:<8}{fmt(m):>7}{fmt(se):>6}{fmt(score(r1[k])[0]):>7}  {json.dumps(knobs)}")
        if P["objective"] == "targets":
            print(f"{'':<28}targets {P['targets']}  weights {P['weights']}")
    best = max((k for k in r2 if k != "base"), key=lambda k: score(r2[k])[0])
    print(f"\nConfirmation: {best} against the base on {16 * a.n} fresh careers", flush=True)
    r3 = batch({"base": base, best: finalists[best]}, 16 * a.n, a.seed * 100_000 + 70_000)
    d, se = mean_se([metric(x) - metric(y) for x, y in zip(r3[best], r3["base"])])
    print(f"  {best} - base = {'+' if d >= 0 else ''}{fmt(d)} +/- {fmt(se)}: " + ("better" if d > 2 * se else "worse" if d < -2 * se else "a tie, keep the base"))
    path = out_dir / f"search_{a.seed}.json"
    path.write_text(json.dumps({k: {"policy": finalists[k], "score": score(r2[k])} for k in r2}, indent=1))
    print(f"\nScore = the game's rank score (stats + skill grade values)"
          + (f"; ranked by the chance of {a.rank} ({bar:,}+)." if bar else ".")
          + f"\nFinalists' policies saved to {path} (use one with --set or career.json's \"policy\").")


def find_cards(text: str) -> None:
    g = boot()
    text = text.lower()
    for c in g.tf._CARDS:
        if text in (c.get("title") or "").lower():
            print(f"support {c['id']:>6}  {c['rarity']:<3} {c['type']:<8} {c['title']}")
    from app import master_data
    for r in master_data.query("SELECT c.id, t.text FROM card_data c JOIN text_data t "
                               "ON t.category=4 AND t.[index]=c.id"):
        if text in (r["text"] or "").lower():
            print(f"trainee {r['id']:>7}  {r['text']}")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("config", nargs="?")
    ap.add_argument("-n", type=int, default=40, help="careers per policy (default 40)")
    ap.add_argument("--policy", nargs="+", choices=list(POLICIES), help="policies to compare (default: all)")
    ap.add_argument("--set", nargs="+", default=[], metavar="KNOB=VALUE", help="override a policy knob")
    ap.add_argument("--sweep", metavar="KNOB=V1,V2,...", help="compare values of one knob on the first policy")
    ap.add_argument("--no-race-sim", action="store_true", help="assume every goal race is won (much faster)")
    ap.add_argument("--strict-goals", action=argparse.BooleanOptionalAction, default=True,
                    help="a lost goal race ends the career (real rule, default); --no-strict-goals plays on")
    ap.add_argument("--trace", action="store_true", help="play one career and print every turn")
    ap.add_argument("--advise-turn", type=int, help="Monte Carlo every option at this turn")
    ap.add_argument("--rollouts", type=int, default=24, help="rollouts per option for --advise-turn")
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--workers", type=int, default=min(os.cpu_count() or 1, 12))
    ap.add_argument("--search", type=int, metavar="N",
                    help="random-search N policies (-n careers each without races, the worse half dropped each round), "
                         "re-run the best 8 with 4x careers and races")
    ap.add_argument("--rank", choices=list(RANKS),
                    help="with --search: maximise the chance of reaching this rank (UG 19,600 / UF 23,900 / UE 28,800), not the mean score")
    ap.add_argument("--calibrate", metavar="MQA_LOG_DIR",
                    help="measure real (MQA career logs) minus simulated gains per turn into <config>.calib.json")
    ap.add_argument("--calib-all", action="store_true",
                    help="with --calibrate: every Grand Masters career, saved as the shared grandmasters.calib.json")
    ap.add_argument("--no-calib", action="store_true", help="ignore the calibration files")
    ap.add_argument("--find-card", metavar="TEXT")
    ap.add_argument("--skill-races", type=int, default=4, metavar="K",
                    help="seeds per reference race when measuring skill values (default 4)")
    ap.add_argument("--no-skill-measure", action="store_true",
                    help="value skills with the effect-size heuristic instead of race-engine measurements")
    ap.add_argument("--ps-config", action="store_true",
                    help="use server/client_config.json's career knobs (e.g. force_failure_rate) instead of real rules")
    a = ap.parse_args()
    if a.ps_config:
        os.environ["UMA_SIM_PS_CONFIG"] = "1"  # inherited by the worker processes
    sys.stdout.reconfigure(errors="replace")  # card titles carry symbols a Windows console can't print

    if a.find_card:
        return find_cards(a.find_card)
    if not a.config:
        ap.error("a career config is required (see the example in tools/career_example.json)")
    cfg = json.loads(Path(a.config).read_text(encoding="utf-8"))
    if int(cfg.get("scenario", 1)) == 5:
        os.environ["UMA_REGION"] = "jp"
    calib_out = SHARED_CALIB if a.calib_all else Path(a.config).with_suffix(".calib.json")
    calib = Path(a.config).with_suffix(".calib.json")
    if not calib.exists() and int(cfg.get("scenario", 1)) == 5:
        calib = SHARED_CALIB  # no calibration of this config's own: the one from every GM career
    if calib.exists() and not a.no_calib and not a.calibrate:
        os.environ["UMA_SIM_CALIB"] = str(calib)  # inherited by the workers; boot() loads it
        print(f"Calibrated with {calib.name} (real careers' extra gains per turn; --no-calib to skip)")
    boot()
    sim_races = not a.no_race_sim
    global STRICT_GOALS
    STRICT_GOALS = a.strict_goals

    def policy(name, extra=()):
        P = {**POLICIES[name], **(cfg.get("policy") or {})}  # already JSON values: no text round trip
        if a.policy and "objective" in POLICIES[name]:  # a player named on the command line is that player
            P["objective"] = POLICIES[name]["objective"]
        for kv in [*a.set, *extra]:
            k, v = kv.split("=", 1)
            P[k] = json.loads(v)
        return P

    names = a.policy or [n for n in POLICIES if GM or n not in GM_ONLY]
    if not GM and any(policy(n).get("objective") == "value" for n in names):
        sys.exit('the learned player ("value") only knows Grand Masters: use a config with "scenario": 5')
    if not a.no_skill_measure and any(
            policy(n).get("skill_value", "measured") == "measured" and policy(n).get("skills", "races") != "none"
            for n in names):
        measure_skills(cfg, a.skill_races, a.workers)
    if a.trace or a.advise_turn:
        boot()
        random.seed(a.seed)
        P = policy(names[0])
        st = new_career(cfg)
        st["seed"] = a.seed
        print(f"Policy {names[0]}: {P}\n")
        play(st, P, sim_races, until=(a.advise_turn - 1) if a.advise_turn else 78, trace=print)
        if not a.advise_turn:
            r = summary(st, P)
            print(f"\nFinal: " + " ".join(f"{k} {r[k]}" for k in STATS) + f"  score {r['final_score']} (stats {r['rating']} + skills {r['final_score'] - r['rating']})"
                  f"  SP {r['sp']}  chance of finishing {r['finish']:.0%}"
                  + (f"  goals lost: {r['goals_lost']} (first: {r['failed_goal']})" if r["failed_goal"] else ""))
            if GM:
                print(f"GM final {'WON' if r['gm_won'] else 'lost'}; special races {r['sprace']}; "
                      f"goddess levels {r['levels']}; {r['wisdom_uses']} wisdoms {r['wisdom_log']}; "
                      f"{r['fragments']} fragments")
            return
        if STRICT_GOALS and st["failed_goal"]:
            sys.exit("career failed a goal before that turn; try another --seed")
        look = play({**copy.deepcopy(st), "advise": None}, P, sim_races, until=a.advise_turn)
        if "board" not in look:
            sys.exit(f"turn {a.advise_turn} is a goal race: nothing to choose")
        opts, own = look["board"]
        print(f"\nTurn {a.advise_turn}: energy {look['ci']['vital']}, mood {look['ci']['motivation']}. "
              f"Playing each option out {a.rollouts}x with '{names[0]}' afterwards...")
        jobs = [(st, i, P, a.seed * 1000 + k, sim_races, STRICT_GOALS) for i in range(len(opts)) for k in range(a.rollouts)]
        with ProcessPoolExecutor(a.workers, initializer=boot) as ex:
            out = list(ex.map(rollout, jobs, chunksize=2))
        ranked = []
        for i, c in enumerate(opts):
            rs = out[i * a.rollouts:(i + 1) * a.rollouts]
            g = gains_of(c)
            what = LABEL[c["command_id"]] + ("" if c["command_type"] != 1 else
                   " " + "/".join(f"{k[:3]}+{g[k]}" for k in STATS if g.get(k)) + f" f{c['failure_rate']}%")
            ranked.append(([r["score"] for r in rs], what, statistics.mean(r["finish"] for r in rs)))
        ranked.sort(key=lambda x: -statistics.mean(x[0]))
        print(f"\n{'Option':<34}{'Score':>8}{'Finish':>8}{'behind the best':>22}")
        for xs, what, fin in ranked:
            d, se = mean_se([x - y for x, y in zip(xs, ranked[0][0])])
            print(f"{what:<34}{statistics.mean(xs):>8.0f}{fin:>8.1%}" + (f"{d:+.0f} +/- {se:.0f}".rjust(22) if xs is not ranked[0][0] else ""))
        print("\nOptions within about 2 x se of the best are a statistical tie; raise --rollouts to separate them.")
        print(f"\nPolicy '{names[0]}' would pick: {LABEL[own['command_id']]}")
        return

    if a.calibrate:
        return calibrate(cfg, a.calibrate, a, calib_out)
    if a.search:
        return search(cfg, policy(names[0]), a, sim_races)
    if a.sweep:
        knob, vals = a.sweep.split("=", 1)
        variants = {f"{names[0]} {knob}={v}": policy(names[0], [f"{knob}={v}"]) for v in vals.split(",")}
    else:
        variants = {n: policy(n) for n in names}
    jobs = [(cfg, P, a.seed * 100_000 + i, sim_races, STRICT_GOALS) for P in variants.values() for i in range(a.n)]
    print(f"{len(variants)} policies x {a.n} careers ({len(jobs)} total) on {a.workers} workers"
          f"{'' if sim_races else ', goal races assumed won'}...")
    with ProcessPoolExecutor(a.workers, initializer=boot) as ex:
        out = list(ex.map(run_one, jobs, chunksize=2))
    results = {name: out[i * a.n:(i + 1) * a.n] for i, name in enumerate(variants)}
    report(results)


if __name__ == "__main__":
    main()
