from __future__ import annotations

from typing import Any

import pytest

from veil.domain.visibility import is_hidden_log, mentions_hidden, safe_error_message


@pytest.mark.parametrize(
    "document",
    [
        "http://FLAGD:8013/x",
        {"a": [{"b": "router flagservice egress"}]},
        {"feature_flag.key": "x"},
        ["ok", ("/ofrep/v1",)],
    ],
)
def test_hidden_words_are_found_anywhere(document: Any) -> None:
    assert mentions_hidden(document)


def test_ordinary_documents_are_visible() -> None:
    assert not mentions_hidden({"pod": "cart-1", "n": 3, "none": None, "flags": ["a"]})


@pytest.mark.parametrize("text", ["overload simulation", "sleeping 1000ms before", "flagd up"])
def test_confessions_are_hidden_in_logs(text: str) -> None:
    assert is_hidden_log(text)


def test_error_label_sets_are_blanked() -> None:
    message = 'duplicate series: {pod="flagd-1"}, {pod="cart-1"}'
    assert safe_error_message(message, "q") == "duplicate series: {...}, {...}"


@pytest.mark.parametrize("tail", ['{route="/{id}", pod="flagd-1"}', '{pod="flagd-', '{pod="x\\'])
def test_awkward_label_sets_are_blanked_too(tail: str) -> None:
    assert safe_error_message(f"duplicate: {tail}", "flagd") == "duplicate: {...}"


def test_an_error_with_hidden_data_is_replaced() -> None:
    assert "flagd" not in safe_error_message("cannot join flagd-1", "sum(up)")


def test_an_echo_of_the_agents_own_words_is_kept() -> None:
    # Masking it would tell the agent that the word is special.
    assert safe_error_message("unknown identifier: flagd", "{flagd") == "unknown identifier: flagd"
