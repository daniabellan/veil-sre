"""What agent tools must never show, whatever the RBAC allows (anti-cheat).

flagd injects the evaluation faults. If the agent could see it, a running flagd pod or an
event about it would hint that the incident is staged. Tools drop anything named after it
and answer "not found" when asked for it by name, so they do not confirm that it exists.
"""

from __future__ import annotations

import re

_HIDDEN = re.compile(r"(?i)flagd")


def is_hidden(text: str) -> bool:
    """True if a name, label value or message refers to a hidden component."""
    return bool(_HIDDEN.search(text))
