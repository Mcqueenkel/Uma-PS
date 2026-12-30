"""Self-check of the career simulator's evaluation and Grand Masters rules: python -X utf8 tools/career_sim_check.py"""
import contextlib, io, json, os, random, sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
os.environ["UMA_REGION"] = "jp"
os.environ["UMA_SIM_CALIB"] = str(HERE / "grandmasters.calib.json")
sys.path.insert(0, str(HERE))
import career_sim as cs

cs.boot()
impl, M = cs.G.impl, cs.G.M
D, GO, B = M.GODDESSES


def wisdoms(colours):
    """Goddesses the wisdom of these eight fragments can be, over many careers' coins."""
    out = set()
    for salt in range(40):
        impl.rng_for = lambda fs, *parts: random.Random(f"{salt}{parts}")
        fs = {}
        for g in colours:
            impl.add_fragment(fs, M.spirit_id(g, 1), 1)
        out.add(impl.slot(impl.state(fs), M.WISDOM_SLOT)[0])
    return out


# the wisdom is fragment 1's or 5's goddess, whichever has more fragments; a tie is a coin
keep = impl.rng_for
assert wisdoms([D, B, B, B, GO, GO, B, B]) == {GO}      # Byerley has the most, but neither key slot
assert wisdoms([D, B, B, B, GO, B, B, B]) == {D, GO}
assert wisdoms([D, B, B, B, D, B, B, B]) == {D}
impl.rng_for = keep

vs = impl._blank()
assert cs.target_goddess(vs, 5) == GO and cs.target_goddess(vs, 30) == B and cs.target_goddess(vs, 45) == D
assert cs.steer_value(vs, 5, M.spirit_id(GO, 1), 1) == 1.0 and cs.steer_value(vs, 5, M.spirit_id(D, 1), 1) == 0.0

cfg = json.loads((HERE / "career_gm_mine.json").read_text(encoding="utf-8"))
P = {**cs.POLICIES["rating"], **cfg["policy"], "objective": "rating", "skill_value": "rank", "skills": "final"}

# a gold skill costs every tier below it that isn't owned (real purchases: 420 and 290 SP)
ci = cs.new_career(cfg)["ci"]
ci["skill_tips_array"] = [{"group_id": cs.skill_row(201253)["group_id"], "rarity": 2, "level": 0}]
price = lambda: next(c for sid, c, _, _ in cs.shop(ci, P, 1) if sid == 201253)  # noqa: E731
assert price() == 420, price()
ci["skill_array"] = ci["skill_array"] + [{"skill_id": 201252, "level": 1}]
assert price() == 290, price()
ci["skill_tips_array"].append({"group_id": cs.skill_row(201253)["group_id"], "rarity": 1, "level": 5})  # hints price the tiers below too
assert price() < 290, price()

# her own gold counts as the skill it evolves into (508 -> 633), 62 times in 70
assert cs.evolutions(103201)[201151] == 103201111
who = {**ci, "card_id": 103201, "proper_running_style_senko": 7}
assert cs.skill_points([201151], {**who, "card_id": 103102}) < cs.skill_points([201151], who) < cs.skill_points([103201111], who)

# same seed, same career; and two policies meet the same boards again after playing differently
boards, orig = {}, cs.options


def spy(st):
    boards.setdefault((name, st["ci"]["turn"]), st["salt"])
    return orig(st)


cs.options = spy
name = "a"; a = cs.run_one((cfg, P, 5, True, True))
# another trainee and deck in between: nothing a career memoises may leak into the next one
other = next(g["cfg"] for g in json.loads((HERE / "gm_real_targets.json").read_text(encoding="utf-8"))["groups"]
             if g["cfg"]["trainee"] != cfg["trainee"] and g["cfg"]["deck"] != cfg["deck"])
name = "x"; cs.run_one((other, cs.POLICIES["balanced"], 6, False, True))
name = "again"; again = cs.run_one((cfg, P, 5, True, True))
name = "b"; b = cs.run_one((cfg, {**P, "rest_at": 30, "bond": 0}, 5, True, True))
cs.options = orig
assert a == again and not cs.BOARD
assert a["trained"] != b["trained"]
assert all(boards["b", t] == s for (n, t), s in boards.items() if n == "a" and ("b", t) in boards)


def marks(P):
    cs.P_NOW = P
    return [c["tips_event_partner_array"] for c in cs.options(cs.new_career(cfg)) if c["command_type"] == 1]


# the "!" hint marks stay unrolled for a policy known not to read them, never for an objective boot() does not know
assert all(x is cs.LATER for x in marks(cs.BASE)) and all(isinstance(x, list) for x in marks({**cs.BASE, "objective": "new"}))
# --advise-turn's rollouts share the marks on the screen: they are rolled before a rollout gets its own future
shown, act = [], cs.apply
cs.apply = lambda st, cmd: (shown.append(cmd["tips_event_partner_array"]), act(st, cmd))[1]
cs.play({**cs.new_career(cfg), "advise": (0, 7)}, cs.BASE, False, until=1)
cs.apply = act
assert isinstance(shown[0], list), shown

# gm_calibrate keeps its worker processes from pass to pass: each career plays on the corrections of the pass it is in
import gm_calibrate, tempfile
keep, tmp = os.environ["UMA_SIM_CALIB"], Path(tempfile.mkdtemp()) / "calib.json"
os.environ["UMA_SIM_CALIB"], t13 = str(tmp), []
for add in ({}, {"all|0": [5.0] * 5}, {}):
    tmp.write_text(json.dumps({"add": add}), encoding="utf-8")
    t13.append(sum(gm_calibrate.play((cfg, P, 5))[0][0]))  # the five stats arriving at T13
os.environ["UMA_SIM_CALIB"] = keep
cs.load_calib()
assert t13[0] == t13[2] and t13[1] - t13[0] > 150, t13  # +5 a stat a turn for 12 turns

# a goal race lost for sure ends the career; one lost half the time weighs its score instead
real = cs.G.s._simulate_career_race
calls = [0]


def half(*a, **k):
    calls[0] += 1
    return {**real(*a, **k), "player_finish_order": 18 if calls[0] % 2 else 1}


cs.G.s._simulate_career_race = lambda *a, **k: {**real(*a, **k), "player_finish_order": 18}
dead = cs.run_one((cfg, P, 5, True, True))
assert dead["finish"] == 0 and dead["failed_goal"] and 0 < dead["score"] < 8000
cs.G.s._simulate_career_race = lambda *a, **k: {**real(*a, **k), "player_finish_order": 1 + (a[0]["turn"] == 78)}
final = cs.run_one((cfg, P, 5, True, True))
assert final["gm_won"] is False and final["finish"] == 1.0  # a lost GM final pays less, it doesn't end the career
tries = []
cs.G.s._simulate_career_race = lambda *a, **k: {**real(*a, **k), "player_finish_order": 1 + (
    a[0]["turn"] == 78 and len(tries.append(1) or tries) < 3)}
retried = cs.run_one((cfg, P, 5, True, True))
assert retried["gm_won"] is True and len(tries) == 3  # a lost final is run again, as MQA does, until it is won
cs.G.s._simulate_career_race = half
part = cs.run_one(({**cfg, "clocks": 0}, P, 5, True, True))
assert 0 < part["finish"] < 0.5 and part["failed_goal"] is None and part["score"] < part["final_score"]

# with a clock (the default) a goal won at the first run is run once; a lost first run is run twice more and the
# career goes on weighted by the retries' share of losses: first lost, one retry lost -> alive halves
runs, script = {}, set()


def scripted(*a, **k):
    n = runs[a[0]["turn"]] = runs.get(a[0]["turn"], 0) + 1
    return {**real(*a, **k), "player_finish_order": 18 if n in script else 1}


cs.G.s._simulate_career_race = scripted
won = cs.run_one((cfg, P, 5, True, True))
assert won["finish"] == 1.0 and set(runs.values()) == {1}, runs
script, runs = {1, 3}, {}
half = cs.run_one((cfg, P, 5, True, True))
cs.G.s._simulate_career_race = real
goals = [t for t, _, _, need in half["races"] if need]
assert goals and all(runs[t] == 3 for t in goals) and half["finish"] == 0.5 ** len(goals) and half["failed_goal"] is None, (runs, half["finish"])

# the advisor replays the turn with the option asked for, on that turn's own board (T30 used to crash)
random.seed(7)  # a career with fragment offers on T31, whatever the checks above drew
st = cs.new_career(cfg); st["seed"] = 5
cs.STRICT_GOALS = True
cs.play(st, P, True, until=29)
opts, _ = cs.play({**cs.copy.deepcopy(st), "advise": None}, P, True, until=30)["board"]
cs.G.s._roster_by_trained_id = None  # as in a fresh worker
r = [cs.rollout((st, i, P, 99, True, True)) for i in range(2)]
assert all(x["finish"] > 0 for x in r) and len(opts) > 2
# ... and every rollout meets a future of its own: next turn's fragment offers used to be the career's real ones
fut = [cs.play({**cs.copy.deepcopy(st), "advise": (0, k)}, P, False, until=31) for k in range(4)]
nxt = [impl.state(x["fs"])["offers"]["rows"] for x in fut]
assert len({str(x) for x in nxt if x}) > 1, nxt
assert len({str(x["story"]) for x in fut}) > 1  # ... and so were the story events to come

# the learned player: a weight is the file's number, or linear between its knots; it picks the option with the
# highest value; a rest is worth more the lower the energy and the same at any energy on T77 (the last command);
# a training is worth less the likelier it fails; the same seed gives the same career
d = json.loads(cs.VALUE_FILE.read_text(encoding="utf-8"))
sp, lost = cs.VNAMES.index("sp"), cs.VNAMES.index("lost")
assert cs.value_coef(3)[0][sp] == cs.value_coef(70)[0][sp] == d["W"]["sp"]
assert cs.value_coef(d["knots"][2])[0][lost] == d["W"]["lost"][2]
assert abs(cs.value_coef(31)[0][lost] - (d["W"]["lost"][2] + d["W"]["lost"][3]) / 2) < 1e-9  # knots 25 and 37
yr = d["year"]["sp"]  # ... times the year's factor: a choice on T24 is still the junior year's, one on T25 the classic year's
assert [round(cs.weights(t + 1, {})[0][sp] / d["W"]["sp"], 6) for t in (1, 24, 25, 48, 49, 77)] == [yr[0], yr[0], yr[1], yr[1], yr[2], yr[2]]
assert cs.weights(30, {})[0][lost] == cs.value_coef(30)[0][lost]  # the cost of a lost goal is no taste: it has no factor
V = {**P, "objective": "value"}
look = cs.play({**cs.copy.deepcopy(st), "advise": None}, V, False, until=30)
opts, pick = look["board"]
ci = look["ci"]
assert pick is max(opts, key=lambda c: cs.value(ci, c, V))
rest = next(c for c in opts if c["command_id"] == 701)
assert cs.value({**ci, "vital": 20}, rest, V) > cs.value({**ci, "vital": 90}, rest, V)
assert cs.value({**ci, "turn": 77, "vital": 20}, rest, V) == cs.value({**ci, "turn": 77, "vital": 90}, rest, V)
train = max((c for c in opts if c["command_type"] == 1), key=lambda c: cs.value(ci, c, V))
assert cs.value(ci, {**train, "failure_rate": 50}, V) < cs.value(ci, train, V)
assert cs.run_one((cfg, V, 5, False, True)) == cs.run_one((cfg, V, 5, False, True))
# a wisdom held back ("smart") leaves the career's own state for the turn's choice, not the trial copy's
held = cs.copy.deepcopy(st)
for _ in range(8):
    impl.add_fragment(held["fs"], M.spirit_id(GO, 1), 1)
_, note = cs.wisdom_check(held, {**V, "wisdom": "smart", "wisdom_min": 1e9})
assert note is None and cs.FS_NOW is held["fs"]
# the long goal races: the risk falls as stamina rises; with a 3200 m goal ahead a stamina training is worth more
# while stamina is short, and nothing extra once it is plenty; and a point of it is never worth less than waiting
cs.RISK_GOALS = ((56, 3200, 3),)
short, plenty = {**ci, "stamina": 250}, {**ci, "stamina": 1100}
assert cs.goal_risk(short, {}, V) > cs.goal_risk(short, {"stamina": 30}, V) > cs.goal_risk(plenty, {}, V)
sta = next(c for c in opts if c["command_id"] == 105)
pull = [cs.value(x, sta, V) for x in (short, plenty)]
cs.RISK_GOALS = ()
gain = cs.gains_of(sta)["stamina"] * (1 - sta["failure_rate"] / 100)
wait = cs.value_file()["risk"]["wait"]
assert pull[0] - cs.value(short, sta, V) >= .7 * wait * gain and abs(pull[1] - cs.value(plenty, sta, V)) < 1
# ... and the race engine still agrees with the table (refit it if this fails): Mejiro McQueen's Tenno Sho (Spring,
# 3200 m, to win) at stamina 400 against 800
mcq = next(g["cfg"] for g in json.loads((HERE / "gm_real_targets.json").read_text(encoding="utf-8"))["groups"]
           if g["cfg"]["trainee"] == 101301)
c2 = {**cs.new_career(mcq)["ci"], "turn": 56, "speed": 950, "power": 800, "guts": 450, "wiz": 850, "motivation": 4}
race = cs.G.s._race_for_turn(c2, 56, [])
row = cs.value_file()["risk"]["rows"]["3200"]
lost = {}
for sta_ in (400, 800):
    runs = []
    for k in range(10):
        random.seed(k)
        runs.append(cs.G.s._simulate_career_race({**c2, "stamina": sta_, "start_time": f"chk{k}"}, 0, race["race_instance_id"],
                                                 program_id=race["program_id"])["player_finish_order"] > 1)
    z = row[0] + row[4] + row[1] * sta_ + row[2] * c2["power"] + row[3] * c2["guts"]
    lost[sta_] = (sum(runs), 1 / (1 + 2.718281828 ** -z))
assert lost[400][0] >= 6 and lost[400][1] > .6 and lost[800][0] <= 2 and lost[800][1] < .1, lost
# the chance of a rank counts finished careers at or above its bar, a career by its chance of finishing
rs = [{"finish": 1.0, "final_score": 25000}, {"finish": 0.5, "final_score": 25000}, {"finish": 1.0, "final_score": 20000}]
assert cs.chance(rs, cs.RANKS["UF"])[0] == 0.5 and cs.chance(rs, cs.RANKS["UG"])[0] == 2.5 / 3
# each bar is the rank the game itself calls [UG] / [UF] / [UE] (a mission "finish with career rank [UF] or better" names its row)
from app import master_data  # noqa: E402
for letter, bar in cs.RANKS.items():
    assert {r["b"] for r in master_data.query(
        "SELECT k.min_value b FROM mission_data m JOIN single_mode_rank k ON k.id = m.condition_value_1 JOIN text_data t ON t.category = 67 "
        "AND t.[index] = m.id WHERE m.condition_type = 100004 AND t.text LIKE ?", (f"%[{letter}]%",))} == {bar}, letter

# a player named with --policy plays as itself, whatever player the config's own "policy" names
jobs = []


class Pool:
    __init__ = lambda self, *a, **k: None  # noqa: E731
    __enter__ = lambda self: self  # noqa: E731
    __exit__ = lambda self, *a: None  # noqa: E731

    def map(self, f, js, chunksize=1):
        jobs.extend(js)
        raise SystemExit


pool, cs.ProcessPoolExecutor = cs.ProcessPoolExecutor, Pool
sys.argv = ["career_sim.py", str(HERE / "career_gm_mine.json"), "--policy", "rating", "value", "-n", "1"]
try:
    cs.main()
except SystemExit:
    pass
assert [j[1]["objective"] for j in jobs] == ["rating", "value"] and jobs[0][1]["rest_at"] == cfg["policy"]["rest_at"]
# a search asked again reads its saved stages back (their facility ids came back as text and broke the report); one for a
# rank's chance or with another weight table plays its own (it used to take over the first one's finalists and scores)
Pool.map = lambda self, f, js, chunksize=1: jobs.extend(js) or [a] * len(js)
played, table = [], cs.VALUE_FILE
with cs.tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stdout(io.StringIO()):
    cs.tempfile.tempdir = tmp
    Path(tmp, "umaps_career_sim").mkdir()
    for rank, cs.VALUE_FILE in ((None, table), (None, table), ("UF", table), (None, HERE / "career_gm_mine.json")):
        jobs.clear()
        cs.search(cfg, V, cs.argparse.Namespace(search=9, n=1, seed=1, workers=1, rank=rank), False)
        played.append(len(jobs))
    cs.tempfile.tempdir, cs.VALUE_FILE = None, table
assert played[1] == 0 < min(played[0], *played[2:]), played
cs.ProcessPoolExecutor = pool

# a race off her route (a real career's optional race) pays its result story, not a goal reward
ci = st["ci"]
before, st["extra_races"] = (ci["vital"], ci["skill_point"], sum(ci[k] for k in cs.STATS)), {30: (624, 1)}
cs.race_turn(st, (30, 0, 0, 0), False)
got = (before[0] - ci["vital"], ci["skill_point"] - before[1], sum(ci[k] for k in cs.STATS) - before[2])
assert got[0] == 15 and 30 <= got[1] <= 90 and 0 < got[2] <= 20, got  # real wins: -14.8 energy, +57 SP, +12 stats

# her own story chapters are paid on their turns (real careers: 1211 of 1211 on these turns); the Japanese
# pages of 106601 and 110001 name them in Japanese only, and they resolve all the same
from app import career_branches
story, due = career_branches.chapter_stories(st["ci"]["chara_id"])[0]
assert story in st["chapters"] and due <= 30
c = cs.new_career(cfg)
total = lambda: sum(c["ci"][k] for k in cs.STATS) + c["ci"]["skill_point"]  # noqa: E731
t0 = total(); cs.chapters(c, P, due)
assert t0 < total() and story in c["chapters"]
# ... at the page's amounts: Byerley's level raises a support card's story, never hers (real: 36 of 36 where it would show)
gains = []
for lv in (0, 5):
    c = cs.new_career(cfg); impl.state(c["fs"])["levels"][str(B)] = lv
    t0 = total(); cs.chapters(c, P, due); gains.append(total() - t0)
assert gains[0] == gains[1] > 0, gains
# a fan or grade goal pays 3 to every stat and 20 SP times the race bonus on its deadline turn (100601: T24 and T60)
c, paid = cs.new_career({**cfg, "trainee": 100601}), []
for T in (23, 24, 60):
    t0 = total(); cs.chapters({**c, "chapters": {x for x, _ in career_branches.chapter_stories(1006)}}, P, T + 1); paid.append(total() - t0)
assert paid[0] == 0 and paid[1] == paid[2] >= 5 * 3 + 20, paid
assert all((cs.G.engine.resolve(x, cs.G.engine.event_title(x), 106601) or {}).get("choices")
           for x, _ in career_branches.chapter_stories(1066))

# a story that changes the goal races leaves them alone: play() reads them once (103201's T32 story hides its change
# in a mood branch, and left the next turn without a single command to choose)
c = cs.new_career({**cfg, "trainee": 103201}); c["ci"]["motivation"] = 3
route = list(c["ci"]["route_race_id_array"]); cs.chapters(c, P, 32)
assert 501032114 in c["chapters"] and c["ci"]["route_race_id_array"] == route

# Charming: +2 bond from training together (7 -> 9 in real careers)
c = cs.new_career(cfg); sids = cs._pos_to_sid(c["ci"]); bonds = []
pick = {**next(o for o in cs.options(c) if o["command_type"] == 1), "failure_rate": 0,
        "training_partner_array": [next(q for q, i in sids.items() if cs.G.s.training_bond_gain(i) == 7)]}
for held in ([], [8]):
    d = cs.copy.deepcopy(c); d["ci"]["chara_effect_id_array"] = held
    random.seed(1); cs.apply(d, pick); bonds.append(cs.G.s._bond_of(d["ci"], pick["training_partner_array"][0]))
assert bonds[1] - bonds[0] == 2, bonds

# a career's story events are those of a real one, of the same trainee n times in n + 3.5 when the logs hold n of hers
kept, cs.STORY[:] = cs.STORY[:], [[1, "hers"]] * 7 + [[2, "another's"]] * 63
hers = [sum(cs.recorded_stories(c) == "hers" for _ in range(4000)) / 4000 for c in (1, 3)]
assert abs(hers[0] - 0.70) < 0.04 and abs(hers[1] - 0.10) < 0.03, hers
cs.STORY[:] = kept

# spark rules measured on real careers (2026-12). Affinity: parent = pair(T,P) + pair(P,Q) + both her
# parents' values; grandparent = triple(T,P,G), 0 for the trainee's own character; +3 per G1 both ends of a
# link won, a race counted once however many of its saddle ids (Takarazuka Kinen is 14 and 147) they hold.
s = cs.G.s
fam = list(cs.lineage(cfg).values())
assert [a for _, _, a in s._lineage_affinity(1031, fam)] == [79, 14, 21, 58, 15, 0]
wins = {**cfg, "parents": [{**p, "wins": [14, 147], "grandparents": [{**g, "wins": [147]} for g in p["grandparents"]]}
                           for p in cfg["parents"]]}
assert [a for _, _, a in s._lineage_affinity(1031, list(cs.lineage(wins).values()))] == [88, 17, 24, 67, 18, 3]
# and the sim's inspiration really rolls on that family
seen, keep = [], s._lineage_affinity
s._lineage_affinity = lambda t, p: seen.append(p) or keep(t, p)
cs.inspiration({**cs.new_career(wins), "ci": {**st["ci"], "turn": 31}})
s._lineage_affinity = keep
assert seen and seen[0] == list(cs.lineage(wins).values())

# career-end roll: an evolved skill sparks as its gold (103102111 -> 200431, group 20043), a negative skill
# never (200013), a G1 won at its alternate course counts as that race (program 1071 is Takarazuka Kinen as
# race 1025 -> group 10012), and Grand Masters rolls its own spark (30005) only when the final was won
ci = {**st["ci"], "state": 3, "skill_array": [{"skill_id": 103102111}, {"skill_id": 200013}]}
hist = [{"program_id": 1071, "turn": 50, "result_rank": 1}, {"program_id": 1, "turn": 78, "result_rank": 1}]
rnd = random.random
random.random = lambda: 0.0
groups = lambda h: {f["factor_id"] // 100 for f in s._roll_career_factors(ci, h, {})}  # noqa: E731
won = groups(hist)
assert {20043, 10012, 30005, 103102} <= won and 20001 not in won and 30001 not in won, won
assert 30005 not in groups(hist[:1] + [{**hist[1], "result_rank": 2}])
random.random = lambda: 0.22            # a plain skill (20%) misses, its double-circle version (25%) sparks
ci["skill_array"] = [{"skill_id": 200012}]      # rarity 1, group_rate 1: the plain tier
assert 20001 not in groups([])
ci["skill_array"] = [{"skill_id": 200011}]      # rarity 1, group_rate 2: the double-circle tier
assert 20001 in groups([])
random.random = rnd
print("career_sim_check: ok")
