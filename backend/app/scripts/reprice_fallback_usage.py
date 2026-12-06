"""Correct fallback ledger entries still carrying the old short-context estimate."""

import argparse

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app import pricing
from app.utils import usage
from app.utils.postgres import UsageRecordDb
from app.utils.postgres.base import SessionFactory


def reprice(db: Session, *, apply: bool = False):
    record = UsageRecordDb
    short_cost = usage.estimated_cost_expr(long_context=False)
    corrected_cost = usage.estimated_cost_expr()
    eligible = (
        record.fallback_provider_id.is_not(None),
        record.input_tokens > pricing.LONG_CONTEXT_INPUT_TOKEN_THRESHOLD,
        func.abs(record.billed_cost_usd - short_cost) < 1e-8,
        corrected_cost > short_cost,
    )
    if apply:
        changed = (
            update(record)
            .where(*eligible)
            .values(billed_cost_usd=corrected_cost)
            .returning(short_cost.label("old_cost"), record.billed_cost_usd.label("new_cost"))
            .cte("repriced")
        )
        query = select(func.count(), func.sum(changed.c.old_cost), func.sum(changed.c.new_cost)).select_from(changed)
    else:
        query = select(func.count(), func.sum(record.billed_cost_usd), func.sum(corrected_cost)).where(*eligible)
    return db.execute(query).one()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="Write the corrected estimates. The default is a preview.")
    args = parser.parse_args()
    with SessionFactory.begin() as db:
        count, old, new = reprice(db, apply=args.apply)
    print(f"{'Corrected' if args.apply else 'Would correct'} {count} fallback records: ${old or 0:.6f} → ${new or 0:.6f}")


if __name__ == "__main__":
    main()
