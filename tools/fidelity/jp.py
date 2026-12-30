"""JP-only rules (careers 6-14 have no recordings; these follow from the game data)."""
import os
os.environ["UMA_REGION"] = "jp"
from common import *


def own_events():
    """Every event of her own the server can serve 110001, whose page names them in Japanese only, pays when answered."""
    E, card = s.event_engine, 110001
    served = [(sid, title) for sid, title in (*s._chara_random_stories(card // 100, card), *E.chara_outing_chain(card, card // 100))
              if E.resolve(sid, title, card)]
    ok = sum(s._career_event_from_ctx({E.CAREER_EVENT_CTX_KEY: {
        "event_id": 6000, "story_id": sid, "source": "chara", "source_id": card, "title": title, "trainee_card_id": card}})[0]
        is not None for sid, title in served)
    check("a trainee's own event that was served is found again when answered", ok, len(served))


own_events()


def jp():
    from app.scenarios.onsen import impl as onsen
    from app.scenarios.legend import impl as legend
    onsen.buff_sum = lambda *a: 20                     # the bath row, as master has it
    names = [master_data.query_one("SELECT race_instance_id r FROM single_mode_program WHERE id=?", (i,))["r"]
             for i in legend.TRIPLE_TIARA]
    ok = [onsen.failure_down({}, 1) == 20, names == [100401, 100901, 101401]]
    check("JP rules (bath lowers failure, Triple Tiara races)", sum(ok), len(ok))


def turn_sets():
    """One turn set serves every career (single_mode_team._URA_TURN_SET_ID): month and half agree in all
    15 JP sets, and period 3 (the finals window) is only where set 1 has it; careers 6 and 13 add periods
    4 and 5 there, which nothing reads."""
    rows = master_data.query("SELECT turn_set_id t, turn, month, half, period FROM single_mode_turn")
    base = {r["turn"]: (r["month"], r["half"], r["period"] == 3) for r in rows if r["t"] == 1}
    check("JP turn sets: the calendar and finals window of set 1",
          sum(base.get(r["turn"]) == (r["month"], r["half"], r["period"] == 3) for r in rows), len(rows))


jp(), turn_sets()
done()
