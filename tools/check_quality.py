"""Run the core offline checks with repository examples in an isolated tree."""

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

_ROOT = Path(__file__).resolve().parents[1]
_RULES = "E9,F,B,PLE,UP006,UP007,UP035,UP045,RUF034,RUF059,SIM114"


def _prepare(work):
    """Copy working sources, including new modules, without local data or secrets."""
    files = subprocess.check_output([
        "git", "ls-files", "--cached", "--others", "--exclude-standard", "-z", "--",
        "src", "tools", "tests", "templates", "report-site/scripts",
        "configs/keywords.yaml.example", "configs/prompts/*.yaml.example",
        ".coveragerc", "pytest.ini",
    ], cwd=_ROOT)
    for name in os.fsdecode(files).split("\0"):
        source = _ROOT / name
        if not name or not source.is_file() or source.is_symlink() or source.name == ".env":
            continue
        target = work / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)
        if target.name.endswith(".yaml.example"):
            shutil.copy2(target, target.with_suffix(""))
    for required in ("configs/keywords.yaml", "configs/prompts/relevance.yaml", ".coveragerc"):
        if not (work / required).is_file():
            raise FileNotFoundError(f"Missing required test input: {required}")
    for package in ("katex", "marked"):
        location = Path("report-site/node_modules") / package
        if (_ROOT / location).is_dir():
            shutil.copytree(_ROOT / location, work / location)


def main(argv=None):
    """Run lint, coverage and optional offline Chromium checks.

    Parameters
    ----------
    argv : list[str], optional
        Command arguments, excluding the program name.

    Returns
    -------
    int
        Zero if all requested checks passed, otherwise a nonzero exit code.
    """
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--browser", action="store_true", help="Also run offline Chromium tests")
    args = parser.parse_args(argv)
    commands = [
        ["ruff", "check", "src", "tools", "tests", "--select", _RULES],
        [sys.executable, "-m", "pytest", "-q", "tests", "--cov=src", "--cov-branch",
         "--cov-report=term:skip-covered", "--tb=short", "-rs"],
    ]
    if args.browser:
        commands.append([sys.executable, "-m", "pytest", "-q", "tests/real/check_web_ui.py"])
    with TemporaryDirectory(prefix="paperscrawler-check-") as directory:
        work = Path(directory)
        _prepare(work)
        env = dict(os.environ, PYTHONPATH=str(work / "src"))
        for key in ("COVERAGE_FILE", "COVERAGE_RCFILE", "PYTEST_ADDOPTS"):
            env.pop(key, None)
        env["PATH"] = os.pathsep.join((str(Path(sys.executable).parent), env["PATH"]))
        for command in commands:
            print("+", *command, flush=True)
            result = subprocess.run(command, cwd=work, env=env, check=False)
            if result.returncode:
                return result.returncode
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
