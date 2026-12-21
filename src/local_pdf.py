"""Shared path and validation rules for local Phase E2 PDFs."""

import shutil
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import BinaryIO


def pdf_directory_name(doi: str) -> str:
    """Return the per-DOI directory name used by Phase E2.

    Parameters
    ----------
    doi : str
        Stored paper DOI.

    Returns
    -------
    str
        The directory name, with DOI separators removed.
    """
    return doi.replace("/", "_").replace("\\", "_").replace("..", "_")


def local_pdf_path(root: Path, doi: str) -> Path:
    """Resolve the regular per-paper PDF location under the configured root.

    Parameters
    ----------
    root : Path
        MinerU output directory.
    doi : str
        Stored paper DOI.

    Returns
    -------
    Path
        Paper PDF path under the configured root.

    Raises
    ------
    ValueError
        The directory name is invalid or the destination uses a symbolic link.
    """
    root = root.resolve()
    directory = root / pdf_directory_name(doi)
    path = directory / "paper.pdf"
    if directory.parent != root or directory.is_symlink() or path.is_symlink():
        raise ValueError("Unsafe local PDF path")
    return path


def is_valid_pdf_stream(stream: BinaryIO) -> bool:
    """Check PDF boundary markers and rewind the stream.

    Parameters
    ----------
    stream : BinaryIO
        Seekable binary input.

    Returns
    -------
    bool
        Whether both markers are present. This does not validate PDF structure.
    """
    try:
        stream.seek(0)
        if stream.read(5) != b"%PDF-":
            return False
        size = stream.seek(0, 2)
        stream.seek(max(0, size - 1024))
        return stream.read(1024).rstrip(b" \t\r\n\f\x00").endswith(b"%%EOF")
    finally:
        stream.seek(0)


def is_valid_pdf_file(path: Path) -> bool:
    """Check whether a readable file has both PDF boundary markers.

    Parameters
    ----------
    path : Path
        Local file to check.

    Returns
    -------
    bool
        Whether the file has both PDF boundary markers.
    """
    try:
        if path.is_file():
            with path.open("rb") as stream:
                return is_valid_pdf_stream(stream)
    except OSError:
        pass
    return False


def store_pdf_if_missing(path: Path, source: BinaryIO) -> bool:
    """Publish a complete PDF while preserving any valid local copy.

    Parameters
    ----------
    path : Path
        Destination in the paper's E2 directory.
    source : BinaryIO
        Validated PDF stream positioned at the beginning.

    Returns
    -------
    bool
        Whether the stream was installed at the destination.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, delete=False) as staged:
        staged_path = Path(staged.name)
        try:
            expected_size = source.seek(0, 2)
            source.seek(0)
            shutil.copyfileobj(source, staged)
            if staged.tell() != expected_size or not is_valid_pdf_stream(staged):
                raise ValueError("PDF 文件不完整，请重新下载")
            staged.close()
            try:
                path.hardlink_to(staged_path)
            except FileExistsError:
                if is_valid_pdf_file(path):
                    return False
                staged_path.replace(path)
            return True
        finally:
            staged_path.unlink(missing_ok=True)
