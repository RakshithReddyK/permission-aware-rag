"""SEC 10-K filings: download once, split into one document per Item.

The filers are real public companies; the tenant that holds them, its users and
permissions are synthetic. Filings stay under data/ (gitignored).

    uv run --env-file .env python -m rag.sources.sec
"""

import hashlib
import json
import os
import re
import time
import warnings
from datetime import date
from pathlib import Path

import httpx
from bs4 import BeautifulSoup

from rag.sources import Document
from rag.sources.cms import html_to_text

# ticker -> SEC company number (CIK)
FILERS = {"wal": 1212545, "ewbc": 1069157, "cfr": 39263}
FISCAL_YEAR = 2025
DIRECTORY = Path("data/sec")

# Items we load: name, and the fewest characters a real section can have. A shorter
# one means the split is wrong, or the filing only points elsewhere.
ITEMS = {
    "1": ("Business", 5_000),
    "1A": ("Risk Factors", 10_000),
    "7": ("Management's Discussion and Analysis", 20_000),
    "7A": ("Market Risk", 50),
    "8": ("Financial Statements", 20_000),
}
# How every Item heading starts, including those we do not load: they end a section.
HEADINGS = {
    "1": "business", "1A": "risk factors", "1B": "unresolved", "1C": "cybersecurity",
    "2": "properties", "3": "legal", "4": "mine safety", "5": "market", "6": r"\[?reserved|selected",
    "7": "management", "7A": "quantitative", "8": "financial statements", "9": "changes",
    "9A": "controls", "9B": "other information", "9C": "disclosure", "10": "directors",
    "11": "executive", "12": "security ownership", "13": "certain relationships",
    "14": "principal account", "15": "exhibit", "16": "form 10-k",
}  # fmt: skip
ITEM_LINE = re.compile(r"^item\s*(\d{1,2}[a-c]?)\b\s*[.:\-–—|]*\s*(.*)$", re.IGNORECASE)
# Each of these pairs must touch, or restricted text could sit inside a more open Item.
ADJACENT = [("1", {"1A"}), ("1A", {"1B", "1C", "2"}), ("7", {"7A"}), ("7A", {"8"})]


def filing_text(html: str) -> str:
    """Visible text of a filing: hidden inline-XBRL data is removed first."""
    soup = BeautifulSoup(html, "html.parser")
    hidden = soup.find_all("ix:header") + soup.find_all(
        style=re.compile(r"display:\s*none", re.IGNORECASE)
    )
    for tag in hidden:
        tag.extract()
    return html_to_text(str(soup))


def _headings(lines: list[str]) -> list[tuple[int, str]]:
    """Lines that open an Item. "Item 1A of this report" mid-sentence does not count."""
    found = []
    for number, line in enumerate(lines):
        if not (match := ITEM_LINE.match(line)):
            continue
        item, rest = match[1].upper(), match[2]
        # The title may sit on the next line, when the heading is split across table cells.
        title = rest or (lines[number + 1] if number + 1 < len(lines) else "")
        if item in HEADINGS and re.match(HEADINGS[item], title, re.IGNORECASE):
            found.append((number, item))
    return found


def split_items(text: str) -> dict[str, str]:
    """Item -> its text. Raises ValueError rather than return a doubtful split."""
    lines = text.split("\n")
    headings = _headings(lines)
    # (start, end, next item) per Item. A section runs to the next *different* Item, so
    # repeated page headers stay inside it. The longest occurrence is the real one:
    # table-of-contents entries are short.
    best: dict[str, tuple[int, int, str | None]] = {}
    sizes: dict[str, int] = {}
    for position, (start, item) in enumerate(headings):
        end, following = next(
            ((s, i) for s, i in headings[position + 1 :] if i != item), (len(lines), None)
        )
        size = sum(len(line) + 1 for line in lines[start:end])
        if size > sizes.get(item, 0):
            best[item], sizes[item] = (start, end, following), size

    for item, (_, minimum) in ITEMS.items():
        if item not in best:
            raise ValueError(f"Item {item} heading not found")
        if sizes[item] < minimum:
            raise ValueError(f"Item {item} is only {sizes[item]} characters")
        if best[item][2] is None:
            raise ValueError(f"Item {item} has no following heading")
    starts = [best[item][0] for item in ITEMS]
    if starts != sorted(starts):
        raise ValueError("Items are out of order")
    for first, allowed in ADJACENT:
        _, end, following = best[first]
        if following not in allowed or (following in best and best[following][0] != end):
            raise ValueError(f"Item {first} does not end where the next Item starts")
    return {item: "\n".join(lines[best[item][0] : best[item][1]]) for item in ITEMS}


def _plain(line: str) -> str:
    return re.sub(r"[^a-z0-9]", "", line.lower())


def strip_furniture(body: str, company: str) -> str:
    """Drop running footers. A bare number goes only when it sits next to one, or ends
    the section: elsewhere it may be a table value."""
    lines = body.split("\n")
    footers = {"tableofcontents", _plain(company)}
    footer = [_plain(line) in footers for line in lines]
    kept = []
    for i, line in enumerate(lines):
        page_number = re.fullmatch(r"\d{1,3}", line) and (
            i == len(lines) - 1 or footer[i + 1] or (i > 0 and footer[i - 1])
        )
        if not footer[i] and not page_number:
            kept.append(line)
    return "\n".join(kept)


def pick_filing(submissions: dict, cik: int) -> tuple[str, str]:
    """(URL, filing date) of the 10-K for FISCAL_YEAR in an SEC submissions record."""
    recent = submissions["filings"]["recent"]
    for index, form in enumerate(recent["form"]):
        if form == "10-K" and recent["reportDate"][index].startswith(str(FISCAL_YEAR)):
            accession = recent["accessionNumber"][index].replace("-", "")
            name = recent["primaryDocument"][index]
            url = f"https://www.sec.gov/Archives/edgar/data/{cik}/{accession}/{name}"
            return url, recent["filingDate"][index]
    raise ValueError(f"no 10-K for {FISCAL_YEAR} under CIK {cik}")


def _get(url: str) -> httpx.Response:
    agent = os.environ.get("SEC_USER_AGENT", "")
    if "@" not in agent or not agent.isascii():
        # The value is not echoed: it holds the user's email.
        raise SystemExit("SEC_USER_AGENT needs a name and an email, in plain straight quotes")
    time.sleep(0.2)  # SEC allows 10 requests a second
    response = httpx.get(url, headers={"User-Agent": agent}, follow_redirects=True, timeout=120)
    response.raise_for_status()
    return response


def download(directory: Path = DIRECTORY) -> None:
    """Fetch filings that are not already on disk."""
    directory.mkdir(parents=True, exist_ok=True)
    for ticker, cik in FILERS.items():
        filing, record = directory / f"{ticker}.htm", directory / f"{ticker}.json"
        if filing.exists() and record.exists():
            continue
        submissions = _get(f"https://data.sec.gov/submissions/CIK{cik:010d}.json").json()
        url, filed = pick_filing(submissions, cik)
        content = _get(url).content
        filing.write_bytes(content)
        record.write_text(
            json.dumps(
                {
                    "company": submissions["name"],
                    "url": url,
                    "filed": filed,
                    "sha256": hashlib.sha256(content).hexdigest(),
                }
            )
        )


def parse(ticker: str, directory: Path = DIRECTORY) -> list[Document]:
    content = (directory / f"{ticker}.htm").read_bytes()
    meta = json.loads((directory / f"{ticker}.json").read_text())
    if hashlib.sha256(content).hexdigest() != meta["sha256"]:
        warnings.warn(f"{ticker}.htm changed since download", stacklevel=2)
    documents = []
    for item, body in split_items(filing_text(content.decode("utf-8", "replace"))).items():
        body = strip_furniture(body, meta["company"])
        title = f"{meta['company']} 10-K FY{FISCAL_YEAR}, Item {item}: {ITEMS[item][0]}"
        documents.append(
            Document(
                source_id=f"sec-{ticker}-{FISCAL_YEAR}-item-{item.lower()}",
                version=1,
                title=title,
                text=f"{title}\n{body}",
                source_url=meta["url"],
                effective_on=date.fromisoformat(meta["filed"]),
                version_ended_on=None,
                categories=frozenset({f"Item {item}"}),
            )
        )
    return documents


def main() -> None:
    download()
    for ticker in FILERS:
        print(f"===== {ticker}")
        try:
            documents = parse(ticker)
        except ValueError as error:
            print(f"SPLIT FAILED: {error}")
            continue
        for document in documents:
            flat = " ".join(document.text.split())
            print(f"--- {document.title} ({len(flat):,} characters)")
            print(f"  start: {flat[:200]}\n  end:   {flat[-200:]}")


if __name__ == "__main__":
    main()
