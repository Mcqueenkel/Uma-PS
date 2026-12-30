"""What a bot or the client reads off a training screen: is the infirmary open, and is the career still in an event chain?"""
import copy
from common import *


def infirmary():
    ok = n = race = rok = 0
    for _ts, d in replies("single_mode*/exec_command*.jsonl", '"command_info_array"'):
        ci, h = d.get("chara_info") or {}, d.get("home_info") or {}
        real = next((c.get("is_enable") for c in h.get("command_info_array") or [] if c.get("command_id") == 801), None)
        if real is None or ci.get("playing_state") != 1:
            continue
        ours = copy.deepcopy(h)
        s._sync_infirmary_lock(ci, ours, ci.get("turn"))
        same = next(c["is_enable"] for c in ours["command_info_array"] if c["command_id"] == 801) == real
        on = {c["command_type"] for c in h["command_info_array"] if c.get("is_enable")}
        n, ok = n + 1, ok + same
        if 4 in on and 1 not in on:
            race, rok = race + 1, rok + same
    check("the infirmary is open exactly when the real one is", ok, n)
    check("the infirmary is closed on a race day, ill or not", rok, race)


def skills_after_a_chain():
    """A saved career may still say 5 after its event chain; the skill purchase must answer 1 while the career runs."""
    ok = n = 0
    for _ts, d in replies("single_mode_live/gain_skills*.jsonl", '"chara_info"'):
        ci = d["chara_info"]
        if ci.get("playing_state") not in (1, 5):
            continue
        ours = {"data": {"chara_info": dict(copy.deepcopy(ci), playing_state=5), "home_info": copy.deepcopy(d.get("home_info") or {})}}
        s._attach_scenario_data_set(1, ours, "single_mode_live/gain_skills")
        n, ok = n + 1, ok + (ours["data"]["chara_info"]["playing_state"] == ci["playing_state"])
    check("a skill purchase says whether the career still runs", ok, n)


infirmary()
skills_after_a_chain()
done()
