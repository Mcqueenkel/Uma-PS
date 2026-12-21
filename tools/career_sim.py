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

Not modelled (so absolute numbers run low; comparisons between policies are
still fair): random/support story events, inheritance when "parents" is left out,
the paid JP two-roll inspiration pick (one roll, as a free account), voluntary
races, fan goals, and conditions other than the failure ones; the goddess
card's own story chain in Grand Masters.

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
"""

from __future__ import annotations

import argparse
import copy
import functools
import hashlib
import json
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
# identical in every career; energy = the uncapped ones, 020's is capped at >= 10). The 390 command
# itself pays only +1 mood. (spd, sta, pow, gut, wit, energy, SP, hints)
ANCESTOR_PAY = {6: (12, 0, 0, 0, 12, 32, 0, (200682, 200992)),   # 1st, Godolphin 9041 (21076)
                7: (0, 8, 8, 8, 0, 32, 0, (201702, 200742)),     # 2nd, Byerley 9042 (21077)
                5: (0, 0, 0, 0, 0, 45, 24, (201591, 200362)),    # 3rd, Darley 9040 (21075)
                20: (24, 0, 0, 0, 24, 20, 0, ()),               # 21078
                21: (9, 9, 9, 9, 9, 0, 36, ((202551, 3),))}     # 21079, then grants Pure Passion
FIRST_MEETING = (3, 3, 3, 3, 3, 10)  # 830137001: stats, energy
UNLOCK_PAY = (6, 6, 6, 6, 6, 12)     # 830137002, the outing unlock (+ Pure Passion): stats, SP
NEW_YEAR_PAY = (36, 20, ((201571, 1), (202551, 3)))  # 830137032 arriving at T25, if unlocked: SP, energy, hints
MAX_VITAL_PAY = {7: 4}               # 830137007 also raises max energy (13/13 real careers)
ANCESTOR_ORDER = (9041, 9042, 9040)  # the real order (#1 Godolphin in 94% of careers)

# Decision policies. Each is a set of knobs for one rule (see choose()):
#   outing_mood  go on an outing when mood (1 awful .. 5 great) is at or below this
#   rest_at      rest when energy is below this ...
#   max_fail     ... or when the best training's failure % is above this
#   bond         value of +bond on a card not yet at 80 (rainbow), until turn bond_until
#   sp           value of 1 skill point
#   fail_cost    value a failed training is assumed to cost
#   objective    "targets": a stat point is worth its weight until the stat reaches its target,
#                a quarter of that after (race-ready build); "rating": the game's rank score
#   targets / weights   per-stat, for "targets" (override in career.json's "policy")
#   skills       "races": before every race buy skills worth >= skill_eff stat points per SP, then
#                spend everything before the last race; "final": only before the last race; "none"
#   awakening    the trainee card's awakening level (unlocks its own skills in the shop)
#   skill_value  "measured" (race-engine table, see measure_skills) or "heuristic" (skill_guess)
#   anc_target   Grand Masters: take the goddess outings left once this turn is reached (MQA's
#                OUTING_TARGET), and any time they'd replace a rest / plain outing or mood just dropped;
#                anc_slack: also when the free turns left before T72 are within this many of the outings
#                left; 0 = never take one
#   rank_w       stat points one rank-score point of a skill is worth when buying (the rank counts
#                every skill's grade, race use or not); 0 = race value only
#   hint_v       value of one skill-hint level when picking a support event's choice
#   pre_sta      stamina to have before a 2400 m goal race (Derby, Oaks), scaled by distance for longer ones
#                (Kikuka Sho 3000 m: x1.25): until that race, each stamina point below it is worth pre_sta_w
#                more (0 = off). Real 103102 careers race the
#                Derby at ~268 stamina and meet it 61/61; the sim's Derby wins 30% at 268, 82% at 368
#   wisdom       Grand Masters: "asap" uses a ready wisdom at once (measured best: a held wisdom blocks
#                new fragment offers); "smart" holds it for a turn it adds >= wisdom_min to the best
#                option, at most wisdom_hold turns
#   frag         Grand Masters: value of one knowledge fragment a training offers (x2 when doubled);
#                frag_g {"9040" Darley, "9041" Godolphin, "9042" Byerley}: extra for that goddess's colour
#   phases       per-year overrides of any knob above: {"1": {...}} junior T1-24, "2" classic, "3" senior
BASE = dict(pre_sta=0, pre_sta_w=2, rank_w=0.3, anc_target=36, anc_slack=4, hint_v=8, outing_mood=2, rest_at=35, max_fail=20, bond=3, bond_until=36, sp=0.3, fail_cost=30,
            wisdom="asap", wisdom_min=15, wisdom_hold=3, skills="races", skill_eff=0.25, awakening=5,
            skill_value="measured",
            objective="targets", targets={"speed": 1100, "stamina": 700, "power": 800, "guts": 350, "wiz": 500},
            weights={"speed": 1.3, "stamina": 1.0, "power": 1.0, "guts": 0.7, "wiz": 0.9})
POLICIES = {
    "balanced":   BASE,
    "rating":     {**BASE, "objective": "rating"},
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
GM_ONLY = {"wisdom_hold", "no_goddess_outings"}

G = None  # the server modules, loaded once per process by boot()
GM = False  # Grand Masters career (config "scenario": 5); set by boot() in every process


def boot():
    """Import the server's career code, isolated from any real save."""
    global G, GM, SKILL_RATIO, CALIB_KEY
    if G is not None:
        return G
    # main() sets UMA_REGION=jp for a Grand Masters config (JP-only scenario: JP master.mdb, JP rules);
    # the worker processes inherit it.
    GM = os.environ.get("UMA_REGION") == "jp"
    os.environ.setdefault("UMA_DATA_ROOT", str(Path(tempfile.gettempdir()) / "umaps_career_sim"))
    os.environ.setdefault("UMA_ADMIN_ENABLED", "0")
    if os.environ.get("UMA_SIM_CALIB"):
        raw = Path(os.environ["UMA_SIM_CALIB"]).read_text(encoding="utf-8")
        data = json.loads(raw)
        CALIB_KEY = hashlib.sha1(raw.encode()).hexdigest()[:8]
        CALIB.update(data["add"])
        STORY[:] = data.get("story") or []
        SKILL_RATIO = float(data.get("skill_ratio", 1.0))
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
    for name in ("_card_meta", "_unique_rows", "unique_params", "bond_gated_effect", "unique_effect", "level_cap_for", "card_level"):
        setattr(training_formula, name, functools.lru_cache(maxsize=None)(getattr(training_formula, name)))
    from app import event_engine
    from app.handlers import collection, conditions, pal_cards, single_mode_events, single_mode_team
    # speed only: every state copied here is plain JSON data, which marshal copies several times faster
    # no player is stored here, so skip asking the save file on every race
    from app import state as state_store
    if state_store.get_state("0") is None:
        state_store.get_state = lambda viewer_id: None
    import gc
    gc.freeze()  # what is loaded by now stays: don't walk it again and again
    gc.set_threshold(100_000, 20, 100)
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
        from app import scenarios
        from app.scenarios.venus import impl, master, producers
        G.scen, G.impl, G.M, G.prod = scenarios.get(5), impl, master, producers
    return G


# --- career state ------------------------------------------------------------

SPARK_GROUP = {"speed": 1, "stamina": 2, "power": 3, "guts": 4, "wit": 5, "turf": 11, "dirt": 12,
               "front": 21, "pace": 22, "late": 23, "end": 24, "short": 31, "mile": 32, "middle": 33, "long": 34}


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
                     "succession_chara_array": [{"position_id": pos, "card_id": int(g["card"]),
                                                 "factor_info_array": member(g)}
                                                for pos, g in zip((10, 20), p.get("grandparents") or ())]}
    return roster

def new_career(cfg: dict) -> dict:
    s = boot().s
    card = int(cfg["trainee"])
    rd = s._card_rarity_row(card, cfg.get("stars", 3))
    if rd is None:
        sys.exit(f"trainee card {card} not found in master.mdb (try --find-card)")
    deck = [d if isinstance(d, list) else [d, 4] for d in cfg["deck"]]
    scenario = int(cfg.get("scenario", 1))
    ci = {"card_id": card, "chara_id": card // 100, "rarity": int(cfg.get("stars", 3)), "scenario_id": scenario, "start_time": str(random.random()), "turn": 1, "vital": 100, "max_vital": 100,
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
    roster = lineage(cfg)
    s._roster_by_trained_id = lambda viewer_id: roster  # the sim's parents instead of a save's collection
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
            "cfg": cfg, "ancestor": 0, "passion_turns": 0, "goals": set()}


def rating(ci: dict) -> int:
    return boot().rating.get_rating([ci[k] for k in STATS])


def options(st: dict, dist=None) -> list:
    """The turn's enabled commands exactly as the server builds the training screen."""
    s = G.s
    ci, turn = st["ci"], st["ci"]["turn"]
    fs = st["fs"] if GM else None  # with full_state the scenario's own preview hooks run
    if GM:
        G.scen.settle(fs, ci)  # the fragment table empties on the command after a wisdom
    dist = dist or s._roll_distribution(ci, turn, salt=random.getrandbits(30), full_state=fs)
    cmds = s._build_training_command_info(
        ci, [], dist, turn=turn, facility_levels=s._facility_levels(st["cd"]), camp=s._is_camp_turn(turn),
        support_card_levels=s._deck_support_card_levels(ci), full_state=fs)
    st["cd"]["home_info"]["command_info_array"] = cmds  # the screen trained from (hint reveals read it)
    if GM:
        # Rolls this turn's goddess bonus line + fragment offers; exec_command pays the bonus on top.
        G.scen.command_info(fs, ci, cmds)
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
                ev.resolve_failure(ci, fail >= 80, 1, s._COMMAND_TRAINED_STAT[base])
            return "FAILED"
        st["rainbows"] += is_rainbow(ci, cmd)
        g = gains_of(cmd)
        for k in STATS:
            ci[k] = min(ci[f"max_{k}"], ci[k] + g.get(k, 0))
        ci["skill_point"] += g["sp"]
        ci["vital"] = max(0, min(ci["max_vital"], ci["vital"] + g["energy"]))
        for p in partners:
            s._set_bond(ci, p, min(100, s._bond_of(ci, p) + s.training_bond_gain(sids[p])))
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
    n = max(1, len(event.get("choices") or ()))
    best, best_v = 1, None
    for i in range(1, n + 1):  # try each choice on a copy; keep the most valuable
        trial = copy.deepcopy(ci)
        engine.apply_choice(trial, event, i, source_card_id=card, full_state=copy.deepcopy(st["fs"]))
        v = (rating(trial) - rating(ci) + P.get("sp", 0.3) * (trial["skill_point"] - ci["skill_point"])
             + 0.5 * (trial["vital"] - ci["vital"]) + 15 * (trial["motivation"] - ci["motivation"])
             + P.get("hint_v", 8) * hint_gain(tip_levels(ci), tip_levels(trial)))
        if best_v is None or v > best_v:
            best, best_v = i, v
    engine.apply_choice(ci, event, best, source_card_id=card, full_state=st["fs"])
    return f"event: {title} (choice {best}/{n})"


def finish_of(r: dict | None, pid) -> int:
    """The trainee's place. The server answers None when a race broke; that must not count as a win."""
    if not r or not r.get("player_finish_order"):
        raise RuntimeError(f"race program {pid} could not be simulated (see the server log)")
    return r["player_finish_order"]


def race_turn(st: dict, row: tuple, sim_races: bool) -> str:
    """A mandatory goal race: the real NPC field and race engine, then the goal check."""
    s = G.s
    ci = st["ci"]
    turn, _, _, need = row
    extra = (st.get("extra_races") or {}).get(turn)  # an optional race as a real career ran it: (program, placing)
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
        rank = finish_of(s._simulate_career_race(ci, 0, race["race_instance_id"], program_id=pid,
                                                 with_happy_meek=finals == 3), pid)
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
    reward = s._race_reward_for(ci, pid, finals, rank)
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
    if int(vs.get("card003_due") or 0) == turn:  # ponytail: the player's goddess pick is random here
        vs["card003_due"] = 0
        ev = G.prod.card_training_event(fs, ci, turn)
        i = random.randrange(3)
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


def wisdom_check(st: dict, P: dict, dist):
    """A ready wisdom: use it now or hold it? Returns (options for the turn, note)."""
    impl, ci = G.impl, st["ci"]
    opts = options(st, dist)
    vs = impl.state(st["fs"])
    if not impl.wisdom_ready(vs):
        return opts, None
    st.setdefault("wisdom_since", ci["turn"])
    use = P.get("random") or P.get("wisdom") == "asap" or ci["turn"] - st["wisdom_since"] >= P["wisdom_hold"]
    if not use:  # try it on a copy: does the wisdom's one-turn effect make this turn better?
        trial = copy.deepcopy(st)
        impl.use_wisdom(trial["fs"], trial["ci"], ci["turn"])
        use = turn_value(trial["ci"], options(trial, dist), P) - turn_value(ci, opts, P) >= P["wisdom_min"]
    if not use:
        return opts, None
    g = impl.use_wisdom(st["fs"], ci, ci["turn"])
    st.pop("wisdom_since")
    st["wisdom_log"].append((ci["turn"], g))
    return options(st, dist), f"wisdom: goddess {g} -> levels {dict(vs['levels'])}"


def turn_value(ci: dict, opts: list, P: dict) -> float:
    pick = choose(ci, opts, P)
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
    n = sum(len(f["factor_info_array"]) for f in roll["factors"])
    st["sparks"] += n
    eff = ", ".join(f"{e['type']} {e.get('skill_id', '')}+{e['value']}".replace(" +", "+") for e in roll["effects"])
    return (f"inspiration: {n} sparks{' (gold)' if roll['gold'] else ''}: {eff or 'nothing'}"
            + (f"; aptitude {roll['aptitudes']}" if roll["aptitudes"] else "")
            + (f"; caps {roll['caps']}" if roll["caps"] else ""))


# --- skills --------------------------------------------------------------------

def training_hints(st: dict, cid: int) -> None:
    """The support cards' '!' hints on the facility just trained (_build_hint_reveals)."""
    s, ci, fs = G.s, st["ci"], st["fs"]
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
        if table:
            MISSES.add(sid)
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


def shop(ci: dict, P: dict, style: int) -> list:
    """[(skill_id, total SP cost, marginal worth, [skills it replaces])] on sale now."""
    s = G.s
    owned = {x["skill_id"] for x in ci.get("skill_array") or ()}
    tips = {(t["group_id"], t["rarity"]): t.get("level", 0) for t in ci.get("skill_tips_array") or ()}
    ids = {sid for (g, rar) in tips for sid in tip_skills(g, rar)}
    ids |= set(awakening_skills(ci["card_id"], int(P.get("awakening", 5))))
    conds = ci.get("chara_effect_id_array") or ()
    out = []
    for sid in ids - owned:
        r = skill_row(sid)
        if not r or r["group_rate"] <= 0:
            continue
        group = [x for x in owned if (skill_row(x) or {}).get("group_id") == r["group_id"]]
        if any(tier(skill_row(x)) >= tier(r) for x in group):
            continue  # already own this or better
        cost = s._skill_purchase_cost(sid, tips, conds)
        if tier(r) > (1, 1) and not group:  # double-o / gold need the o bought first
            base = next((x for x in sorted(tip_skills(r["group_id"], 1), key=lambda x: tier(skill_row(x)))), None)
            if base and base != sid:
                cost += s._skill_purchase_cost(base, tips, conds)
        worth = skill_worth(ci, sid, style, P) - max((skill_worth(ci, x, style, P) for x in group), default=0)
        # its rank-score points (the game's count: SKILL_RATIO x grade_value), in stat-point equivalents
        worth += P.get("rank_w", 0) * SKILL_RATIO * (G.rating.get_skill_score([sid], ci) - G.rating.get_skill_score(group, ci))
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
        r = s._simulate_career_race(ci, 0, instance, program_id=pid)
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
        found.add(G.prod.GOOD_GROUND)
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


def measure_skills(cfg: dict, races: int, workers: int) -> None:
    """Measure every skill the career can be offered in the real race engine (cached), and
    point skill_worth -- in this process and the workers -- at the table."""
    ref = reference_horse(cfg)
    programs = reference_programs(cfg)
    style = G.s._player_running_style({}, ref)
    key = json.dumps([os.environ.get("UMA_REGION", "global"), cfg["trainee"], cfg.get("stars", 3), cfg["deck"],
                      cfg.get("parents"), (cfg.get("policy") or {}).get("awakening", BASE["awakening"]),
                      programs, [ref[k] for k in STATS], races, "probes-v3"], sort_keys=True)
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
    g = gains_of(cmd)
    if P["objective"] == "rating":
        after = dict(ci)
        for k in STATS:
            after[k] = min(ci[f"max_{k}"], ci[k] + g.get(k, 0))
        v = rating(after) - rating(ci)
    else:
        v = 0.0
        for k in STATS:
            room = max(0, P["targets"][k] - ci[k])
            gain = g.get(k, 0)
            v += P["weights"][k] * (min(gain, room) + 0.25 * max(0, gain - room))
    room = P.get("pre_sta", 0) * max((m for t, m in STA_GOALS if t >= ci["turn"]), default=0) - ci["stamina"]
    if room > 0:
        v += P.get("pre_sta_w", 2) * min(g.get("stamina", 0), room)
    v += P["sp"] * g["sp"]
    if ci["turn"] <= P["bond_until"]:
        sids = _pos_to_sid(ci)
        v += P["bond"] * sum(min(7, 80 - G.s._bond_of(ci, p)) / 7
                             for p in cmd["training_partner_array"] if p in sids and G.s._bond_of(ci, p) < 80)
    if GM and (P.get("frag") or P.get("frag_g")):
        v += frag_value(cmd, P)
    p = cmd["failure_rate"] / 100
    return (1 - p) * v - p * P["fail_cost"]


def frag_value(cmd: dict, P: dict) -> float:
    """frag per knowledge fragment the training offers (x2 when doubled), plus frag_g[goddess id]."""
    base = G.s._CAMP_BASE_BY_ID.get(cmd["command_id"], cmd["command_id"])
    for r in OFFERS:
        if r[0] == 1 and r[1] == base:
            return (1 + r[3]) * (P.get("frag", 0) + (P.get("frag_g") or {}).get(str(G.M.goddess_of(r[2])), 0))
    return 0.0


def choose(ci: dict, opts: list, P: dict):
    if P.get("random"):
        return random.choice(opts)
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
        z.append(sum(a * b for a, b in zip(w, f)))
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
        return wit if wit and ci["vital"] >= P["rest_at"] - 10 and value(ci, wit, P) > 10 else rest
    return best


# --- running careers -----------------------------------------------------------

STRICT_GOALS = False  # set by --strict-goals (the default): a lost goal ends the career, as in the real game
P_NOW, LAST_RACE_TURN = BASE, 78  # the policy playing, the career's last race (set by play())
OFFERS: list = []  # this turn's goddess fragment offers [command_type, command_id, spirit, boost] (set by play())
STA_GOALS: tuple = ()  # (turn, distance / 2400) of every 2400 m+ goal race (pre_sta), set by play()


def phase_policy(P: dict, turn: int) -> dict:
    """P with its "phases" overrides for the turn's year: {"1": {...}} junior T1-24, "2" classic T25-48,
    "3" senior T49 on (finals included)."""
    over = (P.get("phases") or {}).get(str(min(3, (turn - 1) // 24 + 1)))
    return {**P, **over} if over else P


def play(st: dict, P: dict, sim_races: bool, until: int = 78, trace=None) -> dict:
    s = G.s
    global P_NOW, LAST_RACE_TURN, STA_GOALS
    P0 = P_NOW = P
    goals = {row[0]: row for row in s._route_goal_rows(tuple(st["ci"]["route_race_id_array"]))}
    st["extra_races"] = {t: r for t, r in (st["cfg"].get("extra_races") or {}).items() if t not in goals}
    LAST_RACE_TURN = max(goals, default=78)
    st["goals"] = set(goals)
    dist = lambda t: s._program_race((s._race_for_turn(st["ci"], t, st["history"]) or {}).get("program_id")).get("distance") or 0  # noqa: E731
    STA_GOALS = tuple((t, d / 2400) for t in goals if (d := dist(t)) >= 2400)
    while st["ci"]["turn"] <= until and not (STRICT_GOALS and st["failed_goal"]):
        ci = st["ci"]
        turn = ci["turn"]
        P = P_NOW = phase_policy(P0, turn)
        note = inspiration(st)  # before `start`: calibration leaves inspiration out on both sides
        start, fails0, kind, preview = [ci[k] for k in STATS] + [ci["skill_point"], st["sp_spent"], tip_levels(ci), ci["vital"]], \
            st["fails"], "race", {}
        if note and trace:
            trace(f"      {note}")
        if P.get("model"):
            buy_speed_skills(st, P)
        if turn in goals or turn in st["extra_races"]:
            if GM:
                options(st)  # the race command's fragment offer is rolled with the screen
            note = race_turn(st, goals.get(turn) or (turn, 0, 0, 0), sim_races)
            support_event(st, P, after_race=True)
            if trace:
                if st.get("race_buys"):
                    trace(f"      skills: {', '.join(st['race_buys'])}")
                trace(f"T{turn:>2} RACE  {st['races'][-1][1]:<32} {note}")
            st["race_buys"] = []
        else:  # T24/48/72 too: MQA trains, then runs GUR / WBC / SWBC (gm_upkeep), 13/13 new real logs
            before = (ci["vital"], ci["motivation"])
            opts, wis = wisdom_check(st, P, None) if GM else (options(st), None)
            start[:5], start[5], start[8] = [ci[k] for k in STATS], ci["skill_point"], ci["vital"]  # after the wisdom
            if GM:
                OFFERS[:] = (G.impl.state(st["fs"]).get("offers") or {}).get("rows") or []
            pick = choose(ci, opts, {**P, "prev_mood": st.get("prev_mood", 0)})
            st["prev_mood"] = ci["motivation"]  # MQA compares with the mood at its previous decision
            note = apply(st, pick)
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
            for n in gm_upkeep(st, sim_races):
                if trace:
                    if st.get("race_buys"):
                        trace(f"      skills: {', '.join(st['race_buys'])}")
                        st["race_buys"] = []
                    trace(f"      {n}")
        if random.random() < UNIQUE_LEVEL_RATE.get(turn, 0):
            s._level_unique_skill(ci)
        if STORY:
            if "story" not in st:
                st["story"] = random.choice(STORY)
            for T, d, hints in st["story"]:
                if T == turn:
                    story_event(st, d, hints)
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


STORY: list = []  # real careers' trainee-story events, one list per career: (turn, gains, hint levels)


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
    return {**{k: ci[k] for k in STATS}, "rating": rating(ci), "score": rating(ci) + round(SKILL_RATIO * G.rating.get_skill_score(ci["skill_array"], ci)), "build": build_score(ci, P), "sp": ci["skill_point"],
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
    return summary(play(new_career(cfg), P, sim_races), P)


def rollout(job):
    """Advisor: apply one option at the given state, then play out the career."""
    global STRICT_GOALS
    st, cmd, P, seed, sim_races, STRICT_GOALS = job
    boot()
    random.seed(seed)
    st = copy.deepcopy(st)
    apply(st, cmd)
    support_event(st, P)
    st["ci"]["turn"] += 1
    return summary(play(st, P, sim_races), P)


# --- reports ---------------------------------------------------------------------

def pct(xs, q):
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(q * len(xs)))]


def report(results: dict) -> None:
    print(f"\n{'Policy':<26}{'AllGoals':>9}{'Lost':>6}{'Build':>7}{'Rating':>8}{'p10':>7}{'p90':>7}"
          + "".join(f"{k[:5]:>7}" for k in STATS)
          + f"{'SP':>6}{'Fail':>6}{'Rest':>6}{'Inf':>5}{'Rbow':>6}{'Evts':>6}{'Hint':>6}{'Skl':>5}")
    rows = []
    for name, rs in results.items():
        ok = sum(r["failed_goal"] is None for r in rs) / len(rs)
        lost = statistics.mean(r["goals_lost"] for r in rs)
        if STRICT_GOALS:  # a career cut short has no final build: average the finished ones
            rs = [r for r in rs if r["failed_goal"] is None] or rs
        ratings = [r["rating"] for r in rs]
        m = lambda k: statistics.mean(r[k] for r in rs)  # noqa: E731
        rows.append((-lost, m("build"), name))
        print(f"{name:<26}{ok:>8.0%}{lost:>6.1f}{m('build'):>7.0f}{statistics.mean(ratings):>8.0f}{pct(ratings, .1):>7}{pct(ratings, .9):>7}"
              + "".join(f"{m(k):>7.0f}" for k in STATS)
              + f"{m('sp'):>6.0f}{m('fails'):>6.1f}{m('rests'):>6.1f}{m('infirmary'):>5.1f}"
              + f"{m('rainbows'):>6.1f}{m('events'):>6.1f}{m('hints'):>6.1f}{m('skills'):>5.1f}")
    if STRICT_GOALS:
        print("\nA career stops at its first lost goal race; Build, Rating and the columns after them average "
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
    _, best_build, best = max(rows)
    print(f"\nBest: {best} (fewest goal races lost, then highest build score: {best_build:.0f}).")
    print("Build = stats scored against the policy targets (worth full weight up to the target, a quarter after);"
          "\nRating = the game's own rank score (rating_formula); unspent SP is in neither.")


def random_policy(rng: random.Random, base: dict) -> dict:
    """A random point in the policy space around `base` (knobs as in BASE)."""
    return {**base,
            "objective": rng.choice(("targets", "rating")),
            "rest_at": rng.randrange(10, 60, 5), "max_fail": rng.randrange(5, 45, 5),
            "outing_mood": rng.choice((1, 2, 3)), "anc_target": rng.choice((24, 36, 48, 60)),
            "anc_slack": rng.choice((0, 2, 4, 8)), "rank_w": rng.choice((0, 0.15, 0.3, 0.6)),
            "hint_v": rng.choice((0, 4, 8, 16)), "bond": rng.choice((0, 1.5, 3, 6, 9, 15)),
            "bond_until": rng.choice((24, 36, 48, 60)), "sp": rng.choice((0, 0.15, 0.3, 0.6)),
            "fail_cost": rng.choice((10, 30, 60, 100)), "skill_eff": rng.choice((0.1, 0.25, 0.5, 1.0)),
            "skills": rng.choice(("races", "races", "final")),
            "targets": {k: rng.randrange(lo, hi, 50) for k, (lo, hi) in
                        {"speed": (900, 1450), "stamina": (400, 1100), "power": (600, 1350),
                         "guts": (250, 900), "wiz": (300, 1250)}.items()},
            "weights": {k: round(rng.uniform(0.5, 2.0), 2) for k in STATS},
            "pre_sta": rng.choice((0, 250, 300, 350, 400, 450)), "pre_sta_w": rng.choice((1, 2, 4))}


def search(cfg: dict, base: dict, a, sim_races: bool) -> None:
    """Random search: a.search policies x a.n careers, then the best 8 (and the base) on 4x as many
    fresh careers, ranked by the game's rank score (stats + skills). ponytail: plain random search;
    swap in a smarter optimiser only if this one stops finding better policies."""
    rng = random.Random(a.seed)
    cands = {"base": base, **{f"p{i:03}": random_policy(rng, base) for i in range(a.search)}}

    out_dir = Path(tempfile.gettempdir()) / "umaps_career_sim"

    def batch(pols, n, seed0):
        # ponytail: a stage's results are saved whole, so a run killed mid-stage redoes that stage only
        saved = out_dir / f"search_{a.seed}_{a.search}x{a.n}_{seed0}_{n}_{CALIB_KEY}{'_strict' if STRICT_GOALS else ''}.json"
        if saved.exists():
            print(f"  loaded {saved.name}", flush=True)
            return json.loads(saved.read_text())
        jobs = [(cfg, P, seed0 + i, sim_races, STRICT_GOALS) for P in pols.values() for i in range(n)]
        t = time.time()
        with ProcessPoolExecutor(a.workers, initializer=boot) as ex:
            out = list(ex.map(run_one, jobs, chunksize=2))
        print(f"  {len(jobs)} careers in {time.time() - t:.0f}s", flush=True)
        res = {name: out[i * n:(i + 1) * n] for i, name in enumerate(pols)}
        saved.write_text(json.dumps(res))
        return res

    def score(rs):
        xs = [r["score"] for r in rs]
        return statistics.mean(xs), statistics.stdev(xs) / len(xs) ** .5 if len(xs) > 1 else 0

    print(f"Stage 1: {len(cands)} policies x {a.n} careers", flush=True)
    r1 = batch(cands, a.n, a.seed * 100_000)
    top = sorted(r1, key=lambda k: -score(r1[k])[0])[:8]
    print("  best:", ", ".join(f"{k} {score(r1[k])[0]:.0f}" for k in top), f"| base {score(r1['base'])[0]:.0f}", flush=True)
    finalists = {k: cands[k] for k in dict.fromkeys(["base", *top])}
    print(f"Stage 2: {len(finalists)} finalists x {4 * a.n} fresh careers", flush=True)
    r2 = batch(finalists, 4 * a.n, a.seed * 100_000 + 50_000)
    report(r2)
    print(f"\n{'Policy':<8}{'Score':>7}{'+/-se':>6}{'stage1':>7}  knobs")
    for k in sorted(r2, key=lambda k: -score(r2[k])[0]):
        m, se = score(r2[k])
        P = finalists[k]
        knobs = {x: P.get(x) for x in ("objective", "rest_at", "max_fail", "outing_mood", "bond", "bond_until",
                                       "sp", "fail_cost", "skills", "skill_eff", "rank_w", "hint_v",
                                       "anc_target", "anc_slack", "pre_sta", "pre_sta_w")}
        print(f"{k:<8}{m:>7.0f}{se:>6.0f}{score(r1[k])[0]:>7.0f}  {json.dumps(knobs)}")
        if P["objective"] == "targets":
            print(f"{'':<28}targets {P['targets']}  weights {P['weights']}")
    path = out_dir / f"search_{a.seed}.json"
    path.write_text(json.dumps({k: {"policy": finalists[k], "score": score(r2[k])} for k in r2}, indent=1))
    print(f"\nScore = the game's rank score (stats + skill grade values; the real one adds ~12% to the skill part)."
          f"\nFinalists' policies saved to {path} (use one with --set or career.json's \"policy\").")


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
                    help="random-search N policies (-n careers each), re-run the best 8 with 4x careers")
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
        for kv in [*a.set, *extra]:
            k, v = kv.split("=", 1)
            P[k] = json.loads(v)
        return P

    names = a.policy or [n for n in POLICIES if GM or n not in GM_ONLY]
    if not a.no_skill_measure and any(
            policy(n).get("skill_value", "measured") == "measured" and policy(n).get("skills", "races") != "none"
            for n in names):
        measure_skills(cfg, a.skill_races, a.workers)
    if a.trace or a.advise_turn:
        boot()
        random.seed(a.seed)
        P = policy(names[0])
        st = new_career(cfg)
        print(f"Policy {names[0]}: {P}\n")
        play(st, P, sim_races, until=(a.advise_turn - 1) if a.advise_turn else 78, trace=print)
        if a.trace and not a.advise_turn:
            r = summary(st, P)
            print(f"\nFinal: " + " ".join(f"{k} {r[k]}" for k in STATS) + f"  rating {r['rating']}  SP {r['sp']}"
                  + (f"  goals lost: {r['goals_lost']} (first: {r['failed_goal']})" if r["failed_goal"] else ""))
            if GM:
                print(f"GM final {'WON' if r['gm_won'] else 'lost'}; special races {r['sprace']}; "
                      f"goddess levels {r['levels']}; {r['wisdom_uses']} wisdoms {r['wisdom_log']}; "
                      f"{r['fragments']} fragments")
            return
        if STRICT_GOALS and st["failed_goal"]:
            sys.exit("career failed a goal before that turn; try another --seed")
        opts = options(st)
        print(f"\nTurn {a.advise_turn}: energy {st['ci']['vital']}, mood {st['ci']['motivation']}. "
              f"Playing each option out {a.rollouts}x with '{names[0]}' afterwards...")
        jobs = [(st, c, P, a.seed * 1000 + k, sim_races, STRICT_GOALS) for c in opts for k in range(a.rollouts)]
        with ProcessPoolExecutor(a.workers, initializer=boot) as ex:
            out = list(ex.map(rollout, jobs))
        print(f"\n{'Option':<34}{'Build':>8}{'+/-se':>7}{'Rating':>8}{'GoalsLost':>10}")
        ranked = []
        for i, c in enumerate(opts):
            rs = out[i * a.rollouts:(i + 1) * a.rollouts]
            rt = [r["build"] for r in rs]
            g = gains_of(c)
            what = LABEL[c["command_id"]] + ("" if c["command_type"] != 1 else
                   " " + "/".join(f"{k[:3]}+{g[k]}" for k in STATS if g.get(k)) + f" f{c['failure_rate']}%")
            ranked.append((-statistics.mean(r["goals_lost"] for r in rs), statistics.mean(rt), what,
                           statistics.stdev(rt) / len(rt) ** .5 if len(rt) > 1 else 0,
                           statistics.mean(r["rating"] for r in rs)))
        for lost, m, what, se, rt_mean in sorted(ranked, reverse=True):
            print(f"{what:<34}{m:>8.0f}{se:>7.0f}{rt_mean:>8.0f}{-lost:>10.2f}")
        print("\nOptions within about 2 x se of each other are a statistical tie; raise --rollouts to separate them.")
        print(f"\nPolicy '{names[0]}' would pick: {LABEL[choose(st['ci'], opts, P)['command_id']]}")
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
