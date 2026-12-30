"""Every field of this server's career replies against the real server's, request by request.

    python -X utf8 tools/ps_shape_vs_real.py [careers per scenario, default 4] [packet folder]

Plays careers through the server (ps_playthrough) and lists, per request, the fields the real server
sends that this server never does, the fields only this server sends, and the fields whose type
differs. Real replies are MQA's recordings (api_library/<scenario>/*.jsonl). The full result is saved
to tools/out/shape_vs_real.json. Values are not compared: ps_vs_real.py does that.
ponytail: the playthrough bot never shops, sings or goes out, so a missing field is either a server
gap or a state the bot never reaches. Teach the bot that state and the line then means the server.
"""
import collections as C, glob, json, sys
from multiprocessing import Pool
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
LIB = HERE.parent.parent / "Mcqueen Uma auto/uma_runtime/api_library"
FAMILY = {1: "single_mode", 2: "single_mode_team", 3: "single_mode_live", 4: "single_mode_free", 5: "single_mode_venus"}
NAMES = {1: "URA", 2: "Unity Cup", 3: "Grand Live", 4: "Trackblazer", 5: "Grand Masters"}
KIND = {dict: "map", list: "array", str: "str", int: "int", bool: "int", float: "float", type(None): "nil"}
ALWAYS = 0.95       # a field in this share of real replies counts as always sent


def walk(v, at, out):
    out.setdefault(at, set()).add(KIND.get(type(v), type(v).__name__))
    if isinstance(v, dict):
        for k, x in v.items():
            walk(x, f"{at}.{'#' if str(k).lstrip('-').isdigit() else k}", out)
    elif isinstance(v, list):
        for x in v:
            walk(x, at + "[]", out)


def add(shape, endpoint, reply):
    if (reply.get("data_headers") or {}).get("result_code") != 1:
        return
    seen = {}
    walk(reply.get("data_headers"), "headers", seen)
    walk(reply.get("data"), "data", seen)
    e = shape.setdefault(endpoint, [0, {}])
    e[0] += 1
    for p, kinds in seen.items():
        c = e[1].setdefault(p, [0, set()])
        c[0] += 1
        c[1] |= kinds


def real(job):
    folder, scenario = job
    shape = {}
    for path in glob.glob(str(Path(folder) / FAMILY[scenario] / "*.jsonl")):
        for line in open(path, encoding="utf-8", errors="ignore"):
            if '"RES"' in line[:80]:
                try:
                    packet = json.loads(line)
                except ValueError:
                    continue
                if isinstance(packet.get("data"), dict):
                    add(shape, packet["endpoint"], packet["data"])
    return "real", scenario, shape, ""


def ours(job):
    import ps_playthrough as pp
    shape = {}
    pp.SPY = lambda name, reply: add(shape, name, reply)
    why = pp.play(job)[3]
    return "ours", job[0], {k: v for k, v in shape.items() if k.startswith("single_mode")}, why


def merge(into, shape):
    for ep, (n, ps) in shape.items():
        e = into.setdefault(ep, [0, {}])
        e[0] += n
        for p, (c, kinds) in ps.items():
            x = e[1].setdefault(p, [0, set()])
            x[0] += c
            x[1] |= kinds


def top(ps):
    """Only the highest missing field of each missing branch."""
    keep = []
    for p in sorted(ps):
        if not any(p.startswith(k + ".") or p.startswith(k + "[]") for k in keep):
            keep.append(p)
    return keep


def compare(r, o):
    """(always-sent fields we never send, lists always filled that we leave empty, sometimes-sent ones, only ours, type clashes)."""
    rn, rp = r
    on, op = o
    gone = top(p for p in rp if p not in op)
    always = [f"{p} [{rp[p][0]}/{rn}]" for p in gone if rp[p][0] >= ALWAYS * rn and not p.endswith("[]")]
    empty = [f"{p} [{rp[p][0]}/{rn}]" for p in gone if rp[p][0] >= ALWAYS * rn and p.endswith("[]")]   # the list is there, never filled
    some = [f"{p} [{rp[p][0]}/{rn}]" for p in gone if rp[p][0] < ALWAYS * rn]
    extra = [f"{p} [{op[p][0]}/{on}]" for p in top(p for p in op if p not in rp)]
    kinds = [f"{p} real {'|'.join(sorted(rp[p][1]))} ours {'|'.join(sorted(op[p][1]))}"
             for p in sorted(set(rp) & set(op)) if not (rp[p][1] - {"nil"}) & (op[p][1] - {"nil"}) and op[p][1] - {"nil"} and rp[p][1] - {"nil"}]
    return always, empty, some, extra, kinds


if __name__ == "__main__":
    careers = int(sys.argv[1]) if len(sys.argv) > 1 else 4
    folder = sys.argv[2] if len(sys.argv) > 2 else str(LIB)
    got = {s: {"real": {}, "ours": {}, "broken": 0} for s in FAMILY}
    with Pool(10, maxtasksperchild=1) as pool:      # one career per process: the data folder is fixed at import
        jobs = [pool.apply_async(real, ((folder, s),)) for s in FAMILY] + [pool.apply_async(ours, ((s, i),)) for s in FAMILY for i in range(careers)]
        for j in jobs:
            side, s, shape, why = j.get()
            merge(got[s][side], shape)
            got[s]["broken"] += bool(why)
    saved = {}
    for s, g in got.items():
        r, o = g["real"], g["ours"]
        print(f"\n== {NAMES[s]}: real {len(r)} requests, {sum(v[0] for v in r.values())} replies | "
              f"ours {careers} careers ({g['broken']} broken), {len(o)} requests, {sum(v[0] for v in o.values())} replies")
        unplayed = sorted(set(r) - set(o))
        print("   requests the bot never makes:", ", ".join(f"{e.split('/')[1]}({r[e][0]})" for e in unplayed) or "none")
        if set(o) - set(r):
            print("   requests never recorded:", ", ".join(sorted(e.split("/")[1] for e in set(o) - set(r))))
        tally = C.Counter()
        for ep in sorted(set(r) & set(o)):
            rows = compare(r[ep], o[ep])
            saved[ep] = dict(zip(("always", "empty", "sometimes", "extra", "type"), rows), real=r[ep][0], ours=o[ep][0])
            for label, row in zip(("real always sends, we never", "real list always filled, ours always empty", "real sometimes sends, we never",
                                   "only we send", "type differs"), rows):
                tally[label] += len(row)
            if any(rows[i] for i in (0, 1, 3, 4)):
                print(f"   {ep.split('/')[1]}  (real {r[ep][0]}, ours {o[ep][0]})")
                for label, row in zip(("MISSING", "EMPTY", "", "EXTRA", "TYPE"), rows):
                    for line in row if label else []:
                        print(f"      {label:8}{line}")
        print("   total:", ", ".join(f"{k} {v}" for k, v in tally.items()))
        saved[FAMILY[s]] = {"unplayed": unplayed, "tally": tally}
    out = HERE / "out" / "shape_vs_real.json"
    out.parent.mkdir(exist_ok=True)
    out.write_text(json.dumps(saved, indent=1), encoding="utf-8")
    print("\nsaved", out)
