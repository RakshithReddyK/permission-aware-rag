"""CMS National Coverage Determinations (NCDs): download once, parse into documents.

The text stays under data/ (gitignored); it is not committed.
"""

import csv
import hashlib
import io
import json
import warnings
import zipfile
from datetime import UTC, date, datetime
from pathlib import Path

import httpx
from bs4 import BeautifulSoup

from rag.sources import Document

URL = "https://downloads.cms.gov/medicare-coverage-database/downloads/exports/ncd.zip"
DIRECTORY = Path("data/cms")
POLICY_URL = "https://www.cms.gov/medicare-coverage-database/view/ncd.aspx?ncdid="
BLOCK_TAGS = ["p", "div", "li", "ul", "ol", "table", "tr", "h1", "h2", "h3", "h4", "h5", "h6"]
# Revision history is left out on purpose: it describes rules that no longer apply.
SECTIONS = [
    ("Item or service description", "itm_srvc_desc"),
    ("Indications and limitations of coverage", "indctn_lmtn"),
    ("Cross references", "xref_txt"),
    ("Other", "othr_txt"),
]
# (NCD_id, version) -> end date the export should carry. The 2026-12-26 export dropped TAVR's
# (NCD 20.32) without adding the replacement; the date is from the 2026-12-22 export and matches
# the live page, which shows a version effective that day. Unused once CMS exports that version.
END_DATE_CORRECTIONS = {("355", "2"): date(2026, 9, 10)}


def download(directory: Path = DIRECTORY, refresh: bool = False) -> Path:
    """Return the local archive, fetching it if missing or asked to. CMS updates it weekly."""
    archive, record = directory / "ncd.zip", directory / "ncd.meta.json"
    previous = json.loads(record.read_text()) if record.exists() else None
    fetched = refresh or not archive.exists()
    if fetched:
        response = httpx.get(URL, follow_redirects=True, timeout=120)
        response.raise_for_status()
        with zipfile.ZipFile(io.BytesIO(response.content)) as check:
            check.getinfo("ncd_csv.zip")  # a bad download must not replace a good copy
        directory.mkdir(parents=True, exist_ok=True)
        archive.write_bytes(response.content)
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    changed = bool(previous) and previous["sha256"] != digest
    if changed:
        warnings.warn(
            f"NCD data changed since {previous['downloaded']}: eval labels may no longer match",
            stacklevel=2,
        )
    if fetched or changed or not previous:
        record.write_text(
            json.dumps({"sha256": digest, "downloaded": datetime.now(UTC).date().isoformat()})
        )
    return archive


def html_to_text(html: str) -> str:
    """One line per block element. Inline tags such as <b> do not split a sentence."""
    soup = BeautifulSoup(" ".join(html.split()), "html.parser")
    for tag in soup.find_all(["br"]):
        tag.replace_with("\n")
    for cell in soup.find_all(["td", "th"]):
        # A lone paragraph in a cell must not push a row label off its numbers.
        if len(blocks := cell.find_all(BLOCK_TAGS)) == 1 and blocks[0].name in ("div", "p"):
            blocks[0].unwrap()
        cell.append(" ")
    for tag in soup.find_all(BLOCK_TAGS):
        tag.insert_before("\n")
        tag.append("\n")
    lines = (" ".join(line.split()) for line in soup.get_text().splitlines())
    return "\n".join(line for line in lines if line)


def _day(value: str) -> date | None:
    return datetime.fromisoformat(value).date() if value.strip() else None


def _current_versions(rows: list[dict[str, str]]) -> list[dict[str, str]]:
    """One row per policy: the newest version already in effect, else the newest.
    The table holds one row per version, so a later export may carry several."""
    today = datetime.now(UTC).date()

    def rank(row: dict[str, str]) -> tuple[bool, int]:
        return (_day(row["NCD_efctv_dt"]) or date.min) <= today, int(row["NCD_vrsn_num"])

    best: dict[str, dict[str, str]] = {}
    for row in rows:
        if row["NCD_id"] not in best or rank(row) > rank(best[row["NCD_id"]]):
            best[row["NCD_id"]] = row
    return list(best.values())


def parse(archive: Path) -> list[Document]:
    csv.field_size_limit(10**8)
    with zipfile.ZipFile(archive) as outer:
        inner = zipfile.ZipFile(io.BytesIO(outer.read("ncd_csv.zip")))
    record = archive.with_name("ncd.meta.json")  # written by download()
    downloaded = (
        date.fromisoformat(json.loads(record.read_text())["downloaded"]) if record.exists() else None
    )

    def rows(name: str) -> list[dict[str, str]]:
        return list(csv.DictReader(io.StringIO(inner.read(name).decode("utf-8"))))

    names = {r["bnft_ctgry_cd"]: r["bnft_ctgry_desc"] for r in rows("ncd_bnft_ctgry_ref.csv")}
    categories: dict[tuple[str, str], set[str]] = {}
    for r in rows("ncd_trkg_bnft_xref.csv"):
        key = (r["NCD_id"], r["NCD_vrsn_num"])
        categories.setdefault(key, set()).add(names[r["bnft_ctgry_cd"]])

    documents = []
    for r in _current_versions(rows("ncd_trkg.csv")):
        title = f"NCD {r['NCD_mnl_sect']}: {html_to_text(r['NCD_mnl_sect_title'])}"
        found = frozenset(categories.get((r["NCD_id"], r["NCD_vrsn_num"]), ()))
        effective, ended = _day(r["NCD_efctv_dt"]), _day(r["NCD_trmntn_dt"])
        ended = ended or END_DATE_CORRECTIONS.get((r["NCD_id"], r["NCD_vrsn_num"]))
        parts = [title]
        if ended:
            parts.append(f"Termination date: {ended.isoformat()}")
        if found:
            parts.append(f"Benefit categories: {', '.join(sorted(found))}")
        for heading, column in SECTIONS:
            if body := html_to_text(r[column]):
                parts += [heading, body]
        documents.append(
            Document(
                source_id=f"ncd-{r['NCD_id']}",
                version=int(r["NCD_vrsn_num"]),
                title=title,
                text="\n".join(parts),
                source_url=POLICY_URL + r["NCD_id"],
                effective_on=effective,
                version_ended_on=ended,
                categories=found,
                source_downloaded_on=downloaded,
            )
        )
    return documents
