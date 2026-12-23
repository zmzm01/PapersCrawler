"""Create, verify and restore self-contained PapersCrawler data snapshots."""

import argparse
import hashlib
import json
import logging
import os
import sqlite3
import sys
import time
import zipfile
from contextlib import closing
from datetime import date, datetime
from pathlib import Path
from tempfile import TemporaryDirectory

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from local_pdf import is_valid_pdf_file, local_pdf_path

logger = logging.getLogger(__name__)
_FORMAT = "paperscrawler-v1"
_DATABASE = "papers.db"
_MANIFEST = "manifest.json"


def _readonly(path):
    return closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True))


def _snapshot(source, destination):
    deadline = time.monotonic() + 120

    def check_timeout(status, remaining, total):
        if status != sqlite3.SQLITE_DONE and time.monotonic() > deadline:
            raise TimeoutError("SQLite backup timed out")

    with _readonly(source) as database, closing(sqlite3.connect(destination)) as copy:
        database.backup(copy, pages=512, progress=check_timeout)
        copy.execute("PRAGMA journal_mode=DELETE")


def _inventory(path):
    """Derive the only permitted PDF paths from the database snapshot."""
    with _readonly(path) as database:
        database.execute("PRAGMA trusted_schema=OFF")
        if database.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            raise ValueError("SQLite integrity_check failed")
        if database.execute("PRAGMA foreign_key_check").fetchone():
            raise ValueError("SQLite foreign_key_check failed")
        count = database.execute("SELECT COUNT(*) FROM papers").fetchone()[0]
        rows = database.execute("SELECT doi FROM papers WHERE mineru_pdf_manual=1 ORDER BY doi")
        names = {}
        root = path.parent / "mineru_output"
        for (doi,) in rows:
            pdf = local_pdf_path(root, doi)
            name = pdf.relative_to(path.parent.resolve()).as_posix()
            if name in names:
                raise ValueError(f"Duplicate PDF path for {doi}")
            names[name] = doi
    return count, names


def _transfer(source, destination):
    digest = hashlib.sha256()
    while chunk := source.read(1024 * 1024):
        digest.update(chunk)
        destination.write(chunk)
    return digest.hexdigest()


def _pack(data_dir, snapshot, archive, created):
    count, pdfs = _inventory(snapshot)
    hashes = {}
    with zipfile.ZipFile(archive, "x", compression=zipfile.ZIP_DEFLATED, compresslevel=1) as bundle:
        bundle.comment = f"{_FORMAT}:{archive.name}".encode()
        for name in [_DATABASE, *pdfs]:
            if name == _DATABASE:
                path = snapshot
            else:
                path = local_pdf_path(data_dir / "mineru_output", pdfs[name])
                if not is_valid_pdf_file(path):
                    raise ValueError(f"Missing or incomplete manual PDF: {pdfs[name]}")
            with path.open("rb") as source, bundle.open(name, "w", force_zip64=True) as target:
                hashes[name] = _transfer(source, target)
        bundle.writestr(_MANIFEST, json.dumps({
            "format": _FORMAT, "created": created.isoformat(), "papers": count,
            "sha256": hashes,
        }))


def _extract(bundle, name, directory, hashes):
    # Names come exclusively from constants and the validated DOI mapping.
    target = directory / name
    target.parent.mkdir(parents=True, exist_ok=True)
    with bundle.open(name) as source, target.open("xb") as output:
        if _transfer(source, output) != hashes[name]:
            raise ValueError(f"Checksum mismatch: {name}")
    return target


def _unpack(archive, directory):
    with zipfile.ZipFile(archive) as bundle:
        manifest = json.loads(bundle.read(_MANIFEST))
        if manifest["format"] != _FORMAT:
            raise ValueError("Unknown backup format")
        hashes = manifest["sha256"]
        names = bundle.namelist()
        if len(names) != len(set(names)) or set(names) != {*hashes, _MANIFEST}:
            raise ValueError("Invalid or duplicate backup entries")
        database = _extract(bundle, _DATABASE, directory, hashes)
        count, pdfs = _inventory(database)
        if count != manifest["papers"] or set(hashes) != {_DATABASE, *pdfs}:
            raise ValueError("Backup inventory does not match database")
        for name in pdfs:
            if not is_valid_pdf_file(_extract(bundle, name, directory, hashes)):
                raise ValueError(f"Incomplete PDF: {name}")
    return count, len(pdfs)


def verify_backup(archive, destination=None):
    """Check an archive and optionally publish an isolated restored directory.

    Parameters
    ----------
    archive : Path
        Trusted local ZIP backup.
    destination : Path, optional
        New data directory. Existing paths are never used for extraction.

    Returns
    -------
    tuple[int, int]
        Verified paper and manual PDF counts.
    """
    if destination is not None and os.path.lexists(destination):
        raise FileExistsError(f"Restore destination already exists: {destination}")
    parent = destination.parent if destination is not None else None
    with TemporaryDirectory(dir=parent, prefix=".pc-restore-") as work:
        stage = Path(work) / "data"
        stage.mkdir(mode=0o700)
        result = _unpack(archive, stage)
        if destination is not None:
            if os.path.lexists(destination):
                raise FileExistsError(destination)
            stage.rename(destination)
        return result


def _prune(directory, today):
    """Keep seven daily snapshots plus the latest from four earlier ISO weeks."""
    days = []
    for path in directory.glob("daily-????-??-??.zip"):
        try:
            day = date.fromisoformat(path.stem[6:])
        except ValueError:
            continue
        if day > today or path.is_symlink() or not path.is_file():
            continue
        try:
            with zipfile.ZipFile(path) as bundle:
                if bundle.comment == f"{_FORMAT}:{path.name}".encode():
                    days.append((day, path))
        except (zipfile.BadZipFile, OSError):
            logger.warning("Skipping unreadable archive during rotation: %s", path)
    days.sort(reverse=True)
    weeks = {day.isocalendar()[:2] for day, _ in days[:7]}
    max_weeks = len(weeks) + 4
    for index, (day, path) in enumerate(days):
        if index < 7:
            continue
        week = day.isocalendar()[:2]
        if week not in weeks and len(weeks) < max_weeks:
            weeks.add(week)
            continue
        path.unlink()


def create_backup(data_dir, directory=None, *, daily=False):
    """Publish a verified backup without replacing existing archives.

    Parameters
    ----------
    data_dir : Path
        Directory containing papers.db and mineru_output.
    directory : Path, optional
        Backup root, defaulting to PAPERSCRAWLER_BACKUP_DIR or data/backups.
    daily : bool, optional
        Reuse a verified snapshot for today and rotate automatic backups.

    Returns
    -------
    Path
        Published archive.
    """
    now = datetime.now().astimezone()
    directory = directory or Path(os.getenv("PAPERSCRAWLER_BACKUP_DIR") or data_dir / "backups")
    directory = directory.expanduser().resolve()
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    name = f"daily-{now:%Y-%m-%d}.zip" if daily else f"manual-{now:%Y%m%d-%H%M%S-%f}.zip"
    archive = directory / name
    if daily and archive.is_file() and not archive.is_symlink():
        with zipfile.ZipFile(archive) as bundle:
            if bundle.comment != f"{_FORMAT}:{name}".encode():
                raise ValueError(f"Unexpected file at daily backup path: {archive}")
        verify_backup(archive)
        return archive
    with TemporaryDirectory(dir=directory, prefix=".pc-backup-") as work:
        snapshot = Path(work) / _DATABASE
        staged = Path(work) / name
        _snapshot(data_dir / _DATABASE, snapshot)
        _pack(data_dir, snapshot, staged, now)
        staged.chmod(0o600)
        with staged.open("rb") as stream:
            os.fsync(stream.fileno())
        verify_backup(staged)
        os.link(staged, archive)
    if daily:
        _prune(directory, now.date())
    return archive


def main(argv=None):
    """Run a local backup operation.

    Parameters
    ----------
    argv : list[str], optional
        Command arguments, excluding the script name.

    Returns
    -------
    int
        Zero on success and one on failure.
    """
    load_dotenv(ROOT / ".env")
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    create = commands.add_parser("create", help="Create a manual backup")
    create.add_argument("--backup-dir", type=Path)
    for command in ("verify", "restore"):
        action = commands.add_parser(command)
        action.add_argument("archive", type=Path)
        if command == "restore":
            action.add_argument("destination", type=Path)
    args = parser.parse_args(argv)
    try:
        if args.command == "create":
            print(create_backup(ROOT / "data", args.backup_dir))
        else:
            papers, pdfs = verify_backup(args.archive, getattr(args, "destination", None))
            print(f"Verified {papers} papers and {pdfs} manual PDFs")
    except (OSError, sqlite3.Error, zipfile.BadZipFile, ValueError, KeyError, TypeError,
            RuntimeError) as error:
        logger.error("Backup %s failed: %s", args.command, error)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
