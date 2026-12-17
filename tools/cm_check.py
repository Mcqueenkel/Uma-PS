"""The CM race (own engine process, one racecourse) must equal the server's own race: same runners, gates, moods, seed.
UMA_REGION=global python tools/cm_check.py"""
import random, sys
from pathlib import Path
T = Path(__file__).resolve().parent
sys.path[:0] = [str(T), str(T.parent / "server")]
import cm_race as cm
from app.simulation import race_exact_engine as e

r0 = random.Random(5)
SK = [200331, 200332, 200361, 200431, 200461, 200491, 200511, 200541, 200591, 201071, 201161, 201351, 201601]
bs = [dict(card=100101 + 100 * i, style=1 + i % 4, **{k: r0.randrange(400, 1500) for k in ("speed", "stamina", "power", "guts", "wiz")},
           **{a: r0.randint(5, 8) for a in cm.APT}, skills=[(x, 1) for x in r0.sample(SK, 6)]) for i in range(9)]
for seed in range(40):
    pos, t = cm.race(bs, seed, random.Random(seed))
    r = random.Random(seed)
    gate, mood = r.sample(range(9), 9), [r.randint(1, 5) for _ in bs]
    gates = [gate.index(i) for i in range(9)]
    hs = [{**{k: b[k] for k in ("speed", "stamina", "guts", "wiz", *cm.APT)}, "pow": b["power"], "running_style": b["style"], "motivation": mood[i],
           "card_id": b["card"], "viewer_id": i + 1, "skill_array": [{"skill_id": s, "level": lv} for s, lv in b["skills"]]} for i, b in enumerate(bs)]
    x = e.run_simulation(hs, 10504, 1, 1, 1, seed, gates, race_context={"race_instance_id": 600039})["results"]
    assert [q["finishOrder"] for q in x] == pos and [q["finishTimeRaw"] for q in x] == t, seed
print("40 of 40 races identical to the server's")
