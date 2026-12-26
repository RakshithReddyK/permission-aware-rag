"""Parser tests on a tiny made-up archive: no network and no CMS text."""

import csv
import io
import json
import zipfile
from datetime import date
from pathlib import Path

import httpx
import pytest

from rag.sources import cms


def _csv(rows: list[dict[str, str]]) -> str:
    out = io.StringIO()
    writer = csv.DictWriter(out, fieldnames=list(rows[0]))
    writer.writeheader()
    writer.writerows(rows)
    return out.getvalue()


def _row(ncd_id: str, title: str, body: str, ended: str = "") -> dict[str, str]:
    return {
        "NCD_id": ncd_id, "NCD_vrsn_num": "2", "NCD_mnl_sect": f"{ncd_id}.1",
        "NCD_mnl_sect_title": title, "NCD_efctv_dt": "2020-01-01 00:00:00",
        "NCD_trmntn_dt": ended, "itm_srvc_desc": "", "indctn_lmtn": body, "xref_txt": "",
        "othr_txt": "", "rev_hstry": "OLD RULE",
    }


@pytest.fixture
def archive(tmp_path: Path) -> Path:
    body = (
        "<h3>Non-covered</h3><p>This is <b>not</b>\r\ncovered &amp; never was.</p>"
        "<ul><li>first</li><li>second<br>third</li></ul>"
        "<table><tr><td><div>a</div></td><td><p>b</p></td></tr></table>"
    )
    inner = io.BytesIO()
    with zipfile.ZipFile(inner, "w") as z:
        z.writestr(
            "ncd_trkg.csv",
            _csv([_row("1", "Widget", body),
                  _row("2", "Gadget", "<p>x</p>", "2021-06-30 00:00:00")]),
        )
        z.writestr("ncd_bnft_ctgry_ref.csv",
                   _csv([{"bnft_ctgry_cd": "7", "bnft_ctgry_desc": "Drugs and Biologicals"}]))
        z.writestr("ncd_trkg_bnft_xref.csv",
                   _csv([{"NCD_id": "1", "NCD_vrsn_num": "2", "bnft_ctgry_cd": "7"}]))
    path = tmp_path / "ncd.zip"
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("ncd_csv.zip", inner.getvalue())
    return path


def test_parse_keeps_structure(archive: Path) -> None:
    widget, gadget = cms.parse(archive)
    assert widget.text.splitlines() == [
        "NCD 1.1: Widget",
        "Benefit categories: Drugs and Biologicals",
        "Indications and limitations of coverage",
        "Non-covered",
        "This is not covered & never was.",
        "first",
        "second",
        "third",
        "a b",
    ]
    assert "OLD RULE" not in widget.text
    assert (widget.source_id, widget.version, widget.version_ended_on) == ("ncd-1", 2, None)
    assert widget.source_url.endswith("ncdid=1")
    assert gadget.categories == frozenset()
    assert gadget.version_ended_on == date(2021, 6, 30)
    assert "Termination date: 2021-06-30" in gadget.text


def test_missing_end_date_is_restored(archive: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        cms, "END_DATE_CORRECTIONS", {("1", "2"): date(2026, 9, 10), ("2", "2"): date(2000, 1, 1)}
    )
    widget, gadget = cms.parse(archive)
    assert widget.version_ended_on == date(2026, 9, 10)
    assert "Termination date: 2026-09-10" in widget.text
    assert gadget.version_ended_on == date(2021, 6, 30)  # a date in the export wins


def test_download_reuses_local_copy_and_warns_on_change(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cms.httpx, "get", lambda *a, **k: pytest.fail("should not download"))
    (tmp_path / "ncd.zip").write_bytes(b"one")
    cms.download(tmp_path)
    cms.download(tmp_path)
    (tmp_path / "ncd.zip").write_bytes(b"two")
    with pytest.warns(UserWarning, match="changed"):
        cms.download(tmp_path)


def test_newest_version_in_effect_wins() -> None:
    def row(version: str, effective: str) -> dict[str, str]:
        return {"NCD_id": "1", "NCD_vrsn_num": version, "NCD_efctv_dt": effective}

    rows = [row("3", "2026-01-01"), row("2", "2019-01-01"), row("4", "2999-01-01")]
    assert [r["NCD_vrsn_num"] for r in cms._current_versions(rows)] == ["3"]


def test_refresh_keeps_the_old_copy_if_the_download_is_bad(
    archive: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    directory = archive.parent
    good = archive.read_bytes()
    cms.download(directory)
    record = (directory / "ncd.meta.json").read_text()

    def bad(*args: object, **kwargs: object) -> httpx.Response:
        return httpx.Response(200, content=b"<html>error</html>", request=httpx.Request("GET", "x:/"))

    monkeypatch.setattr(cms.httpx, "get", bad)
    with pytest.raises(zipfile.BadZipFile):
        cms.download(directory, refresh=True)
    assert archive.read_bytes() == good and (directory / "ncd.meta.json").read_text() == record
    downloaded = date.fromisoformat(json.loads(record)["downloaded"])
    assert {d.source_downloaded_on for d in cms.parse(archive)} == {downloaded}
