"""Citations and refusals, with a fake client that returns real SDK types: no network."""

from dataclasses import replace
from datetime import date
from uuid import UUID

import anthropic
import httpx
import pytest
from anthropic.types import Message

from rag import answer as module
from rag.retrieve import Passage

TODAY = date(2026, 12, 23)


def _passage(n: int, ended: date | None = None) -> Passage:
    return Passage(
        chunk_id=UUID(int=n), source_id=f"doc-{n}", title=f"Title {n}",
        source_url=f"https://example.invalid/{n}", version_ended_on=ended, ordinal=n,
        text=f"first line {n}\n\nsecond line {n}", distance=0.1,
    )


def _cite(index: int = 0, start: int = 0, end: int = 1) -> dict:
    return {
        "type": "search_result_location", "search_result_index": index,
        "start_block_index": start, "end_block_index": end,
        "cited_text": "whatever the API echoed", "source": "x", "title": "x",
    }


def _text(text: str, *cites: dict) -> dict:
    return {"type": "text", "text": text, "citations": list(cites) or None}


class Client:
    def __init__(self, *blocks: dict, stop: str = "end_turn", error: bool = False) -> None:
        self.messages, self.request = self, None
        self._blocks, self._stop, self._error = blocks, stop, error

    def create(self, **kwargs: object) -> Message:
        self.request = kwargs
        if self._error:
            raise anthropic.APIConnectionError(
                message="secret question", request=httpx.Request("POST", "https://x")
            )
        return Message.model_validate(
            {
                "id": "m", "type": "message", "role": "assistant", "model": module.MODEL,
                "content": list(self._blocks), "stop_reason": self._stop, "stop_sequence": None,
                "usage": {"input_tokens": 5000, "output_tokens": 1000},
            }
        )


def ask(client: Client, *passages: Passage) -> module.Answer:
    return module.answer("q?", list(passages or [_passage(0), _passage(1)]), client, TODAY)


def test_citation_is_mapped_to_our_passage_and_line() -> None:
    thinking = {"type": "thinking", "thinking": "", "signature": "s"}
    result = ask(Client(thinking, _text("Intro. "), _text("Claim.", _cite(1, 1, 2))))
    assert not result.refused and result.text == "Intro. Claim."
    assert result.segments[0].citations == ()  # uncited text stays visible
    (cite,) = result.segments[1].citations
    assert (cite.source_id, cite.quote) == ("doc-1", "second line 1")
    assert cite.url == "https://example.invalid/1"
    assert result.cost == pytest.approx(0.001)
    assert result.chunk_ids == (UUID(int=0), UUID(int=1))


@pytest.mark.parametrize(
    "blocks",
    [
        [_text("Claim.")],
        [_text("Claim.", _cite(index=2))],
        [_text("Claim.", _cite(index=-1))],
        [_text("Claim.", _cite(start=1, end=3))],
        [_text("Claim.", _cite(start=1, end=1))],
    ],
)
def test_answer_without_a_valid_citation_is_refused(blocks: list) -> None:
    result = ask(Client(*blocks))
    assert (result.reason, result.text) == ("no_valid_citation", module.REFUSAL)


@pytest.mark.parametrize(
    "blocks",
    [[_text("NOT_FOUND")], [_text("The passages do not say. ", _cite()), _text("NOT_FOUND")]],
)
def test_marker_anywhere_is_a_refusal(blocks: list) -> None:
    result = ask(Client(*blocks))
    assert (result.reason, result.text) == ("not_found", module.REFUSAL)
    assert result.input_tokens == 5000


def test_model_refusal_and_no_passages() -> None:
    assert ask(Client(stop="refusal")).reason == "model_refusal"
    client = Client()
    result = module.answer("q?", [], client, TODAY)
    assert (result.reason, result.text) == ("no_passages", module.REFUSAL)
    assert client.request is None


@pytest.mark.parametrize("client", [Client(stop="max_tokens"), Client(error=True)])
def test_failure_is_not_a_refusal_and_leaks_nothing(client: Client) -> None:
    with pytest.raises(module.AnswerFailed) as error:
        ask(client)
    assert "secret" not in str(error.value)


@pytest.mark.parametrize(
    ("ended", "shown"), [(date(2020, 1, 1), True), (date(2030, 1, 1), False), (None, False)]
)
def test_source_list_warns_about_ended_version(ended: date | None, shown: bool) -> None:
    result = ask(Client(_text("Claim.", _cite())), _passage(0, ended=ended))
    assert ("this version ended 2020-01-01" in module.render(result)) is shown
    assert (result.segments[0].citations[0].version_ended_on is not None) is shown


def test_data_date_is_shown_only_with_sources() -> None:
    old, new = date(2026, 12, 1), date(2026, 12, 22)
    passages = (
        replace(_passage(0), source_downloaded_on=new),
        replace(_passage(1), source_downloaded_on=old),
    )
    both = ask(Client(_text("Claim.", _cite(0), _cite(1))), *passages)
    assert "CMS export downloaded 2026-12-01; it may lag" in module.render(both)
    assert "CMS export" not in module.render(ask(Client(_text("Claim.", _cite()))))
    assert "CMS export" not in module.render(ask(Client(_text("NOT_FOUND")), *passages))


def test_request_shape_and_ended_label() -> None:
    client = Client(_text("x", _cite()))
    ask(client, _passage(0, ended=date(2020, 1, 1)), _passage(1, ended=date(2030, 1, 1)))
    request = client.request
    assert (request["model"], request["output_config"]) == (module.MODEL, {"effort": "low"})
    # A replaced version must never be described as a withdrawn policy.
    assert "VERSION ENDED" in request["system"] and "RETIRED" not in request["system"]
    assert "temperature" not in request and "thinking" not in request
    old, future, question = request["messages"][0]["content"]
    assert old["title"] == "Title 0 [VERSION ENDED on 2020-01-01]" and future["title"] == "Title 1"
    assert old["source"] == "doc-0#0" and old["citations"] == {"enabled": True}
    assert [b["text"] for b in old["content"]] == ["first line 0", "second line 0"]
    assert question["text"].endswith("Question: q?") and "2026-12-23" in question["text"]
