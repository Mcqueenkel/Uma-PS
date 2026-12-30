"""Rebuilds the "rates" part of server/app/data/career_field_rules.json from the real recordings.

    python -X utf8 tools/gen_career_field_rules.py [--write]

Every career opponent is her own single_mode_npc row times a rate. The rate is not per race but per
single_mode_program.grade_rate_id (game data), the same in all five Global careers:
    stat  = ceil(row * (rate + 0..0.05))
    then ceil(stat * 0.7) for a Classic-year run (turn <= 48) of a race that is also open to Senior
    (race_permission 3)
    skills: the runner loses a uniform `drop` = [low, high] of her set
The script finds, per rate and stat, the only multiple of 0.05 that puts every recorded runner in the
band, and stops when none or more than one fits. The other parts of the file ("factor", "skill_drop",
"named", "mob_groups", "field_drop") are the older JP measurement; they stay for the rates with no
recording (see `missing` in the output) and for fields without a program.
"""
import json, math, sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "fidelity"))
from common import ROOT, master_data, replies, s

COLS = ("speed", "stamina", "pow", "guts", "wiz")


def runners():
    """(program row, turn, npc row, runner) of every recorded opponent, once per career, race and runner."""
    npc = {r["id"]: dict(r) for r in master_data.query("SELECT * FROM single_mode_npc")}
    prog = {r["id"]: dict(r) for r in master_data.query("SELECT * FROM single_mode_program")}
    seen = set()
    for kind in ("race_entry", "race_start"):
        for _ts, d in replies(f"single_mode*/{kind}*.jsonl"):
            info, ci = d.get("race_start_info") or {}, d.get("chara_info") or {}
            p = prog.get(info.get("program_id"))
            for h in info.get("race_horse_data") or ():
                key = (ci.get("start_time"), ci.get("turn"), info.get("program_id"), h.get("frame_order"))
                row = npc.get(h.get("trained_chara_id"))
                if h.get("viewer_id") or not row or not p or not ci or key in seen:
                    continue
                if ci["scenario_id"] == 4 and ci["turn"] < 73:
                    continue      # Trackblazer's Rival Race runner has her own, higher rate; the finals have none
                seen.add(key)
                yield p, ci["turn"], row, h


if __name__ == "__main__":
    band = defaultdict(lambda: [[0.0, 9.0] for _ in COLS])   # rate id -> per stat (above, at most)
    drops, count = defaultdict(set), defaultdict(int)
    for p, turn, row, h in runners():
        g, scaled = p["grade_rate_id"], s._field_classic_run(p, turn)
        count[g] += 1
        for i, col in enumerate(COLS):
            top, low = h[col], h[col]            # the stat before the 0.7, at most and at least
            if scaled:
                top, low = h[col] * 10 // 7, (h[col] - 1) * 10 // 7 + 1
            if low > 1:
                lo, hi = band[g][i]
                band[g][i] = [max(lo, (low - 1) / row[col] - 0.05), min(hi, top / row[col])]
        full = len(s._npc_skill_array(row["skill_set_id"] or 0))
        if full >= 4:
            drops[g].add(full - len(h["skill_array"]))
    rates = {}
    for g in sorted(band):
        fit = [[n / 20 for n in range(1, 60) if lo - 1e-9 <= n / 20 <= hi + 1e-9] for lo, hi in band[g]]
        assert all(len(f) == 1 for f in fit), (g, count[g], fit)
        rates[g] = {"factor": [f[0] for f in fit], "drop": [min(drops[g]), max(drops[g])]}
        print(g, count[g], rates[g])
    print("missing:", [r["g"] for r in master_data.query(
        "SELECT DISTINCT grade_rate_id g FROM single_mode_program ORDER BY 1") if r["g"] not in rates])
    if "--write" in sys.argv:
        if not rates:
            sys.exit("no recordings found: nothing written")
        path = ROOT / "server/app/data/career_field_rules.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        data["_source_rates"] = "tools/gen_career_field_rules.py over the real Global recordings (%d runners)" % sum(count.values())
        data["rates"] = {str(g): v for g, v in rates.items()}
        path.write_text(json.dumps(data, indent=1) + "\n", encoding="utf-8", newline="\n")
