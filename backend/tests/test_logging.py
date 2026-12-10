"""What the API and jobs say in the logs: who did what, how long it took, and the database work."""

import logging

from sqlalchemy import select

from emotion_clips.db import Speaker, session_scope
from test_api_review import MK


class Lines(logging.Handler):
    def __init__(self):
        super().__init__(logging.DEBUG)
        self.records: list[logging.LogRecord] = []

    def emit(self, record):
        self.records.append(record)

    def find(self, text):
        return [r for r in self.records if text in r.getMessage()]


def test_requests_and_actions_are_logged_with_the_user(client, url):
    lines = Lines()
    logging.getLogger().addHandler(lines)
    try:
        r = client.post("/api/v1/speakers", json={"name": "Zakir Khan"}, headers=MK)
        assert r.status_code == 201
        bad = client.post("/api/v1/speakers", json={"name": "zakir khan"}, headers=MK)
        assert bad.status_code >= 400
    finally:
        logging.getLogger().removeHandler(lines)
    created = lines.find("'Zakir Khan' created by")[0]
    assert created.levelno == logging.INFO and created.ctx_fields["user"] == MK["X-User-Handle"]
    request = lines.find("POST /api/v1/speakers -> 201")[0]
    assert request.levelno == logging.INFO and "db:" in request.getMessage()
    assert "queries" in request.getMessage() and request.ctx_fields["req"]
    refused = [r for r in lines.find("POST /api/v1/speakers") if "-> 4" in r.getMessage()]
    assert refused and refused[0].levelno == logging.WARNING
    with session_scope(url) as s:
        assert s.scalar(select(Speaker).where(Speaker.name == "Zakir Khan")) is not None
