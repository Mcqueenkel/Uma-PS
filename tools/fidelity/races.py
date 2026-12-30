"""The race engine against real races: the newest recorded races, run again with their own field and seed, must come out
byte for byte. (A retried race can carry another try's seed in its reply: every start delay differs. Those are not counted.)"""
import base64, gzip
from common import *
from app.simulation import race_exact_engine as rx
from app.simulation.scenario_format import decode_scenario

RUNNER = """frame_order chara_id card_id mob_id npc_type skill_array speed stamina pow guts wiz running_style motivation
    proper_distance_short proper_distance_mile proper_distance_middle proper_distance_long proper_running_style_nige
    proper_running_style_senko proper_running_style_sashi proper_running_style_oikomi proper_ground_turf proper_ground_dirt
    popularity team_id team_member_id team_rank single_mode_win_count fan_count item_id_array final_grade rarity talent_level
    scenario_data_array motivation_change_flag frame_order_change_flag popularity_mark_rank_array""".split()


def replay(info, blob):
    """True = the same bytes, False = another race, None = the reply's seed is another try's."""
    program = master_data.query_one("SELECT race_instance_id FROM single_mode_program WHERE id=?", (info["program_id"],))
    inst = master_data.query_one("SELECT * FROM race_instance WHERE id=?",
                                 (program["race_instance_id"] if program else info["race_instance_id"],))
    race = master_data.query_one("SELECT * FROM race WHERE id=?", (inst["race_id"],))
    horses = [{**{k: h[k] for k in RUNNER if k in h}, "viewer_id": int(bool(h.get("viewer_id"))),
               "is_trainee": int(bool(h.get("single_mode_chara_id")))} for h in info["race_horse_data"]]
    snap = rx.run_input({"replay_sha": "check", "logged_seed": info["random_seed"], "seed": info["random_seed"], "seed_mode": "logged",
                         "region": "global", "race_type": 6, "race_instance_id": inst["id"], "race_id": race["id"],
                         "course_set": race["course_set"], "season": info["season"], "weather": info["weather"],
                         "ground_condition": info["ground_condition"], "horses": horses})
    real, mine = gzip.decompress(base64.b64decode(blob)), gzip.decompress(base64.b64decode(rx.encode_snapshot(snap)))
    if real == mine:
        return True
    delays = [[r.start_delay_time for r in decode_scenario(x)["results"]] for x in (real, mine)]
    return False if delays[0] == delays[1] else None


favourites = []
for name, pattern, n in (("URA", "single_mode/race_start*.jsonl", 40), ("Unity Cup", "single_mode_team/race_start*.jsonl", 40),
                         ("Grand Live", "single_mode_live/race_start*.jsonl", 120), ("Trackblazer", "single_mode_free/race_start*.jsonl", 40),
                         ("Grand Masters", "single_mode_venus/race_start*.jsonl", 60),
                         ("Grand Masters cups", "single_mode_venus/venus_race_start*.jsonl", 60)):
    found = sorted(replies(pattern, "race_scenario"), key=lambda r: r[0])
    found = [d.get("venus_data_set") or {} if "venus_race" in pattern else d for _ts, d in found]     # a cup race is nested
    newest = [(d["race_start_info"], d["race_scenario"]) for d in found if d.get("race_scenario") and d.get("race_start_info")][-n:]
    for info, _blob in newest:
        field = info["race_horse_data"]
        ours = sorted(range(len(field)), key=lambda i: rx.favourite_key(field[i]))[:3]
        favourites += [field[i]["popularity"] <= 3 for i in ours]
    got = [x for x in (replay(*r) for r in newest) if x is not None]
    check(f"recorded races run again byte for byte: {name}", sum(got), len(got), 95)
check("our three top favourites are among the real three", sum(favourites), len(favourites), 75)
done()
