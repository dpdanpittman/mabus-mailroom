"""PRIVACY.md must name every Google scope and API host the code can use (Google's verification reads it)."""

import re
from pathlib import Path

from mabus_mailroom import config
from mabus_mailroom.calendar import API as CALENDAR_API

ROOT = Path(__file__).resolve().parent.parent
PRIVACY = (ROOT / "PRIVACY.md").read_text(encoding="utf-8")
SRC = ROOT / "src" / "mabus_mailroom"


def test_every_scope_in_the_code_is_known():
    found = set()
    for path in SRC.glob("*.py"):
        found |= set(re.findall(r"https://www\.googleapis\.com/auth/[A-Za-z0-9._/-]+", path.read_text(encoding="utf-8")))
    assert found, "no scope strings found; the pattern is out of date"
    assert found <= config.KNOWN_SCOPES, f"scopes requested but not in KNOWN_SCOPES: {found - config.KNOWN_SCOPES}"


def test_privacy_names_every_scope():
    missing = [s for s in sorted(config.KNOWN_SCOPES) if s not in PRIVACY]
    assert not missing, f"PRIVACY.md does not mention: {missing}"


def test_privacy_names_the_calendar_api_and_read_only():
    assert CALENDAR_API.removeprefix("https://") in PRIVACY
    for call in ("calendarList.list", "events.list"):
        assert call in PRIVACY
    assert "read-only" in PRIVACY.lower()
