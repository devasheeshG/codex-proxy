"""Migrations run on every deploy and must not undo an admin's choice of network path."""

import json

from app.scripts import migrate
from app.utils import egress
from app.utils.postgres import AccountDb
from app.utils.postgres.base import SessionFactory

TARGETS = [{"id": name, "kind": "direct"} for name in ("first", "second")]


def test_pins_survive_and_only_unusable_targets_are_reassigned(client, seed_account, monkeypatch):
    monkeypatch.setattr(egress, "_pool", egress.EgressPool(egress.parse_targets(json.dumps(TARGETS))))
    ids = {name: seed_account(name) for name in ("pinned", "unset", "removed")}
    with SessionFactory.begin() as db:
        for name, target in (("pinned", "second"), ("unset", None), ("removed", "gone")):
            db.get(AccountDb, ids[name]).egress_target_id = target

    migrate.sync_canonical_schema()

    with SessionFactory() as db:
        assert {name: db.get(AccountDb, ids[name]).egress_target_id for name in ids} == {"pinned": "second", "unset": "first", "removed": "first"}
