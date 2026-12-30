"""URA FINALE (scenario 1) -- the base career.

base.Scenario's defaults ARE URA's behaviour, deliberately: every hook there was
written by taking what shared career code already did unconditionally and making
that the default. The few overrides below are where the recordings of the real server
showed URA itself to differ from what every other scenario inherits.

What the package DOES own is URA's own fixed story chain (producers.py), which
used to sit in handlers/career_producers.py behind an `is_active` test.
"""

from __future__ import annotations

from ..base import Scenario
from ..registry import register
from . import producers                     # noqa: F401 -- registers producers


class Ura(Scenario):
    scenario_id = 1
    name = "URA Finale"
    endpoint_prefix = "single_mode"
    data_set_key = "ura_data_set"
    # Director and Reporter flip to is_appear 1 on their events; the others never do.
    locked_npc_rows = tuple((t, 8900 + t) for t in (101, 102, 103, 104, 106, 108))
    debut_reporter_event = 0        # 1016 closes turn 13, see producers.URA_FIXED_BEATS

    # 91 of 91 recorded level-ups (Speed, Stamina, Power, Guts, Wit).
    LEVELUP_EVENTS = {101: 1006, 105: 1025, 102: 1023, 103: 1024, 106: 1026}

    def facility_levelup_event(self, command_id) -> tuple:
        return (self.LEVELUP_EVENTS.get(int(command_id or 0), 1006), 400000005)


register(Ura())
