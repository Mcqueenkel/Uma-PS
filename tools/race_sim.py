"""Standalone race simulator: runs the server's own race engine
(server/app/simulation/race_engine, the same physics/skill code the PS uses as
its pure-Python fallback) outside the game, and prints the result or writes an
HTML replay.

    python tools/race_sim.py                          # demo field, one race
    python tools/race_sim.py field.json --runs 500    # win rates over 500 seeds
    python tools/race_sim.py field.json --html replay.html
    python tools/race_sim.py --list-courses

field.json:
    {"course": 10606, "ground": "good", "weather": "sunny", "season": "spring",
     "horses": [
       {"name": "Special Week", "speed": 1200, "stamina": 900, "power": 1000,
        "guts": 500, "wisdom": 900, "strategy": "pace",
        "distance": "A", "surface": "A", "style": "A", "mood": 2,
        "skills": ["100011", "200012"]}, ...]}

Strategy: front|pace|late|end|runaway (or Nige/Senkou/Sasi/Oikomi/Oonige).
Aptitudes S..G, mood -2..2 (2 = great). Skill ids are master.mdb skill ids.
"""

from __future__ import annotations

import argparse
import json
import logging
import random
import statistics
import sys
from pathlib import Path

SERVER = Path(__file__).resolve().parents[1] / "server"
sys.path.insert(0, str(SERVER))
logging.disable(logging.WARNING)  # the engine logs skipped skills; the summary reports them

from app.simulation.race_engine.race_runner import run_race  # noqa: E402

COURSES = json.loads((SERVER / "app/simulation/race_engine/data/course_data.json").read_text(encoding="utf-8"))
# ponytail: only the 10 JRA tracks + Ooi are named; other track ids print as numbers.
TRACKS = {10001: "Sapporo", 10002: "Hakodate", 10003: "Niigata", 10004: "Fukushima", 10005: "Nakayama",
          10006: "Tokyo", 10007: "Chukyo", 10008: "Kyoto", 10009: "Hanshin", 10010: "Kokura", 10101: "Ooi"}
STRATEGIES = {"front": "Nige", "pace": "Senkou", "late": "Sasi", "end": "Oikomi", "runaway": "Oonige"}
GROUND = {"good": 1, "yielding": 2, "soft": 3, "heavy": 4}
WEATHER = {"sunny": 1, "cloudy": 2, "rainy": 3, "snowy": 4}
SEASON = {"spring": 1, "summer": 2, "autumn": 3, "winter": 4, "sakura": 5}

DEMO = {"course": 10606, "horses": [
    {"name": f"{s.title()} {i}", "speed": 1100 + 40 * i, "stamina": 700 + 30 * i, "power": 900,
     "guts": 500, "wisdom": 800, "strategy": s}
    for i, s in enumerate(["front", "pace", "pace", "late", "late", "end", "end", "front", "pace"])]}


def course_label(cid) -> str:
    c = COURSES[str(cid)]
    surface = "Turf" if c["surface"] == 1 else "Dirt"
    return f"{TRACKS.get(c['raceTrackId'], c['raceTrackId'])} {surface} {c['distance']}m"


def build_spec(field: dict, seed: int) -> dict:
    if str(field["course"]) not in COURSES:
        sys.exit(f"unknown course {field['course']} (see --list-courses)")
    horses = []
    for i, h in enumerate(field["horses"]):
        strat = str(h.get("strategy", "pace"))
        horses.append({
            "speed": h["speed"], "stamina": h["stamina"], "power": h["power"],
            "guts": h["guts"], "wisdom": h["wisdom"],
            "strategy": STRATEGIES.get(strat.lower(), strat),
            "distanceAptitude": h.get("distance", "A"), "surfaceAptitude": h.get("surface", "A"),
            "strategyAptitude": h.get("style", "A"), "mood": h.get("mood", 2),
            "gateIndex": i, "skills": [str(s) for s in h.get("skills", [])],
        })
    return {"seed": seed, "courseId": int(field["course"]), "horses": horses,
            "groundCondition": GROUND[field.get("ground", "good")],
            "weather": WEATHER[field.get("weather", "sunny")],
            "season": SEASON[field.get("season", "spring")]}


def names(field: dict) -> list[str]:
    return [h.get("name") or f"#{i + 1}" for i, h in enumerate(field["horses"])]


def print_race(field: dict, r: dict) -> None:
    nm = names(field)
    print(f"{course_label(field['course'])}  seed {r['seed']}\n")
    print(f"{'Pos':>3}  {'Name':<20} {'Time':>8} {'Spurt@':>7}  Notes")
    for i in sorted(range(len(nm)), key=lambda i: r["results"][i]["finishOrder"]):
        res = r["results"][i]
        notes = [n for n, on in (("rushed", res["rushed"]), ("out of HP", res["hpOut"])) if on]
        if res["blockedFrontTime"] > 1:
            notes.append(f"blocked {res['blockedFrontTime']:.1f}s")
        spurt = f"{res['lastSpurtStartDistance']:.0f}m" if res["lastSpurtStartDistance"] > 0 else "-"
        print(f"{res['finishOrder'] + 1:>3}  {nm[i]:<20} {res['finishTimeRaw']:>8.2f} {spurt:>7}  {', '.join(notes)}")
    skills = [e for e in r["skillEvents"] if e["skillId"] != "kakari"]
    if skills:
        print("\nSkills activated:")
        for e in sorted(skills, key=lambda e: e["t"]):
            print(f"  {e['t']:6.1f}s  {nm[e['horseIndex']]:<20} {e['skillId']}")
    if r["skippedSkills"]:
        print(f"\nSkipped (engine can't build): {sorted({s['skillId'] for s in r['skippedSkills']})}")


def monte_carlo(field: dict, runs: int, seed: int) -> None:
    nm = names(field)
    wins, top3, times = [0] * len(nm), [0] * len(nm), [[] for _ in nm]
    rng = random.Random(seed)
    for k in range(runs):
        r = run_race(build_spec(field, rng.randrange(2**31)))
        for i, res in enumerate(r["results"]):
            wins[i] += res["finishOrder"] == 0
            top3[i] += res["finishOrder"] < 3
            times[i].append(res["finishTimeRaw"])
        print(f"\r  {k + 1}/{runs}", end="", file=sys.stderr)
    print(file=sys.stderr)
    print(f"{course_label(field['course'])}  {runs} races\n")
    print(f"{'Name':<20} {'Win%':>6} {'Top3%':>6} {'AvgTime':>8} {'Best':>7}")
    for i in sorted(range(len(nm)), key=lambda i: -wins[i]):
        print(f"{nm[i]:<20} {100 * wins[i] / runs:>6.1f} {100 * top3[i] / runs:>6.1f} "
              f"{statistics.mean(times[i]):>8.2f} {min(times[i]):>7.2f}")


def write_html(field: dict, r: dict, out: Path) -> None:
    c = COURSES[str(field["course"])]
    step = 3  # every 3rd engine tick (~0.2s) keeps the file small; playback interpolates
    frames = [[f["t"], [[round(h["pos"], 1), round(h["lane"], 3), round(h["hp"]), round(h["speed"], 2)]
                        for h in f["horses"]]] for f in r["frames"][::step]] + [
        [r["frames"][-1]["t"], [[round(h["pos"], 1), round(h["lane"], 3), round(h["hp"]), round(h["speed"], 2)]
                                for h in r["frames"][-1]["horses"]]]]
    data = {"title": course_label(field["course"]), "distance": c["distance"], "names": names(field),
            "corners": c["corners"], "results": r["results"], "frames": frames,
            "skills": [e for e in r["skillEvents"] if e["skillId"] != "kakari"]}
    out.write_text(HTML.replace("/*DATA*/null", json.dumps(data)), encoding="utf-8")
    print(f"replay written to {out}")


HTML = """<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><title>Race replay</title>
<style>body{font:14px system-ui,sans-serif;margin:20px;background:#fafafa;color:#222}
canvas{background:#fff;border:1px solid #ddd;width:100%;max-width:1100px}
#ctl{margin:10px 0;display:flex;gap:10px;align-items:center;max-width:1100px}#t{flex:1}
table{border-collapse:collapse}td,th{padding:3px 10px;text-align:left;border-bottom:1px solid #eee}</style></head>
<body><h2 id="h"></h2><canvas id="c" width="1100" height="420"></canvas>
<div id="ctl"><button id="p">Pause</button><input id="t" type="range" min="0" step="0.01">
<select id="sp"><option>0.5</option><option selected>1</option><option>2</option><option>4</option></select>x
<span id="clock"></span></div><table id="res"></table>
<script>
const D=/*DATA*/null, C=document.getElementById('c'), X=C.getContext('2d'), N=D.names.length;
const COL=n=>`hsl(${n*360/N},70%,45%)`, END=D.frames[D.frames.length-1][0], W=C.width, L=60, R=W-30;
document.getElementById('h').textContent=D.title;
const slider=document.getElementById('t'); slider.max=END;
let t=0, playing=true, last=null;
function at(t){let i=D.frames.findIndex(f=>f[0]>=t); if(i<=0)return D.frames[Math.max(i,0)][1];
 const [t0,a]=D.frames[i-1],[t1,b]=D.frames[i],k=(t-t0)/(t1-t0);return a.map((h,j)=>h.map((v,m)=>v+(b[j][m]-v)*k));}
function draw(){X.clearRect(0,0,W,C.height);const hs=at(t),x=p=>L+(R-L)*Math.min(p,D.distance)/D.distance,laneH=(C.height-60)/N;
 X.fillStyle='#e8f3e0';X.fillRect(L,20,R-L,C.height-40);
 for(const c of D.corners){X.fillStyle='#d4e8c6';X.fillRect(x(c.start),20,x(c.start+c.length)-x(c.start),C.height-40);}
 X.strokeStyle='#999';X.fillStyle='#666';X.font='11px system-ui';
 for(let m=0;m<=D.distance;m+=200){X.beginPath();X.moveTo(x(m),20);X.lineTo(x(m),C.height-20);X.stroke();X.fillText(m+'m',x(m)-12,14);}
 X.strokeStyle='#c00';X.lineWidth=3;X.beginPath();X.moveTo(R,20);X.lineTo(R,C.height-20);X.stroke();X.lineWidth=1;
 const lead=Math.max(...hs.map(h=>h[0]));
 hs.forEach((h,i)=>{const y=30+laneH*i+laneH/2;X.fillStyle=COL(i);X.beginPath();X.arc(x(h[0]),y,7,0,7);X.fill();
  X.fillStyle='#222';X.fillText(D.names[i],4,y+4);
  X.fillStyle='#555';X.fillText(`${(h[3]*3.6).toFixed(0)}km/h  HP ${Math.round(h[2])}`+(h[0]<lead?`  -${(lead-h[0]).toFixed(1)}m`:''),x(h[0])+12,y+4);});
 const now=D.skills.filter(s=>s.t<=t&&t<s.t+2);X.fillStyle='#b05';
 now.forEach((s,k)=>X.fillText(`★ ${D.names[s.horseIndex]}: skill ${s.skillId}`,L+8,C.height-26-14*k));
 slider.value=t;document.getElementById('clock').textContent=t.toFixed(1)+'s / '+END.toFixed(1)+'s';}
function tick(ts){if(playing&&last!==null){t=Math.min(END,t+(ts-last)/1000*document.getElementById('sp').value);if(t>=END)playing=false;}
 last=ts;document.getElementById('p').textContent=playing?'Pause':'Play';draw();requestAnimationFrame(tick);}
document.getElementById('p').onclick=()=>{if(t>=END)t=0;playing=!playing;};
slider.oninput=()=>{t=+slider.value;};
const order=D.results.map((r,i)=>[r,i]).sort((a,b)=>a[0].finishOrder-b[0].finishOrder);
document.getElementById('res').innerHTML='<tr><th>Pos</th><th>Name</th><th>Time</th><th>Notes</th></tr>'+order.map(([r,i])=>
 `<tr><td>${r.finishOrder+1}</td><td style="color:${COL(i)}">${D.names[i]}</td><td>${r.finishTimeRaw.toFixed(2)}s</td><td>${
 [r.rushed&&'rushed',r.hpOut&&'out of HP',r.blockedFrontTime>1&&'blocked '+r.blockedFrontTime.toFixed(1)+'s'].filter(Boolean).join(', ')}</td></tr>`).join('');
requestAnimationFrame(tick);
</script></body></html>"""


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("field", nargs="?", help="field JSON (default: a demo field)")
    ap.add_argument("--seed", type=int, default=None)
    ap.add_argument("--runs", type=int, default=1, help="simulate N seeds and report win rates")
    ap.add_argument("--course", type=int, help="override the field's course id")
    ap.add_argument("--html", type=Path, help="write a replay page for the race")
    ap.add_argument("--list-courses", action="store_true")
    a = ap.parse_args()

    if a.list_courses:
        for cid in sorted(COURSES, key=int):
            print(f"{cid}  {course_label(cid)}")
        return
    field = json.loads(Path(a.field).read_text(encoding="utf-8")) if a.field else DEMO
    if a.course:
        field["course"] = a.course
    seed = a.seed if a.seed is not None else random.randrange(2**31)
    if a.runs > 1:
        monte_carlo(field, a.runs, seed)
        return
    r = run_race(build_spec(field, seed))
    print_race(field, r)
    if a.html:
        write_html(field, r, a.html)


if __name__ == "__main__":
    main()
