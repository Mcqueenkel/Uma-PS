"""One Champions Meeting race in the server's exact race engine, always with Global data.
Runs its own engine process, so it works next to a Grand Masters career simulation (JP data)."""
import atexit, json, os, subprocess, sys
from pathlib import Path

SERVER = Path(__file__).resolve().parents[1] / "server"
DUMP = Path(__file__).resolve().parent / "out/cm/global_master.json"
TABLES = ("skill_data", "skill_level_value", "race_proper_distance_rate", "race_proper_ground_rate",
          "race_proper_runningstyle_rate", "race_motivation_rate", "race_course_set_status",
          "race_single_mode_team_status", "race_track", "race_course_set", "race", "race_instance")
# Pisces Cup, 2026-12: champions_race_condition -> race_instance 600039 / race_condition 1
PISCES = dict(race_instance_id=600039, race_id=6039, course_set=10504, season=1, weather=1, ground_condition=1)
APT = ("proper_distance_short", "proper_distance_mile", "proper_distance_middle", "proper_distance_long",
       "proper_running_style_nige", "proper_running_style_senko", "proper_running_style_sashi",
       "proper_running_style_oikomi", "proper_ground_turf", "proper_ground_dirt")
_proc = None


def dump_master():
    """Run in a UMA_REGION=global process: the engine's tables, out of the installed Global client."""
    sys.path.insert(0, str(SERVER))
    from app import master_data as m
    DUMP.parent.mkdir(parents=True, exist_ok=True)
    DUMP.write_text(json.dumps({t: [dict(r) for r in m.query(f'SELECT * FROM "{t}"')] for t in TABLES}), encoding="utf-8")
    # only the cup's racecourse: all of them cost 1 GB of memory per engine process
    a = json.loads((SERVER / "data/race_param_define_global.json").read_text(encoding="utf-8"))
    track = f"/{m.query_one('SELECT race_track_id t FROM race_course_set WHERE id=?', (PISCES['course_set'],))['t']}/"
    a["lane_assets"] = {k: v for k, v in a["lane_assets"].items() if track in k}
    DUMP.with_name("assets.json").write_text(json.dumps(a), encoding="utf-8")
    cost = {r["id"]: r["need_skill_point"] for r in m.query(
        "SELECT s.id, n.need_skill_point FROM skill_data s JOIN single_mode_skill_need_point n ON n.id=s.id WHERE s.group_rate>0")}
    name = {r["index"]: r["text"] for r in m.query("SELECT [index], text FROM text_data WHERE category=47")}
    uma = {r["index"]: r["text"] for r in m.query("SELECT [index], text FROM text_data WHERE category=4")}
    (DUMP.parent / "global_names.json").write_text(json.dumps({"cost": cost, "skill": name, "uma": uma}), encoding="utf-8")


def engine():
    global _proc
    if _proc is None or _proc.poll() is not None:
        env = {k: v for k, v in os.environ.items() if not k.startswith("RX_")}
        exe = SERVER / "race_exact_rs/target/release" / ("race_exact_rs.exe" if os.name == "nt" else "race_exact_rs")
        _proc = subprocess.Popen([str(exe), "serve", "--master", str(DUMP), "--assets", str(DUMP.with_name("assets.json"))],
                                 stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, encoding="utf-8", env=env)
        atexit.register(_proc.kill)
    return _proc


def race(builds, seed, rng, course=PISCES, full=False):
    """Finish positions (0 = won) and raw times, in the order of `builds`. rng draws gates and moods:
    every runner's mood is random in a Champions Meeting."""
    n = len(builds)
    gate = rng.sample(range(n), n)  # gate[i] = the build starting from gate i
    moods = [rng.randint(1, 5) for _ in range(n)]
    pop = sorted(range(n), key=lambda i: -builds[i]["speed"])
    horses = []
    for g, i in enumerate(gate):
        b = builds[i]
        horses.append({"frame_order": g + 1, "speed": b["speed"], "stamina": b["stamina"], "pow": b["power"], "guts": b["guts"],
                       "wiz": b["wiz"], **{a: b[a] for a in APT}, "running_style": b["style"],
                       "motivation": b.get("mood", moods[i]), "chara_id": b["card"] // 100, "card_id": b["card"],
                       "viewer_id": b.get("team", i + 1), "popularity": pop.index(i) + 1,
                       "skill_array": [{"skill_id": s, "level": lv} for s, lv in b["skills"]]})
    spec = {"replay_sha": "live", "logged_seed": seed, "seed": seed, "seed_mode": "logged", "region": "global", "race_type": 9,
            **course, "horses": horses, "results_only": not full}
    p = engine()
    p.stdin.write(json.dumps(spec) + "\n")
    p.stdin.flush()
    r = json.loads(p.stdout.readline())
    if "error" in r:
        raise RuntimeError(r["error"])
    pos, t = [0] * n, [0.0] * n
    for g, x in enumerate(r["results"]):
        pos[gate[g]], t[gate[g]] = x["order"], x["raw_time"]
    return (pos, t, r) if full else (pos, t)


if __name__ == "__main__":
    if os.environ.get("UMA_REGION", "global") != "global":
        sys.exit("needs UMA_REGION=global")
    dump_master()
    import random, time
    b = dict(card=103102, speed=1200, stamina=900, power=1000, guts=700, wiz=1000, skills=[], **{a: 7 for a in APT})
    weak = {**b, "speed": 900, "style": 2}
    rng, t0, wins = random.Random(1), time.time(), [0] * 9
    for k in range(400):
        pos, t = race([{**b, "style": 1 + i % 4} for i in range(8)] + [weak], 5000 + k, rng)
        assert sorted(pos) == list(range(9)), pos
        wins[pos.index(0)] += 1
    print("wins (front, pace, late, end, x2, then a much slower one):", wins, f"{400 / (time.time() - t0):.0f} races/s", t)
    assert wins[8] < 10
