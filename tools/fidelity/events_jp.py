"""The support events with the Japanese data. Careers 6-14 have no recordings: this guards what they serve, not what they pay."""
import os
os.environ["UMA_REGION"] = "jp"
from common import *


def support_events():
    from app.handlers import pal_cards
    E, ok, n, found, served = s.event_engine, 0, 0, 0, 0
    for r in master_data.query("SELECT id FROM support_card_data"):
        band = 800000000 + r["id"] * 1000
        steps = {i for i in range(band + 1, band + 12) if E.event_title(i) and E._story_row_exists(i)
                 and not pal_cards.is_reserved(r["id"], i)}
        chain, rand = E.support_events(r["id"])
        n += len(steps)
        ok += len(steps & {t[0] for t in chain})
        served += len(chain) + len(rand)
        found += sum(bool(E.event_by_story_id(r["id"], t[0])) for t in chain + rand)
    # 105 cards' pages list the chain in English and in Japanese; only the order of the ids places the third step of 104.
    check("support chain steps that have an event (Japanese data)", ok, n, 97)
    check("support events served are found again when answered (Japanese data)", found, served)


support_events()
done()
