"""Local PDF identity checks for the E2 upload form."""

import re
import subprocess
import tempfile
import unicodedata

_DOI = re.compile(r"\b10\.\d{4,9}/[-.\w;()/:+#]+", re.I)


def _rewind_upload(upload):
    # Discard Python read-ahead before and after the child moves the shared fd.
    upload.seek(0, 2)
    upload.seek(0)


def _pdf_identity(upload, doi):
    """Only block an explicit, unambiguous first-page article DOI conflict."""
    try:
        with tempfile.TemporaryFile() as output:
            _rewind_upload(upload)
            subprocess.run(
                ["pdftotext", "-f", "1", "-l", "2", "-enc", "UTF-8", "-", "-"],
                stdin=upload, stdout=output, stderr=subprocess.DEVNULL,
                timeout=10, check=True,
            )
            output.seek(0)
            text = output.read(256 * 1024).decode("utf-8", errors="replace")
    except (OSError, subprocess.SubprocessError):
        return "unknown"
    finally:
        _rewind_upload(upload)
    text = unicodedata.normalize("NFKC", text).casefold()
    pages = text.split("\f")
    first = re.split(r"(?m)^\s*(?:references|bibliography)\s*$", pages[0])[0]
    target = doi.casefold()
    found = {value.rstrip(".,") for value in _DOI.findall(first)}
    if found == {target}:
        return "matched"
    if target in found:
        return "unknown"
    if len(found) == 1 and re.search(
        r"(?m)^\s*(?:doi\s*[:：]\s*|https?://(?:dx\.)?doi\.org/)10\.\d{4,9}/", first
    ):
        return "mismatch"
    if not found and len(pages) > 1 and {
        value.rstrip(".,") for value in _DOI.findall(pages[1])
    } == {target}:
        return "matched"
    return "unknown"
