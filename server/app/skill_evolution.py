"""Skill evolution on Global: the progress rows every career reply carries, and the evolutions picked
on the spark screen. (JP reads its Japanese condition texts in app/jp/features/skill_upgrade.py.)

chara_info.skill_upgrade_info_array holds one {condition_id, total_count, current_count} per condition of
the card's evolutions with rank <= talent_level, by condition_id, once their start_date has passed; [] on
finish. Real: exactly those rows in 23,656 of 23,656 replies.
"""
import functools
import logging
import re
import time

from . import event_engine, master_data
from .handlers import single_mode_team as smt

log = logging.getLogger(__name__)

TALLY_KEY = "evolution_tally"      # on the career: outings, rests, mood boosts, conditions caught

_STATS = {"Speed": "speed", "Stamina": "stamina", "Power": "power", "Guts": "guts", "Wit": "wiz"}
_STYLES = {"Front Runner": 1, "Pace Chaser": 2, "Late Surger": 3, "End Closer": 4}
_TAGS = {"Front Runner": "101", "Pace Chaser": "102", "Late Surger": "103", "End Closer": "104",
         "sprint race": "201", "mile race": "202", "medium race": "203", "long race": "204", "dirt race": "502"}
_EFFECTS = {"increase velocity": {21, 22, 27}, "increase acceleration": {31}, "recover endurance": {9},
            "increase navigation": {28}}
_BANDS = {"sprint": "short", "mile": "mile", "medium": "middle", "long": "long"}


@functools.lru_cache(maxsize=None)
def _text(category: int, index) -> str:
    row = master_data.query_one('SELECT text FROM text_data WHERE category=? AND "index"=?', (category, index))
    return " ".join((row["text"] if row else "").replace("\\n", " ").split())


@functools.lru_cache(maxsize=None)
def _skill(skill_id: int) -> tuple:
    """(tags, ability types that help, name) of a skill."""
    row = master_data.query_one("SELECT * FROM skill_data WHERE id=?", (skill_id,))
    if row is None:
        return frozenset(), frozenset(), ""
    types = {row[f"ability_type_{i}_{j}"] for i in (1, 2) for j in (1, 2, 3)
             if (row[f"float_ability_value_{i}_{j}"] or 0) > 0}
    return frozenset((row["tag_id"] or "").split("/")), frozenset(types), _text(47, skill_id)


@functools.lru_cache(maxsize=None)
def _program(program_id: int) -> dict:
    """A race's facts. A scenario's own race (race_permission 5, the Grand Masters cups) is no graded
    race here, but a third place in it counts."""
    facts = dict(smt._race_facts_for_program(program_id) or {})
    row = master_data.query_one("SELECT race_permission p FROM single_mode_program WHERE id=?", (program_id,))
    if not row or row["p"] == 5:
        facts["grade"] = 0
    return {**facts, "name": (smt._race_info_for_program(program_id) or {}).get("story_name") or "",
            "band": smt._race_category(facts.get("distance") or 0)}


def _race(entry: dict) -> dict:
    return {**_program(entry["program_id"]), "rank": entry.get("result_rank") or 99,
            "year": (int(entry.get("turn") or 1) - 1) // 24,
            "style": entry.get("running_style"), "favorite": entry.get("popularity") == 1}


def _named(ctx, name: str, max_rank: int = 1, year=None) -> list:
    return [r for r in ctx["races"] if r["rank"] <= max_rank and year in (None, r["year"])
            and smt._race_title_matches(name, r["name"])]


def _names(blob: str) -> list:
    return [n for n in re.split(r", and |, | and ", re.sub(r"^(both )?the ", "", blob)) if n]


@functools.lru_cache(maxsize=None)
def _rule(condition_id: int):
    """The counter behind a condition's text: context -> (current, total); (0, 1) for a text no rule reads."""
    text = _text(290, condition_id)

    def match(pattern):
        return re.fullmatch(pattern, text)

    if m := match(r"Attain at least ([\d,]+) (\w+)"):
        n, key = int(m[1].replace(",", "")), _STATS[m[2]]
        return lambda c: (c["ci"].get(key) or 0, n)
    if m := match(r"Earn at least ([\d,]+) fans"):
        n = int(m[1].replace(",", ""))
        return lambda c: (c["ci"].get("fans") or 0, n)
    if m := match(r'Obtain the skill "(.+)"'):
        name = m[1]
        return lambda c: (sum(_skill(i)[2] == name for i in c["skills"]), 1)
    if m := match(r"Obtain at least (\d+) skills that (.+)"):
        n, want = int(m[1]), _EFFECTS[m[2]]
        return lambda c: (sum(bool(_skill(i)[1] & want) for i in c["skills"]), n)
    if m := match(r"Obtain at least (\d+) passive skills"):
        n = int(m[1])
        return lambda c: (sum(bool(_skill(i)[1] & {1, 2, 3, 4, 5}) for i in c["skills"]), n)
    if m := match(r"Obtain at least (\d+) (.+) skills"):
        n, tag = int(m[1]), _TAGS[m[2]]
        return lambda c: (sum(tag in _skill(i)[0] for i in c["skills"]), n)
    if m := match(r"Win (.+) (\d+) years in a row"):
        names, n = _names(m[1]), int(m[2])
        return lambda c: (max(sum(_named(c, x, year=y) != [] for y in run for x in names)
                              for run in ((0, 1), (1, 2))), n * len(names))
    if m := match(r"(Win|Run in) ((?:the|both the) .+?)(?: \((Senior|Classic) Year\)| in (classic) year)?"):
        names, rank = _names(m[2]), 1 if m[1] == "Win" else 99
        year = {"senior": 2, "classic": 1}.get((m[3] or m[4] or "").lower())
        return lambda c: (sum(_named(c, x, rank, year) != [] for x in names), len(names))
    if m := match(r"Place top (\d+) in the (.+)"):
        rank, name = int(m[1]), m[2]
        return lambda c: (len(_named(c, name, rank)), 1)
    if (m := match(r"Win (?:at least (\d+)|a) (?:(G\d)( or above)? |(graded) )?(?:([\d,]+)-meter )?(?:(G\d) )?"
                   r"(?:(sprint|mile|medium|long|turf|dirt) )?races?(?: at (\w+) Racecourse)?"
                   r"(?: as an? (.+?)( and favorite)?)?(?: in (senior|classic) year)?")):
        grades = {"G1": {100}, "G2": {200}, "G3": {300}}.get(m[2] or m[6])
        if m[3]:
            grades = {100, 200}
        if m[4]:
            grades = {100, 200, 300}
        metres, kind, track, style = int((m[5] or "0").replace(",", "")), m[7], m[8], _STYLES.get(m[9])
        year, n = {"senior": 2, "classic": 1}.get(m[11]), int(m[1] or 1)

        def won(r):
            return (r["rank"] == 1 and (not grades or r.get("grade") in grades)
                    and (not metres or r.get("distance") == metres) and (not style or r["style"] == style)
                    and (not m[10] or r["favorite"]) and year in (None, r["year"])
                    and (not track or _text(35, r.get("track_id")) == track)
                    and (not kind or {"turf": r.get("ground") == 1, "dirt": r.get("ground") == 2}.get(
                        kind, r["band"] == _BANDS.get(kind))))
        return lambda c: (sum(map(won, c["races"])), n)
    if m := match(r"Place top (\d+) in graded races at least (\d+) times|Place top (\d+) in at least (\d+) graded races"):
        rank, n = int(m[1] or m[3]), int(m[2] or m[4])
        return lambda c: (sum(r["rank"] <= rank and r.get("grade") in (100, 200, 300) for r in c["races"]), n)
    if m := match(r"Place third in a race at least (\d+) time"):
        n = int(m[1])
        return lambda c: (sum(r["rank"] == 3 for r in c["races"]), n)
    if m := match(r"Complete the playthrough with the (.+) condition"):
        name = m[1]
        return lambda c: (int(name in c["conditions"]), 1)
    if m := match(r"Acquire the (.+) condition at least (\d+) time in Career"):
        key, n = m[1], int(m[2])
        return lambda c: (c["tally"].get(key, 0), n)
    for key, pattern in _TALLIED.items():
        if m := match(pattern):
            n = int(m[1])
            return lambda c, key=key: (c["tally"].get(key, 0), n)
    titles = _quoted(condition_id)
    if titles:
        n = re.search(r"at least (\d+) time", text)
        return lambda c: (sum(t in c["events"] for t in titles), int(n[1]) if n else 1)
    return lambda c: (0, 1)


_TALLIED = {"outing": r"Go for recreation with your trainee at least (\d+) times?",
            "pal": r"Go for recreation with a pal or group at least (\d+) times?",
            "camp": r"Go for Rest & Recreation during summer camp at least (\d+) times?",
            "mood": r"See at least (\d+) Career events that boost Mood",
            "rest": r"Rest at least (\d+) times?"}


def progress(chara_info: dict, race_history, tally=None, events=(), now=None) -> list:
    """The rows for this career state."""
    context = {"ci": chara_info, "races": [_race(e) for e in race_history or ()],
               "tally": tally or {}, "events": set(events),
               "skills": [x["skill_id"] for x in chara_info.get("skill_array") or ()],
               "conditions": {_text(142, i) for i in chara_info.get("chara_effect_id_array") or ()}}
    rows = []
    for i in sorted(i for e in _evolutions(chara_info, now) for i, _num in e["conditions"]):
        current, total = _rule(i)(context)
        rows.append({"condition_id": i, "total_count": total, "current_count": min(current, total)})
    return rows


@functools.lru_cache(maxsize=None)
def _card_evolutions(card_id: int) -> tuple:
    """({rank, start_date, skill_id, base_skill_id, conditions: [(id, num)]}, ...) of a card. The skill an
    evolution replaces is the card's own gold skill unlocked at the same rank."""
    out = []
    for d in master_data.query(
            "SELECT id, rank, skill_id, start_date FROM skill_upgrade_description WHERE card_id=?", (card_id,)):
        base = master_data.query_one(
            "SELECT a.skill_id FROM available_skill_set a JOIN skill_data s ON s.id=a.skill_id "
            "WHERE a.available_skill_set_id=? AND a.need_rank=? AND s.rarity=2", (card_id, d["rank"]))
        out.append({**dict(d), "base_skill_id": base["skill_id"] if base else 0, "conditions": [
            (r["id"], r["num"]) for r in master_data.query(
                "SELECT id, num FROM skill_upgrade_condition WHERE description_id=? ORDER BY id", (d["id"],))]})
    return tuple(out)


def _evolutions(chara_info: dict, now=None) -> list:
    """The evolutions open to this career now."""
    talent, now = chara_info.get("talent_level") or 1, now or time.time()
    return [e for e in _card_evolutions(chara_info.get("card_id") or 0) if e["rank"] <= talent and e["start_date"] <= now]


def _career_progress(career: dict) -> list:
    tally = career.get(TALLY_KEY) or {}
    return progress(career["chara_info"], career.get("race_history"), tally, tally.get("events") or ())


def stamp(viewer_id, endpoint: str, payload: dict, response: dict) -> None:
    """Every career reply: count what the request did, then write the rows. The career is over on finish."""
    data = (response or {}).get("data")
    if not isinstance(data, dict) or "/" not in endpoint or not endpoint.startswith("single_mode"):
        return
    served = [h["chara_info"] for h in (data, *(v for k, v in data.items() if k.endswith("_common")))
              if isinstance(h, dict) and isinstance(h.get("chara_info"), dict)]
    if not served:
        return
    full_state = smt.state_store.get_state(viewer_id) or {}
    career = (full_state.get(smt.STATE_KEY) or {}).get("data") or {}
    rows = []
    if career.get("chara_info") and not endpoint.endswith("/finish") and _evolutions(career["chara_info"]):
        before = repr(career.get(TALLY_KEY))
        _count(career, endpoint.rsplit("/", 1)[1], payload, data)
        if repr(career[TALLY_KEY]) != before:
            smt.state_store.save_state(viewer_id, full_state)
        rows = _career_progress(career)
    for ci in served:
        ci["skill_upgrade_info_array"] = rows


def _count(career: dict, action: str, payload: dict, data: dict) -> None:
    """The conditions the career state itself does not show. An event counts from the reply after the one that
    served it; ponytail: a condition naming one of its outcomes counts for any outcome, as on JP -- the replies
    around those events are not recorded."""
    ci, tally = career["chara_info"], career.setdefault(TALLY_KEY, {})

    def add(key):
        tally[key] = tally.get(key, 0) + 1
    if action == "exec_command" and payload.get("command_type") in (3, 7):
        if smt._is_camp_turn(payload.get("current_turn")):
            add("camp"), add("rest")
        elif payload["command_type"] == 7:
            add("rest")
        else:
            add("outing" if payload.get("command_id") in (301, 302, 303) else "pal")
    if action == "check_event" and (ci.get("motivation") or 0) > tally.get("motivation", 9):
        add("mood")
    tally["motivation"] = ci.get("motivation")
    now = sorted(ci.get("chara_effect_id_array") or ())
    for i in set(now) - set(tally.get("effects") or ()):
        add(_text(142, i))
    tally["effects"] = now
    tally["events"] = (tally.get("events") or []) + (tally.pop("shown", None) or [])
    wanted = {t for e in _evolutions(ci) for i, _num in e["conditions"] for t in _quoted(i)}
    for e in data.get("unchecked_event_array") or ():
        title = _title(smt._reference_story_id(e.get("story_id") or 0, e.get("event_id") or 0))
        if title in wanted:
            tally.setdefault("shown", []).append(title)


def _title(story_id: int) -> str:
    return re.sub(r"\W", "", (event_engine.event_title(story_id) or "").lower())


# Global's condition texts call these events by another name than the events themselves do.
_RENAMED = {"branch": "publicappearance", "demonictraining": "brutaltraining",
            "musclescantdothat": "musclescandoanything", "aheartfeltwhiteday": "whitedaytingles",
            "experimentflashplan": "flashsplanputtothetest", "completiontheultimateform": "achievingtheultimateform",
            "onmyname": "onmytitle", "classrepshowdown": "allrepshowdown",
            "connectliveandthen": "connectinginspiration", "theothersideofawakening": "eyeswideopen"}


@functools.lru_cache(maxsize=None)
def _quoted(condition_id: int) -> tuple:
    """The event titles a condition names, compared without case, spaces and punctuation."""
    text = _text(290, condition_id)
    if "Career event" not in text:
        return ()
    names = [re.sub(r"\W", "", t.lower()) for t in re.findall(r'"([^"]+)"', text)]
    return tuple(_RENAMED.get(t, t) for t in names)


def apply_picks(viewer_id, picks) -> None:
    """factor_select's skill_id_array, the evolved skills' ids (177 of 1,227 real requests; JP names its picks in
    gain_skill_upgrade_info_array): each one whose conditions are met takes the place of its base skill."""
    full_state = smt.state_store.get_state(viewer_id) or {}
    career = (full_state.get(smt.STATE_KEY) or {}).get("data") or {}
    ci = career.get("chara_info")
    if not picks or not ci:
        return
    done = {r["condition_id"] for r in _career_progress(career) if r["current_count"] >= r["total_count"]}
    evolutions = {e["skill_id"]: e for e in _evolutions(ci)}
    for pick in picks:
        e = evolutions.get(pick)
        owned = next((x for x in ci["skill_array"] if e and x["skill_id"] == e["base_skill_id"]), None)
        met = {num for i, num in e["conditions"] if i in done} if e else set()
        if not owned or met != {num for _i, num in e["conditions"]}:
            log.warning("skill evolution %s refused", pick)
            continue
        owned["skill_id"] = e["skill_id"]
        ci["disable_skill_id_array"] = sorted({*(ci.get("disable_skill_id_array") or ()), e["base_skill_id"]})
    smt.state_store.save_state(viewer_id, full_state)
