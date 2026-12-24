"""What agent tools must never show, whatever the RBAC allows (anti-cheat).

flagd injects the evaluation faults. If the agent could see it, a running flagd pod or an
event about it would hint that the incident is staged. Tools drop anything that mentions it
and answer as if it did not exist, so they do not confirm that it does.

The collector and Prometheus already drop flagd before storing anything (docs/fault-injection.md);
for telemetry this is the second barrier, and the only one for data older than that filter.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

# Keep in sync with filter/anticheat in deploy/helm/opentelemetry-collector/values.yaml.
_HIDDEN = re.compile(r"(?i)feature_flag|flagd|flagservice|ofrep")
# Log lines where a service confesses its injected fault, which no real service would log.
_CONFESSION = re.compile(r"(?i)simulation|sleeping [0-9]+ ?ms")
# {a="b", ...}: values may contain braces, and a long message may end inside a label set.
_LABEL_SET = re.compile(r'\{(?:"(?:\\.|[^"\\])*(?:"|\\?$)|[^{}"])*(?:\}|$)')


def is_hidden(text: str) -> bool:
    """True if a name, label value or message refers to a hidden component."""
    return bool(_HIDDEN.search(text))


def is_hidden_log(text: str) -> bool:
    """True if a log line refers to a hidden component or admits that its fault is injected."""
    return is_hidden(text) or bool(_CONFESSION.search(text))


def mentions_hidden(value: Any) -> bool:
    """True if any key or value inside a JSON-like document refers to a hidden component."""
    if isinstance(value, str):
        return is_hidden(value)
    if isinstance(value, Mapping):
        return any(mentions_hidden(k) or mentions_hidden(v) for k, v in value.items())
    if isinstance(value, list | tuple):
        return any(mentions_hidden(v) for v in value)
    return False


def safe_error_message(message: str, query: str) -> str:
    """A backend's error text without data from the store.

    Some errors print the label sets of the series involved, so label sets are always blanked.
    Hidden words the agent wrote itself may be echoed: masking them would tell it that they
    are special. Any other hidden word replaces the whole message.
    """
    text = _LABEL_SET.sub("{...}", message)
    own = query.lower()
    if any(word.lower() not in own for word in _HIDDEN.findall(text)):
        return "the backend rejected the query"
    return text
