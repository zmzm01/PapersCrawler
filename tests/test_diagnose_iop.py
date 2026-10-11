"""Offline checks for safe, read-only IOP diagnostics."""

import hashlib
import json
import sqlite3

from tools.diagnose_iop import _safe_error, inspect_html, main

DOI = "10.1088/1361-6587/aeb0c9"
CAPTCHA = "<html><title>Radware Bot Manager Captcha</title></html>"


def test_diagnostic_preserves_db_and_classifies_snapshots(tmp_path, capsys):
    """The CLI finds saved CAPTCHA evidence without migrating the paper DB."""
    database_path = tmp_path / "papers.db"
    connection = sqlite3.connect(database_path)
    connection.execute(
        "CREATE TABLE papers (doi TEXT, title TEXT, pdf_url TEXT, page_url TEXT, "
        "mineru_parse_status TEXT, mineru_parse_error TEXT)"
    )
    connection.execute(
        "CREATE TABLE paper_fulltext_locations "
        "(id INTEGER, doi TEXT, url TEXT, source TEXT, priority INTEGER)"
    )
    connection.execute("INSERT INTO papers VALUES (?, ?, ?, ?, ?, ?)", (
        DOI, "IOP paper", None, "https://doi.org/" + DOI, "failed",
        "https://username:password@example.test/?token=private",
    ))
    connection.execute("INSERT INTO paper_fulltext_locations VALUES (1, ?, ?, ?, 1)", (
        DOI, "https://username:password@iopscience.iop.org/article/"
        + DOI + "/pdf?token=private",
        "crossref",
    ))
    connection.commit()
    connection.close()
    checksum = hashlib.sha256(database_path.read_bytes()).digest()
    snapshot_dir = tmp_path / "snapshots"
    snapshot_dir.mkdir()
    snapshot = snapshot_dir / "error_https___doi_org_10_1088_1361-6587_aeb0c9.html"
    snapshot.write_text(CAPTCHA)
    output_root = tmp_path / "diagnostics"

    assert main([
        "--doi", DOI, "--db", str(database_path),
        "--snapshot-dir", str(snapshot_dir), "--output-root", str(output_root),
    ]) == 0

    report = json.loads(next(output_root.glob("run-*/results.json")).read_text())
    paper = report["papers"][0]
    assert paper["snapshots"]["classifications"] == {"bot_block": 1}
    assert paper["database"]["candidates"][0]["recognized_as_pdf"] is True
    assert hashlib.sha256(database_path.read_bytes()).digest() == checksum
    assert "password" not in json.dumps(report)
    assert "token=private" not in capsys.readouterr().out


def test_diagnostic_pdf_link_and_doi_mismatch():
    """Wrong article pages are distinguished from valid target metadata."""
    html = (
        f'<html><meta name="citation_doi" content="{DOI}">'
        '<meta name="citation_pdf_url" content="https://iopscience.iop.org/article/'
        f'{DOI}/pdf">'
        "</html>"
    )
    assert inspect_html(html, DOI)["classification"] == "pdf_link_found"
    assert (
        inspect_html(html, "10.1088/1361-6587/other")["classification"]
        == "doi_mismatch"
    )


def test_diagnostic_error_retains_details_without_url_credentials():
    """A real failure message remains useful while URL secrets are removed."""
    error = RuntimeError(
        "Navigation failed: https://username:password@example.test/pdf?token=private"
    )

    message = _safe_error(error)

    assert "Navigation failed" in message
    assert "https://example.test/pdf" in message
    assert "username" not in message
    assert "password" not in message
    assert "private" not in message
