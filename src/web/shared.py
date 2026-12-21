"""Resources shared across WebUI routers."""

import threading
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlsplit

from fastapi.templating import Jinja2Templates

from config import DB_PATH
from db.database import DatabaseClient

HERE = Path(__file__).parent
templates = Jinja2Templates(directory=str(HERE / "templates"))
_DATABASE_INIT_LOCK = threading.Lock()
_INITIALIZED_DATABASE_PATHS: set[str] = set()


def _ensure_database_initialized(database: DatabaseClient) -> None:
    """Run expensive schema/data migrations once per WebUI database path."""
    database_key = str(Path(DB_PATH).resolve())
    if database_key in _INITIALIZED_DATABASE_PATHS:
        return
    with _DATABASE_INIT_LOCK:
        if database_key in _INITIALIZED_DATABASE_PATHS:
            return
        database.init_db_papers()
        _INITIALIZED_DATABASE_PATHS.add(database_key)


@contextmanager
def open_database():
    """Open a request-scoped connection and initialize the database once per path.

    Yields
    ------
    DatabaseClient
        Initialized client closed on normal return or exception.
    """
    with DatabaseClient(DB_PATH) as database:
        _ensure_database_initialized(database)
        yield database


def _external_paper_url(value):
    """Allow only absolute HTTP(S) paper links with a valid host."""
    url = (value or "").strip()
    try:
        parsed = urlsplit(url)
        if parsed.scheme in {"http", "https"} and parsed.hostname and parsed.username is None:
            return url
    except ValueError:
        pass
    return ""


def _is_report_path_in_directory(file_path: Path, directory: Path) -> bool:
    """Return whether a resolved report path is contained by a report directory.

    Parameters
    ----------
    file_path : Path
        Candidate path, which may contain traversal components.
    directory : Path
        Directory that exclusively owns report files.
    """
    try:
        file_path.resolve().relative_to(directory.resolve())
    except ValueError:
        return False
    return True
