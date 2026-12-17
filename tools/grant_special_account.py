"""Provision a complete, maxed private-server account.

Run from the repository root with the same MASTER_MDB_PATH and UMA_REGION as
the game service, for example:

    MASTER_MDB_PATH=/path/to/master.mdb python3 tools/grant_special_account.py 123456789

The pre-change account containers are saved beneath ``backups/`` first.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
for path in (ROOT / "server", ROOT):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from admin_panel.ops import catalog, misc, supports, umas  # noqa: E402
from app import state as state_store  # noqa: E402
from app.handlers import trained_chara  # noqa: E402


def main() -> None:
    parser = argparse.ArgumentParser(description="Provision a complete maxed account.")
    parser.add_argument("viewer_id")
    parser.add_argument("--free-carats", type=int, default=900_000)
    parser.add_argument("--paid-carats", type=int, default=900_000)
    args = parser.parse_args()

    viewer_id = str(args.viewer_id)
    full_state = state_store.get_state(viewer_id)
    if full_state is None:
        raise SystemExit(f"No existing account state for viewer {viewer_id}.")

    backup_keys = (
        "support_card_collection", "card_collection", "chara_collection",
        "coin_info_state", trained_chara.ROSTER_KEY,
    )
    backup_dir = ROOT / "backups" / "before_special_account"
    backup_dir.mkdir(parents=True, exist_ok=True)
    backup_path = backup_dir / (
        f"{viewer_id}_{datetime.now().strftime('%Y%m%d-%H%M%S')}.json"
    )
    backup_path.write_text(json.dumps(
        {key: full_state.get(key) for key in backup_keys}, ensure_ascii=False,
        indent=2, default=str,
    ), encoding="utf-8")

    support_ids = [card["id"] for card in catalog.support_catalog()["cards"]]
    trainee_ids = [card["id"] for card in catalog.uma_catalog()["cards"]]

    support_result = supports.apply(viewer_id, {
        "ids": support_ids, "action": "set", "give_missing": True,
        "lb": 4, "level": "max", "stock": 0,
    })
    trainee_result = umas.apply(viewer_id, {
        "ids": trainee_ids, "action": "set", "give_missing": True,
        "rarity": "max", "talent": "max", "hints": "max", "all_skills": True,
    })
    misc.wallet_set(viewer_id, {
        "fcoin": args.free_carats, "coin": args.paid_carats,
    })

    # One intentionally extreme veteran is safer for the roster capacity than
    # injecting every outfit, while still giving the account the highest real
    # rank tier, max stats/aptitudes and every non-negative skill.
    roster = trained_chara._get_or_seed_roster(viewer_id)
    veteran = trained_chara.build_maxed_veteran(
        viewer_id, trainee_ids[0], trained_chara.MAXED_INJECT_ID,
    )
    for index, record in enumerate(roster):
        if record.get("trained_chara_id") == trained_chara.MAXED_INJECT_ID:
            roster[index] = veteran
            break
    else:
        roster.append(veteran)
    full_state = state_store.get_state(viewer_id) or {}
    full_state[trained_chara.ROSTER_KEY] = roster
    state_store.save_state(viewer_id, full_state)

    print(json.dumps({
        "viewer_id": viewer_id,
        "support_cards": len(support_ids),
        "trainee_cards": len(trainee_ids),
        "veteran_id": trained_chara.MAXED_INJECT_ID,
        "veteran_rank": veteran.get("rank"),
        "free_carats": args.free_carats,
        "paid_carats": args.paid_carats,
        "support_changes": support_result,
        "trainee_changes": trainee_result,
        "backup": str(backup_path),
    }, ensure_ascii=False))


if __name__ == "__main__":
    main()
