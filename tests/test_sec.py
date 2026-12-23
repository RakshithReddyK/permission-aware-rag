"""Splitter tests on a made-up filing: no network and no SEC text."""

import pytest

from rag.sources import sec


def _body(word: str) -> str:
    return f"<p>{word} " + "filler " * 4000 + "</p>"


def _filing(*, drop: str = "") -> str:
    headings = [
        ("1", "Business", "BUSINESS"),
        ("1A", "Risk Factors", "RISK"),
        ("1B", "Unresolved Staff Comments", "NONE"),
        ("7", "Management's Discussion", "MDA"),
        ("7A", "Quantitative and Qualitative Disclosures", "MARKET"),
        ("8", "Financial Statements", "NUMBERS"),
        ("9", "Changes in Accountants", "END"),
    ]
    contents = "".join(
        f"<tr><td>Item {n}.</td><td>{title}</td><td>7</td></tr>" for n, title, _ in headings
    )
    sections = []
    for number, title, word in headings:
        if number == drop:
            title = "Something else"
        # Heading split across cells, with a non-breaking space, as real filings do it.
        sections.append(
            f"<table><tr><td><div>ITEM&#160;{number}.</div></td>"
            f"<td><div>{title.upper()}</div></td></tr></table>"
        )
        if number == "1":
            sections.append("<p>See <b>Item 1A. Risk Factors</b> for more.</p>")
            sections.append("<p>Item 1A of this report explains.</p>")
        sections.append(_body(word))
        sections.append(f"<div>Item {number}. {title} (continued)</div>")
    hidden = '<div style="display: none"><ix:header>SECRET</ix:header></div>'
    return f"<html><body>{hidden}<table>{contents}</table>{''.join(sections)}</body></html>"


def test_split_keeps_each_item_apart() -> None:
    items = sec.split_items(sec.filing_text(_filing()))
    assert list(items) == ["1", "1A", "7", "7A", "8"]
    assert "BUSINESS" in items["1"] and "RISK" not in items["1"]
    assert "explains" in items["1"]  # a mid-document reference does not end the section
    assert "RISK" in items["1A"] and "NONE" not in items["1A"]
    assert "NUMBERS" in items["8"] and "END" not in items["8"]
    assert "SECRET" not in "".join(items.values())


@pytest.mark.parametrize("missing", ["1A", "1B", "9"])
def test_doubtful_split_is_refused(missing: str) -> None:
    with pytest.raises(ValueError):
        sec.split_items(sec.filing_text(_filing(drop=missing)))


def test_footers_go_but_table_values_stay() -> None:
    body = "a\n15\nTable of Contents\nTotal\n42\nb\nACME BANK, INC.\n16\n17"
    assert sec.strip_furniture(body, "Acme Bank Inc") == "a\nTotal\n42\nb"


def test_pick_filing_takes_the_right_year_and_form() -> None:
    recent = {
        "form": ["10-Q", "10-K", "10-K"],
        "reportDate": ["2025-09-30", "2024-12-31", "2025-12-31"],
        "accessionNumber": ["1-1-1", "2-2-2", "0000-26-7"],
        "primaryDocument": ["q.htm", "old.htm", "k.htm"],
        "filingDate": ["2025-11-01", "2025-02-01", "2026-02-01"],
    }
    assert sec.pick_filing({"filings": {"recent": recent}}, 5) == (
        "https://www.sec.gov/Archives/edgar/data/5/0000267/k.htm",
        "2026-02-01",
    )


@pytest.mark.parametrize("value", ["", "no email here", "“A a@b.co”"])
def test_bad_user_agent_is_refused_without_echoing_it(
    value: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SEC_USER_AGENT", value)
    with pytest.raises(SystemExit) as error:
        sec._get("https://example.invalid")
    assert not value or value not in str(error.value)
