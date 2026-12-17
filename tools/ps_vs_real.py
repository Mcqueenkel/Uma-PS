"""Replay real training screens and real races through this server's own code and report what differs.

    python -X utf8 tools/ps_vs_real.py [packet folder]

Same state in, same cards standing in the same places, so no player and no luck is involved. The
packets are MQA's recordings of the real server (api_library/<scenario>/*.jsonl). Exits 1 when a
number matches less often than it did when this was written (see FLOOR).
"""
import collections as C, glob, json, os, sys
from multiprocessing import Pool
from pathlib import Path

HERE = Path(__file__).resolve().parent
LIB = HERE.parent.parent / "Mcqueen Uma auto/uma_runtime/api_library"
SCENARIOS = {"single_mode": "URA", "single_mode_team": "Unity Cup", "single_mode_live": "Grand Live",
             "single_mode_free": "Trackblazer", "single_mode_venus": "Grand Masters"}
TARGET = {1: "speed", 2: "stamina", 3: "power", 4: "guts", 5: "wiz", 30: "SP", 10: "energy"}
FLOOR = {"speed": 99.5, "fans": 98.0}       # everything else: 99.5
NAKAYAMA, CHARM = 30108, 13                 # her 0% is a roll; the Good-Luck Charm's effect type


def lines(folder, which, *words):
    for path in glob.glob(str(Path(folder) / which / "*.jsonl")):
        for line in open(path, encoding="utf-8", errors="ignore"):
            if '"RES"' in line and any(w in line for w in words):
                try:
                    packet = json.loads(line)
                except ValueError:
                    continue
                data = (packet.get("data") or {}).get("data")
                if isinstance(data, dict):
                    yield float(packet["ts"]), data


def training(s, folder, which, total, same):
    if which == "single_mode_venus":
        from app.scenarios.venus import formula, impl
    else:
        from app import training_formula as tf
    seen = set()
    for _ts, data in lines(folder, which, "params_inc_dec_info_array"):
        ci, home = data.get("chara_info"), data.get("home_info")
        real = [c for c in (home or {}).get("command_info_array") or [] if c["command_type"] == 1 and c["is_enable"]]
        if not ci or len(real) < 5:
            continue
        key = json.dumps([ci["card_id"], ci["start_time"], ci["turn"], ci["vital"], ci["motivation"], real])
        if key in seen:
            continue
        seen.add(key)
        sids = {c["position"]: c["support_card_id"] for c in ci["support_card_array"]}
        levels = s._deck_support_card_levels(ci)
        base = {c["command_id"]: s._CAMP_BASE_BY_ID.get(c["command_id"], c["command_id"]) for c in real}
        if which == "single_mode_venus":
            if 30112 in sids.values():      # Twin Turbo's stack count is not on the wire
                continue
            on = {int(e["chara_id"]) for e in (data.get("venus_data_set") or {}).get("venus_spirit_active_effect_info_array") or []}
            ours = {}
            for c in real:
                g = formula.home_gains(ci, c["command_id"], c["level"], c["training_partner_array"], levels,
                                       all_friend=impl.M.BYERLEY in on, level6=impl.M.DARLEY in on)
                ours[c["command_id"]] = {TARGET[t]: g.get(k) or 0 for t, k in {**dict(enumerate(formula.STATS, 1)), 30: "skill_point", 10: "energy_cost"}.items()}
        else:
            dist = {s._COMMAND_TO_TYPE[base[c["command_id"]]]: [p for p in c["training_partner_array"] if p in sids] for c in real}
            others = {base[c["command_id"]]: [p for p in c["training_partner_array"] if p not in sids] for c in real}
            s._place_unlocked_npcs = lambda *a, **k: {cmd: list(others.get(cmd, [])) for cmd in s.TRAINING_COMMAND_IDS}
            ours = {c["command_id"]: {TARGET[p["target_type"]]: p["value"] for p in c["params_inc_dec_info_array"] if p["target_type"] in TARGET}
                    for c in s._build_training_command_info(
                        ci, home["command_info_array"], dist, turn=ci["turn"], camp=real[0]["command_id"] > 600,
                        facility_levels={str(base[c["command_id"]]): c["level"] for c in real}, support_card_levels=levels)}
        burst = {c["command_id"] for c in (data.get("team_data_set") or {}).get("command_info_array") or [] if c["sp_soul_event_partner_array"]}
        charm = any(e.get("effect_type") == CHARM for e in (data.get("free_data_set") or {}).get("item_effect_array") or [])
        for c in real:
            a, b = {TARGET[p["target_type"]]: p["value"] for p in c["params_inc_dec_info_array"] if p["target_type"] in TARGET}, ours.get(c["command_id"]) or {}
            for k in TARGET.values():
                if a.get(k, 0) or b.get(k, 0):
                    total[k] += 1
                    same[k] += a.get(k, 0) == b.get(k, 0)
            if which == "single_mode_venus":    # its failure rate needs the career's state
                continue
            fail = 0 if charm or {c["command_id"], base[c["command_id"]]} & burst else tf.failure_rate(
                ci["vital"], command_id=base[c["command_id"]], facility_level=c["level"],
                conditions=ci.get("chara_effect_id_array"), facility_cards=s._facility_failure_cards(ci, c["training_partner_array"]))
            total["failure rate"] += 1
            same["failure rate"] += fail == c["failure_rate"] or (
                c["failure_rate"] == 0 and NAKAYAMA in (sids.get(p) for p in c["training_partner_array"]))
    return len(seen)


def fans(s, folder, which, total, same):
    """Fans at race_end (within 3) against the race the same career was just shown."""
    entry, shown, done = {}, [], set()
    for _ts, data in sorted(lines(folder, which, "race_horse_data", "gained_fans", '"race_scenario": "'), key=lambda x: x[0]):
        ci, reward = data.get("chara_info"), data.get("race_reward_info")
        key = ci and (ci["card_id"], ci["start_time"], ci["turn"])
        if ci and data.get("race_start_info"):
            entry[key] = data["race_start_info"]
        if data.get("race_scenario"):
            shown = shown[-11:] + [data["race_scenario"]]
        if not (reward and reward.get("gained_fans") and key in entry) or key in done:
            continue
        horses = sorted(entry[key]["race_horse_data"], key=lambda h: h["frame_order"])
        me = next((i for i, h in enumerate(horses) if h["viewer_id"]), None)
        for blob in reversed(shown):
            results = s.decode_scenario(s.gzip.decompress(s.base64.b64decode(blob)))["results"]
            if me is not None and len(results) == len(horses) and results[me].finish_order + 1 == reward["result_rank"] \
                    and abs(results[me].finish_time * 10000 - reward["result_time"]) < 30:
                done.add(key)
                ours = [s._fan_gain_for_race(ci, entry[key]["program_id"], reward["result_rank"], race_scenario=blob)]
                if which == "single_mode_free":     # Glow Sticks' +50% is not in race_end
                    ours.append(ours[0] * 1.5)
                total["fans"] += 1
                same["fans"] += any(abs(o - reward["gained_fans"]) <= 3 for o in ours)
                break


def replay(args):
    folder, which = args
    os.environ["UMA_REGION"] = "jp" if which == "single_mode_venus" else "global"
    os.environ["UMA_ADMIN_ENABLED"] = "0"
    sys.path.insert(0, str(HERE.parent / "server"))
    import logging
    logging.disable(50)
    from app import config
    config.load = lambda: {}          # the testing knobs must not colour the comparison
    from app.handlers import single_mode_team as s
    s._npc_supporter_placements = lambda *a, **k: {}
    total, same = C.Counter(), C.Counter()
    screens = training(s, folder, which, total, same)
    fans(s, folder, which, total, same)
    return which, screens, {k: (100 * same[k] / n, n) for k, n in total.items()}


if __name__ == "__main__":
    folder = sys.argv[1] if len(sys.argv) > 1 else str(LIB)
    bad = False
    with Pool(5, maxtasksperchild=1) as pool:      # one scenario per process: the region is fixed at import
        for which, screens, rows in pool.imap(replay, [(folder, w) for w in SCENARIOS]):
            print(f"{SCENARIOS[which]:13} {screens:5} screens, {rows.get('fans', (0, 0))[1]:4} races  "
                  + "  ".join(f"{k} {p:.2f}%" for k, (p, _n) in rows.items()))
            bad |= not rows or any(p < FLOOR.get(k, 99.5) for k, (p, _n) in rows.items())
    sys.exit(bad)
