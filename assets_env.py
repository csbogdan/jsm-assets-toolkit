#!/usr/bin/env python3
"""Shared .env loading for the JSM Assets scripts.

Every script in this repo needs the same three things -- site, account email and API
token -- so they all read them from one gitignored .env file instead of repeating them
on the command line.

Precedence, highest first:

  1. explicit command-line flags
  2. real environment variables (an export, or a secrets manager injecting the value)
  3. the .env file
  4. an interactive prompt for whatever is still missing

Values already present in os.environ are never overwritten, which is what makes rule 2
beat rule 3. Values are never logged.

Recognised variables:

  ATLASSIAN_SITE           yourcompany.atlassian.net
  ATLASSIAN_EMAIL          the account the token belongs to
  ATLASSIAN_PAT_TOKEN      Atlassian Cloud PAT (ATLASSIAN_API_TOKEN / ATLASSIAN_TOKEN
                           are accepted aliases)

  ATLASSIAN_DST_SITE       destination overrides, used by sync_icons_schema.py;
  ATLASSIAN_DST_EMAIL      each falls back to the non-DST variable above when unset
  ATLASSIAN_DST_API_TOKEN
"""

import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, List, Optional, Tuple

DEFAULT_ENV_FILENAME = ".env"


def _default_log(level: str, msg: str) -> None:
    ts = datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
    print(f"[{ts}] [{level}] {msg}")


def _parse_env_line(raw: str) -> Optional[Tuple[str, str]]:
    line = raw.strip()
    if not line or line.startswith("#"):
        return None
    if line.startswith("export "):
        line = line[len("export "):].lstrip()
    key, sep, value = line.partition("=")
    key = key.strip()
    if not sep or not key:
        return None
    value = value.strip()
    if len(value) >= 2 and value[0] in "\"'" and value[-1] == value[0]:
        value = value[1:-1]
    else:
        comment = value.find(" #")
        if comment != -1:
            value = value[:comment].rstrip()
    return key, value


def load_env_file(
    explicit_path: Optional[str] = None,
    log: Callable[[str, str], None] = _default_log,
    start_dir: Optional[Path] = None,
) -> Optional[Path]:
    """Load KEY=VALUE pairs from a .env file into os.environ.

    Looked up as: `explicit_path` if given, then ./.env, then a .env in `start_dir` (the
    calling script's directory) and its parents. A missing `explicit_path` raises rather
    than silently falling back, so a typo'd --env-file is not mistaken for "no config".
    """
    if explicit_path:
        candidates = [Path(explicit_path).expanduser()]
    else:
        here = (start_dir or Path.cwd()).resolve()
        candidates = [Path.cwd() / DEFAULT_ENV_FILENAME]
        candidates += [d / DEFAULT_ENV_FILENAME for d in [here, *here.parents][:4]]

    path = next((c for c in candidates if c.is_file()), None)
    if path is None:
        if explicit_path:
            raise RuntimeError(f"--env-file not found: {explicit_path}")
        return None

    try:
        mode = path.stat().st_mode
        if mode & 0o077:
            log("WARN", f"{path} is readable by other users (mode {mode & 0o777:o}); "
                        f"run: chmod 600 {path}")
    except OSError:
        pass

    loaded = skipped = 0
    for raw in path.read_text(encoding="utf-8").splitlines():
        parsed = _parse_env_line(raw)
        if not parsed:
            continue
        key, value = parsed
        if key in os.environ:
            skipped += 1
            continue
        os.environ[key] = value
        loaded += 1

    detail = f" ({skipped} already set in the environment, left alone)" if skipped else ""
    log("INFO", f"Loaded {loaded} setting(s) from {path}{detail}")
    return path


def env_file_from_argv(argv: List[str]) -> Optional[str]:
    """Find --env-file before argparse runs.

    Argument defaults call os.getenv() while the parser is being built, so the file has to
    be loaded before that happens.
    """
    for i, arg in enumerate(argv):
        if arg == "--env-file" and i + 1 < len(argv):
            return argv[i + 1]
        if arg.startswith("--env-file="):
            return arg.split("=", 1)[1]
    return None


def env_token() -> Optional[str]:
    return (os.getenv("ATLASSIAN_PAT_TOKEN") or os.getenv("ATLASSIAN_API_TOKEN")
            or os.getenv("ATLASSIAN_TOKEN"))


def env_dst(name: str) -> Optional[str]:
    """Destination-side value, falling back to the source-side one."""
    return os.getenv(f"ATLASSIAN_DST_{name}") or (
        env_token() if name == "API_TOKEN" else os.getenv(f"ATLASSIAN_{name}")
    )


def add_env_file_argument(parser) -> None:
    parser.add_argument("--env-file", default=None,
                        help=f"Read credentials from this file instead of ./{DEFAULT_ENV_FILENAME} "
                             f"(real environment variables always win)")
