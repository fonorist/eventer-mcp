"""scripts/check_server.py's report(), run against the in-memory server as real users.
(main() only adds the stdio launch with the token - the same as Claude Desktop's config.)"""

import pytest
from pytest_check import check

from scripts.check_server import report

from .harness import Harness

pytestmark = pytest.mark.anyio


async def test_report_reads_events_resources_and_prompt(app: Harness) -> None:
    # Arrange
    app.add_user("George")
    event = await app.ok("create_event", "George", title="NYE", date="2026-12-31")
    app.act_as("George")

    # Act
    code, lines = await report(app.client, None)

    # Assert
    text = "\n".join(lines)
    with check:
        assert code == 0
    with check:
        assert f"  {event['event']['id']}  NYE  (2026-12-31, host)" in lines
    with check:
        assert "# NYE — 2026-12-31" in text  # the summary resource
    with check:
        assert "# Shopping list — NYE" in text
    with check:
        assert "Help me plan a group event (NYE party on Dec 31)" in text


async def test_report_says_when_the_token_has_no_events(app: Harness) -> None:
    # Arrange - a user who isn't in any event (like the wrong token for this database)
    app.add_user("Stranger")
    app.act_as("Stranger")

    # Act
    code, lines = await report(app.client, None)

    # Assert
    assert (code, lines[-1]) == (
        1,
        "No events for this token: is it the right token for this database?",
    )
