"""Career 3 Grand Live: song bonuses, concerts, beats, tokens, lessons and supporters against the real recordings."""
import collections as C
import copy
import random
from common import *
from app import career_events as CE, patch
from app.result_codes import refuse
from app.scenarios import grand_live as pkg
from app.scenarios.grand_live import endpoints, impl as gl, preview, producers as pr

s._npc_supporter_placements = lambda *a, **k: {}       # the recording says who stands where
TARGET = {1: "speed", 2: "stamina", 3: "power", 4: "guts", 5: "wiz", 30: "skill_point"}
SONGS = gl._song_bonuses()


def load():
    """[(ts, endpoint, request or None, reply or None)] in time order; only the fields the checks read."""
    out = []
    for path in glob.glob(str(LIB / "single_mode_live/*.jsonl")):
        name = os.path.basename(path).split(".")[0]
        if name in ("finish", "factor_select", "race_start"):
            continue
        for line in open(path, encoding="utf-8", errors="ignore"):
            try:
                p = json.loads(line)
            except ValueError:
                continue
            d = p.get("data") or {}
            if p.get("direction") == "REQ":
                q = d.get("payload") or d
                out.append((float(p["ts"]), name, {k: q.get(k) for k in (
                    "event_id", "choice_number", "square_id", "command_type", "command_id", "current_turn")}, None))
            elif isinstance(d.get("data"), dict) and d["data"].get("chara_info"):
                r = d["data"]
                r = r.get("single_mode_load_common") or r
                out.append((float(p["ts"]), name, None, {k: r.get(k) for k in (
                    "chara_info", "home_info", "live_data_set", "unchecked_event_array", "add_music")}))
            else:
                out.append((float(p["ts"]), name, None, None))
                if d.get("response_code", 1) != 1:
                    REFUSALS.append((d["response_code"], sorted(d), sorted(d["data_headers"]), d["data_headers"]["result_code"]))
    return sorted(out, key=lambda x: x[0])


REFUSALS = []
LOG = load()
REPLIES = [(name, r) for _ts, name, _q, r in LOG if r and r["live_data_set"]]


CAREERS = {}        # (card, start time) -> [(endpoint, request, reply)]; request None when the recording lacks it
_req = None
for _ts, _name, _q, _r in LOG:
    if _q:
        _req = (_name, _q)
        continue
    if _r and _r["live_data_set"]:
        CAREERS.setdefault((_r["chara_info"]["card_id"], _r["chara_info"]["start_time"]), []).append(
            (_name, _req[1] if _req and _req[0] == _name else None, _r))
    _req = None
STATS = ("speed", "stamina", "power", "guts", "wiz")
CI = REPLIES[0][1]["chara_info"]


def events(reply):
    return reply["unchecked_event_array"] or ()


def params(command):
    return {TARGET[p["target_type"]]: p["value"] for p in command["params_inc_dec_info_array"] if p["target_type"] in TARGET}


def song_rows():
    """Our training screen with the songs of that moment: home without them, their row apart, both exact."""
    seen, home_ok, home_n, row_ok, row_n = set(), 0, 0, 0, 0
    for _name, r in REPLIES:
        ci, home, ld = r["chara_info"], r["home_info"], r["live_data_set"]
        real = [c for c in (home or {}).get("command_info_array") or () if c["command_type"] == 1 and c["is_enable"]]
        if len(real) < 5 or not (ld["training_bonus_array"] or ld["effected_live_id_array"]):
            continue
        key = json.dumps([ci["card_id"], ci["start_time"], ci["turn"], real, ld["command_info_array"]])
        if key in seen:
            continue
        seen.add(key)
        sids = {c["position"] for c in ci["support_card_array"]}
        base = {c["command_id"]: s._CAMP_BASE_BY_ID.get(c["command_id"], c["command_id"]) for c in real}
        dist = {s._COMMAND_TO_TYPE[base[c["command_id"]]]: [p for p in c["training_partner_array"] if p in sids] for c in real}
        others = {base[c["command_id"]]: [p for p in c["training_partner_array"] if p not in sids] for c in real}
        s._place_unlocked_npcs = lambda *a, **k: {c: list(others.get(c, [])) for c in s.TRAINING_COMMAND_IDS}
        fs = {gl.STATE_KEY: {"training_bonus": {str(b["target_type"]): b["effect_value"] for b in ld["training_bonus_array"]},
                             "active_songs": ld["effected_live_id_array"], "unlocked": True}}
        ours = {c["command_id"]: params(c) for c in s._build_training_command_info(
            ci, home["command_info_array"], dist, turn=ci["turn"], camp=real[0]["command_id"] > 600,
            facility_levels={str(base[c["command_id"]]): c["level"] for c in real},
            support_card_levels=s._deck_support_card_levels(ci), training_bonus=s._training_bonus(fs, ci),
            friendship_bonus=s._friendship_bonus(fs, ci), full_state=fs)}
        rows = {c["command_id"]: params(c) for c in preview.command_info(fs, ci, home["command_info_array"])[0]}
        theirs = {c["command_id"]: params(c) for c in ld["command_info_array"]}
        for c in real:
            cid, h = c["command_id"], params(c)
            for k in set(h) | set(ours[cid]) | set(rows[cid]) | set(theirs[cid]):
                home_n += 1
                home_ok += h.get(k, 0) == ours[cid].get(k, 0)
                if k in rows[cid] or k in theirs[cid]:
                    row_n += 1
                    row_ok += rows[cid].get(k) == theirs[cid].get(k)
    check("songs: the home preview leaves them out", home_ok, home_n)
    check("songs: their own row, stat by stat", row_ok, row_n)


def grand_concert():
    """Turn 71 fixes the version, 3 songs make the great success, the trainee picks the ends beat, and what it all pays."""
    n = ids = states = ends = pays = 0
    for (card, _start), steps in CAREERS.items():
        first = next((i for i, x in enumerate(steps) if {1029, 1036} & set(x[2]["live_data_set"]["master_live_id_array"])), None)
        show = next((i for i, (name, _q, r) in enumerate(steps) if name == "live_start"
                     and [x["live_type"] for x in r["live_data_set"]["live_result_array"][:1]] == [10]), None)
        if not first or not show or show + 1 >= len(steps):
            continue
        # MQA keeps the newest four files per endpoint: older careers have lost the replies in between
        if steps[show + 1][0] != "check_event" or steps[first][2]["chara_info"]["turn"] - steps[first - 1][2]["chara_info"]["turn"] > 1:
            continue
        n += 1
        before, r, after = steps[first - 1][2], steps[show][2], steps[show + 1][2]
        fs = {gl.STATE_KEY: {"songs": list(before["live_data_set"]["master_live_id_array"]), "unlocked": True, "level": 1}}
        ci = copy.deepcopy(r["chara_info"])
        owned = gl.grant_girls_legend(fs, copy.deepcopy(ci))
        ids += owned in steps[first][2]["live_data_set"]["master_live_id_array"]
        fs[gl.STATE_KEY]["pending_songs"] = list(r["live_data_set"]["next_live_id_array"])
        states += gl.perform_live(fs, ci, 72)["result_state"] == r["live_data_set"]["live_result_array"][0]["result_state"]
        ends += endpoints._grand_concert_ends(fs, ci) == (events(r)[0]["event_id"], events(r)[0]["story_id"])
        gl.apply_live_payout(fs, ci)
        # The ends beat's own reply is mostly missing, so the next one can hold a training or a race on top:
        # the stat that moved least shows the concert alone.
        a, b, tips = r["chara_info"], after["chara_info"], lambda c: {(t["group_id"], t["rarity"]) for t in c["skill_tips_array"]}
        pays += min(b[k] - ci[k] for k in STATS if a[k] < a["max_" + k] - 20) == 0 and ci["fans"] == b["fans"] and tips(ci) <= tips(b)
    check("Our Song: which Girls' Legend U", ids, n)
    check("Grand Concert: result state", states, n)
    check("Grand Concert: ends beat", ends, n)
    check("Grand Concert: stats, fans and hint", pays, n, floor=97)     # one next reply moved all five stats again


def beats():
    """Every scheduled beat the real server played: ours on that turn has the same id, story, choices and character."""
    beat_ids = {b[0] for row in pr.GRAND_LIVE_BEATS.values() for b in row} | {pr.CLOSER_TOGETHER_WITHOUT[0]}
    ok, seen = 0, set()
    for career, steps in CAREERS.items():
        for _name, _q, r in steps:
            for e in events(r):
                if e["event_id"] not in beat_ids or (career, e["event_id"]) in seen:
                    continue
                seen.add((career, e["event_id"]))
                ci = r["chara_info"]
                fs = {gl.STATE_KEY: {"songs": r["live_data_set"]["master_live_id_array"]}}
                turn = ci["turn"] - (e["play_timing"] == 1)       # the tail of a turn's chain already shows the next one
                ours = [(x.event_id, x.story_id, len(x.choices), x.chara_id) for x in pr.grand_live_beats(
                    CE.Ctx(viewer_id=0, full_state=fs, career={}, chara_info=ci, turn=turn))]
                ours += [(*b[:3], 0) for b in pr.post_live_beats(turn)]
                hit = (e["event_id"], e["story_id"], len(e["event_contents_info"]["choice_array"]), e["chara_id"]) in ours
                ok += hit
                if not hit:
                    print("     beat", e["event_id"], "turn", turn, "ours", ours)
    check("scheduled beats: id, story, choices, character", ok, len(seen))


def grand_live_state(r):
    """Our saved state as one real reply shows it."""
    ld, perf = r["live_data_set"], r["live_data_set"]["live_performance_info"]
    return {gl.STATE_KEY: {
        "songs": list(ld["master_live_id_array"]), "pending_songs": list(ld["next_live_id_array"]), "unlocked": True, "level": 1,
        "tokens": {str(t): perf[n] for t, n in gl.PERF_NAMES.items()}, "token_cap": perf["max_dance"],
        "supporters": [m["chara_id"] for m in ld["evaluation_info_array"] or () if m["member_state"]]}}


def wallet(ci, ld):
    perf = ld["live_performance_info"]
    return ({k: ci[k] for k in STATS + ("skill_point", "vital", "motivation", "fans")}, [perf[n] for n in gl.PERF_NAMES.values()],
            sorted((t["group_id"], t["rarity"], t["level"]) for t in ci["skill_tips_array"]))


def payouts():
    """Every Grand Live event acknowledged with a reply on both sides pays the same: stats, SP, energy, mood, fans, tokens, hints."""
    tally = {}
    for career, steps in CAREERS.items():
        for (_n, _q, a), (name, q, b) in zip(steps, steps[1:]):
            eid = q["event_id"] if name == "check_event" and q else 0
            e = next((x for x in events(a) if x["event_id"] == eid), None)
            if not e or not 202000 < eid < 202101 or 202056 <= eid <= 202068 or eid in pr.CONCERT_ENDS_EVENTS:
                continue
            fs, ci = grand_live_state(a), copy.deepcopy(a["chara_info"])
            turn = ci["turn"] - (e["play_timing"] == 1)
            fs[gl.STATE_KEY].update(pool_roll={"turn": turn, "event_id": eid}, raise_cap_after_turn=turn)
            ctx = CE.Ctx(viewer_id=0, full_state=fs, career={}, chara_info=ci, turn=turn)
            for x in pr.grand_live_random_pool(ctx) + pr.grand_live_beats(ctx):
                if x.event_id == eid:
                    CE.emit(fs, x)
                    CE.resolve(fs, ci, eid, q["choice_number"])
            pr.apply_beat_rewards(fs, ci, eid)
            ours, theirs = wallet(ci, gl.build_live_data_set(fs, ci)), wallet(b["chara_info"], b["live_data_set"])
            good, n = tally.get(eid, (0, 0))
            tally[eid] = good + (ours == theirs), n + 1
            if ours != theirs:
                print("     pays", eid, "choice", q["choice_number"], "ours", [x for x in zip(ours[0], ours[0].values(), theirs[0].values()) if x[1] != x[2]],
                      ours[1:] if ours[1:] != theirs[1:] else "", theirs[1:] if ours[1:] != theirs[1:] else "")
    check("story events: what they pay", sum(x for x, _ in tally.values()), sum(n for _, n in tally.values()))


def stage():
    """Who is on the concert stage, row by row, and what the Director's and Light Hello's appraisals pay."""
    rows, n, seen, good, acks, scen = 0, 0, set(), 0, 0, pkg.GrandLive()
    for (card, start), steps in CAREERS.items():
        for (_n, _q, a), (name, q, b) in zip([steps[0]] + steps, steps):
            theirs = b["live_data_set"]["evaluation_info_array"]
            key = card, start, json.dumps(theirs)
            if theirs and key not in seen:
                seen.add(key)
                n += 1
                rows += [r for r in gl._live_members(b["chara_info"], grand_live_state(b))     # Darley Arabian came with an update
                         if start >= "2026-12" or r["target_id"] != gl.DARLEY_ARABIAN[0]] == theirs
            eid = q["event_id"] if name == "check_event" and q else 0
            who = next((t for t, tiers in scen.appraisal_events().items() if any(x[1] == eid for x in tiers)), None)
            if who in scen.sp_appraisers and eid in [e["event_id"] for e in events(a)]:
                before = s._bond_of(a["chara_info"], who)
                acks += 1
                good += s.single_mode_events.appraisal_for(who, before, scen.appraisal_events()) == (
                    eid, b["chara_info"]["skill_point"] - a["chara_info"]["skill_point"]) and s._bond_of(
                    b["chara_info"], who) == min(100, before + s.single_mode_events.appraisal_bond_gain(who))
    check("the stage: every row", rows, n)
    check("appraisals: event, SP and bond", good, acks)


def supporters():
    """Who joins on the concerts' "After" and "New Supporters!" beats: random members of our pool, up to the total."""
    names = names_n = totals = totals_n = 0
    for (card, _start), steps in CAREERS.items():
        ci, seen, count = steps[0][2]["chara_info"], set(), {}
        for _n, _q, r in steps:
            rows = [x for x in r["live_data_set"]["evaluation_info_array"] or () if x["member_state"]]
            count[r["chara_info"]["turn"]] = len(rows)
            seen |= {x["chara_id"] for x in rows if x["target_id"] > 1000}
        links = set(pr.SCENARIO_LINK_CHARAS)
        ours = {c for salt in range(1, 300) for c in pr.new_supporters(
            {gl.STATE_KEY: {"supporters": []}, CE.STATE_KEY: {CE.CAREER_SALT_KEY: salt}}, ci, 202037)}
        names += len((seen - links) & ours)
        names_n += len(seen - links)
        real = [next((count[t] for t in range(a + 11, a, -1) if t in count), None) for a in (24, 36, 48, 60)]
        if None not in real:
            totals_n += 1
            totals += tuple(real) in pr.SUPPORTER_TOTALS
    check("supporters: every random one is in our pool", names, names_n)
    check("supporters: how many stand after each concert", totals, totals_n)


LOOK = {"H": "hint level", "E": "energy size", "S": "a stat or Skill Points"}


def boards():
    """What the technique boards offer: category per slot, hint level, energy size, stat or Skill Points."""
    squares, bonuses = gl._squares(), gl._master_bonuses()

    def look(board):
        kinds = []
        for sid in board:
            (kind, v), *more = bonuses[squares[sid]["master_bonus_id"]]["gains"]
            kinds.append({2: ("H", v[2]), 3: ("E", v[0])}.get(kind, ("P", 0) if more else ("S", v[0] == 6)))
        return "".join(k for k, _v in kinds), kinds

    real, ours, sample = C.defaultdict(C.Counter), C.defaultdict(C.Counter), {}
    for _key, steps in CAREERS.items():
        last = None
        for _n, _q, r in steps:
            ld = r["live_data_set"]
            board = [x["square_id"] for x in sorted(ld["next_square_info_array"] or (), key=lambda x: x["square_num"])]
            if board and board != last and squares[board[0]]["type"] in gl.SQUARE_TECHNIQUE_TYPES:
                tier = gl._tier_for_segment(min(len(ld["live_result_array"] or ()) + 1, 5))
                shape, kinds = look(board)
                real[f"slots, {'no pairs yet' if tier == 1 else 'with pairs'}"][shape] += 1
                for k, v in kinds:
                    if k in LOOK:
                        real[f"{LOOK[k]}, tier {tier}"][v] += 1
                sample.setdefault(tier, []).append(r["chara_info"])
            last = board
    rng = random.Random(3)
    for tier, trainees in sample.items():
        for _i in range(20000):
            pools = gl._offered_squares({"lives_done": [0] * {1: 0, 2: 1, 3: 3}[tier]}, rng.choice(trainees))
            shape, kinds = look(gl._roll_technique_board(pools, rng))
            ours[f"slots, {'no pairs yet' if tier == 1 else 'with pairs'}"][shape] += 1
            for k, v in kinds:
                ours[f"{LOOK.get(k)}, tier {tier}"][v] += 1
    for name in sorted(real):
        mine = sum(ours[name].values())
        odds(f"lessons: {name}", real[name], {k: v / mine for k, v in ours[name].items()})


def lesson_pattern():
    """Every recorded lesson through our own board: songs or techniques next. Some careers miss a few lessons in the recording."""
    def board(r):
        return [x["square_id"] for x in sorted(r["live_data_set"]["next_square_info_array"] or (), key=lambda x: x["square_num"])]

    good = n = paid = paid_n = 0
    for _key, steps in CAREERS.items():
        st, last, old = {**gl._blank(), "unlocked": True, "token_cap": 999}, None, None
        complete = sum(name == "check_event" for name, _q, _r in steps) >= 100
        for name, q, r in steps:
            ci, now = dict(r["chara_info"]), board(r)
            if name == "live_start":
                gl.perform_live({gl.STATE_KEY: st}, ci, list(gl.LIVE_TURNS)[len(r["live_data_set"]["live_result_array"]) - 1])
            elif name == "master_square" and q and last and now and q["square_id"] in last:
                st.update(board=last, songs=[], tokens={str(t): 999 for t in gl.PERF_TYPES})
                mine = copy.deepcopy(old[1]["chara_info"])
                gl.apply_square(st, mine, q["square_id"])
                n += 1
                if complete and old[0] == "master_square":        # nothing happened in between
                    was, has = (x["live_data_set"]["live_performance_info"] for x in (old[1], r))
                    paid_n += 1
                    paid += all(mine[k] == ci[k] for k in (*STATS, "skill_point", "vital")) and all(
                        was[k] - has[k] == 999 - gl._tokens(st)[t] for t, k in gl.PERF_NAMES.items())
                good += gl._squares()[st["board"][0]]["type"] // gl.SQUARE_SONG_TYPE == gl._squares()[now[0]]["type"] // gl.SQUARE_SONG_TYPE
            last, old = now or last, (name, r)
    check("lessons: when the board turns to songs", good, n, 98)
    check("lessons: what they cost and pay", paid, paid_n)


def refusals():
    """A refused request: the shape of the reply, and a lesson that is not on the board."""
    good = 0
    for code, *shape in REFUSALS:
        ours = patch.patch_response(refuse(code), {"viewer_id": 1}, "")
        good += shape == [sorted(ours), sorted(ours["data_headers"]), ours["data_headers"]["result_code"]] and code == ours["response_code"]
    check("refusals: shape and code", good, len(REFUSALS))
    good = n = bought = 0
    for unlocked in (False, True):
        for sid in gl._squares():
            st = {**gl._blank(), "unlocked": unlocked, "token_cap": 200, "tokens": {str(t): 200 for t in gl.PERF_TYPES}}
            board = gl.ensure_board(st, random.Random(1), CI)
            try:
                gl.apply_square(st, dict(CI), sid)
                bought += 1
                good += unlocked and sid in board
            except ValueError:
                good += not (unlocked and sid in board)
            n += 1
    check("refusals: only a lesson on offer can be bought", good if bought == gl.BOARD_SIZE else 0, n)
    left = gl._SONG_UNLOCK[0][:2]
    st = {**gl._blank(), "techniques_since_song": 9, "songs": [x for x in gl._SONG_UNLOCK[0] if x not in left]}
    kinds = [gl._squares()[x]["type"] == gl.SQUARE_SONG_TYPE for x in gl.ensure_board(st, random.Random(1), CI)]
    check("lessons: the last two songs and a technique", kinds == [True, True, False], 1)


def odds(name, real, ours):
    """Counts of the real server against our probabilities: every cell within 3 standard errors."""
    n = sum(real.values())
    near = {k: abs(real.get(k, 0) - n * p) <= 3 * (n * p * (1 - p)) ** 0.5 + 1e-6 for k, p in ours.items()}
    for k in [k for k, good in near.items() if not good]:
        print(f"     {name}: {k} real {real.get(k, 0) / n:.3f} of {n}, ours {ours[k]:.3f}")
    check(name, sum(near.values()) if set(real) <= set(ours) else 0, len(near))


def tokens():
    """The training screen's tokens: how many colours and their value, none on a locked facility, and the colour odds."""
    seen, ok, n, locked, locked_n, first, other, rng = set(), 0, 0, 0, 0, C.Counter(), C.Counter(), random.Random(3)
    plus, links = C.Counter(), gl.link_chara_ids()
    chance, gl.LINK_SUPPORTER_CHANCE = gl.LINK_SUPPORTER_CHANCE, 0
    for name, r in REPLIES:
        ci, ld = r["chara_info"], r["live_data_set"]
        home = [c for c in (r["home_info"] or {}).get("command_info_array") or () if c["command_type"] == 1]
        key = ci["card_id"], ci["start_time"], ci["turn"]
        if ci["playing_state"] != 1 or len(home) < 5 or ci["turn"] < 5 or key in seen:
            continue            # until a turn's chain ends the reply still shows the screen before its training
        seen.add(key)
        ours = {c["command_id"]: c["performance_inc_dec_info_array"] for c in preview.command_info(
            {gl.STATE_KEY: {"unlocked": True}}, ci, home)[0]}
        for c, h in zip(ld["command_info_array"], home):
            theirs, mine = c["performance_inc_dec_info_array"], ours[c["command_id"]]
            if not any(x["is_enable"] for x in home):
                locked_n += 1
                locked += mine == theirs
                continue
            n += 1
            standing = len(links.intersection(h["training_partner_array"])) + (108 in h["training_partner_array"])
            extra = (theirs[0]["value"] - mine[0]["value"]) // 2
            ok += [x["value"] + 2 * extra for x in mine] == [x["value"] for x in theirs] and 0 <= extra <= standing
            plus["+2"] += extra
            plus["nothing"] += standing - extra
            facility = gl.CAMP_BASE.get(c["command_id"], c["command_id"])
            kinds = [x["performance_type"] for x in theirs]
            first[facility, kinds[0]] += 1
            if len(kinds) == 2:
                other[facility, *kinds] += 1
    gl.LINK_SUPPORTER_CHANCE = chance
    check("tokens: colours and value", ok, n)
    odds("tokens: a link supporter's +2", plus, {"+2": chance, "nothing": 1 - chance})
    check("tokens: none on a locked facility", locked, locked_n)
    for name, real, rainbow in (("tokens: colour odds", first, False), ("tokens: the pair of a friendship training", other, True)):
        share = C.Counter(k[0] for k in real.elements())
        ours = C.Counter()
        for facility in share:
            for _ in range(20000):
                ours[facility, *gl._roll_token_types(facility, rainbow, rng)] += share[facility] / sum(share.values()) / 20000
        odds(name, real, ours)


def support_songs():
    """Songs that raise the Specialty Rate and the support chain events: how often a card stands on her own facility, how often a chain goes on."""
    tf, scen = s.training_formula, pkg.GrandLive()
    own, own_n, want, spread, events_at, share = 0, 0, 0.0, 0.0, C.Counter(), C.Counter()
    for _key, steps in CAREERS.items():
        turns, left, started = {}, {}, set()
        for _n, _q, r in steps:
            turns.setdefault(r["chara_info"]["turn"], []).append(r)
        complete = sum(n == "check_event" for n, _q, _r in steps) >= 100
        for turn in sorted(turns):
            first = turns[turn][0]
            state = {gl.STATE_KEY: {"active_songs": first["live_data_set"]["effected_live_id_array"] or []}}
            screen = next((r for r in turns[turn] if r["chara_info"]["playing_state"] == 1), None)
            home = [c for c in ((screen or {}).get("home_info") or {}).get("command_info_array") or () if c["command_type"] == 1]
            if len(home) >= 5 and all(c["is_enable"] for c in home) and home[0]["command_id"] < 600:
                ci, levels = screen["chara_info"], s._deck_support_card_levels(screen["chara_info"])
                stands = {p: s.TRAINING_COMMAND_IDS.index(c["command_id"]) for c in home for p in c["training_partner_array"]}
                bonus = scen.specialty_bonus(state)
                for card in ci["support_card_array"]:
                    sid, kind = card["support_card_id"], tf.card_type_index(card["support_card_id"])
                    if kind is None or not bonus:
                        continue
                    weight = 100 + bonus + tf.master_effect(sid, tf.EFFECT_SPECIALTY_PRIORITY, levels.get(sid)) + (tf.unique_effect(
                        sid, tf.EFFECT_SPECIALTY_PRIORITY, level=levels[sid], bond=s._bond_of(ci, card["position"])) if levels.get(sid) else 0)
                    p = weight / (weight + 450)
                    want, spread, own_n = want + p, spread + p * (1 - p), own_n + 1
                    own += stands.get(card["position"]) == kind
            if not complete:
                continue
            for card in first["chara_info"]["support_card_array"] if not left else ():
                left[card["support_card_id"]] = {sid for sid, _t, _e in s.event_engine.support_events(card["support_card_id"])[0]}
            pending = sum(bool(x) for x in left.values())
            now = {e["story_id"] for r in turns[turn] for e in events(r)}
            hits = [sid for x in left.values() for sid in x & now]
            left = {c: x - now for c, x in left.items()}
            if 4 <= turn <= s._CHAIN_STOP_TURN and turn - 1 in turns and not s._is_camp_turn(turn) and turn not in s._CALENDAR_TURNS[3]:
                songs = gl.live_bonuses(state)["support_event"]
                events_at[songs] += len(hits)
                share[songs] += s._global_chain_chance(pending) * (1 + scen.support_chain_rate_pct(state) / 100)
    check(f"songs: Specialty Rate, {own} of {own_n} on their own facility, ours {want:.0f}", abs(own - want) <= 3 * spread ** 0.5, 1)
    odds("songs: support chain events by rate songs", events_at, {k: v / sum(share.values()) for k, v in share.items()})


def one_facility():
    """The day Gold Ship picks the training: the reply that ends her story closes four facilities and names them."""
    real = [r["home_info"] for _n, r in REPLIES if (r["home_info"] or {}).get("disable_command_id_array") and r["chara_info"]["playing_state"] == 1]
    ok = 0
    for home in real:
        ours = {"command_info_array": [{**c, "is_enable": 1} for c in home["command_info_array"]]}
        closed = s._open_one_facility(ours)
        for h, ids in ((home, home["disable_command_id_array"]), (ours, closed)):
            shut = sorted(c["command_id"] for c in h["command_info_array"] if c["command_type"] == 1 and not c["is_enable"])
            ok += len(shut) == 4 and shut == ids
    if real:        # MQA keeps the newest four files per endpoint
        check("Gold Ship's pick: one facility stays open, the others are named", ok, 2 * len(real))


if __name__ == "__main__":
    song_rows()
    grand_concert()
    beats()
    payouts()
    stage()
    supporters()
    boards()
    lesson_pattern()
    refusals()
    support_songs()
    tokens()
    one_facility()
    done()
