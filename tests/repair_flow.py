"""Give a repair flow built by a test the issue id the flow manager would."""

from __future__ import annotations

from homeassistant.components.repairs import RepairsFlow


def bind_issue_id(flow: RepairsFlow, issue_id: str) -> None:
    """Set ``issue_id`` the way the flow manager does on this HA version.

    From HA 2026.10, ``RepairsFlow.issue_id`` is a property that reads the flow
    context, and HA 2026.12 reports setting it directly (an error in tests).
    Before 2026.10 it is a plain attribute the manager assigns.
    """
    flow.context = {"issue_id": issue_id}
    if not isinstance(getattr(RepairsFlow, "issue_id", None), property):
        flow.issue_id = issue_id
