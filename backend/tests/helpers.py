"""Read back what a test did, through the dashboard's endpoint or the database."""

from app.utils.postgres import AccountDb, UsageRecordDb, UserDb
from app.utils.postgres.base import SessionFactory


def usage_log():
    """Recorded requests, newest first."""
    with SessionFactory() as db:
        rows = db.query(UsageRecordDb).order_by(UsageRecordDb.created_at.desc()).all()
        users = {row.id: row.name for row in db.query(UserDb)}
        accounts = {row.id: row.label for row in db.query(AccountDb)}
        items = [
            {
                **{column.name: getattr(row, column.name) for column in UsageRecordDb.__table__.columns},
                "user_name": users.get(row.user_id),
                "account_label": accounts.get(row.account_id),
            }
            for row in rows
        ]
    return {"total": len(items), "items": items}


class _Section:
    def __init__(self, response, name):
        self.status_code, self.text, self._response, self._name = response.status_code, response.text, response, name

    def json(self):
        return self._response.json()[self._name]


def stats_section(client, name, **kwargs):
    """One panel of the dashboard response."""
    return _Section(client.get("/api/v1/stats/dashboard", **kwargs), name)
