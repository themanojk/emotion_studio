"""Logging for the CLI, API and workers.

Console: INFO by default, DEBUG with -v, WARNING and up with -q.
File: data/logs/emotion-clips.log, always DEBUG, rotated at 10 MB (5 kept).
Every line carries the context that is set (tenant, source, run), e.g.

  [08:41:07] INFO  pipeline.clips      source=3 run=12 | step: clip 2/5 at 0:17:09
"""

from __future__ import annotations

import contextvars
import json
import logging
import logging.handlers
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import ClassVar

_context: contextvars.ContextVar[dict[str, object]] = contextvars.ContextVar("log_context")
NOISY = (
    "urllib3",
    "httpx",
    "httpcore",
    "numba",
    "matplotlib",
    "speechbrain",
    "pyannote",
    "fsspec",
    "filelock",
    "huggingface_hub",
    "alembic.runtime.plugins",
    "multipart",
    "PIL",
    "asyncio",
)


# database work of the current request or job: {"queries": n, "ms": total}, see db/session.py
db_stats: contextvars.ContextVar[dict[str, float] | None] = contextvars.ContextVar("db_stats", default=None)


def bind_context(**fields: object) -> contextvars.Token[dict[str, object]]:
    """Like log_context, for code that cannot use a with-block. Undo with reset_context(token)."""
    return _context.set({**_context.get({}), **{k: v for k, v in fields.items() if v is not None}})


def reset_context(token: contextvars.Token[dict[str, object]]) -> None:
    _context.reset(token)


@contextmanager
def log_context(**fields: object) -> Iterator[None]:
    """Attach fields (tenant, source, run, ...) to every log line inside the block."""
    token = _context.set({**_context.get({}), **{k: v for k, v in fields.items() if v is not None}})
    try:
        yield
    finally:
        _context.reset(token)


class _ContextFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        ctx = _context.get({})
        record.ctx = " ".join(f"{k}={v}" for k, v in ctx.items())
        record.ctx_fields = ctx
        record.short_name = record.name.removeprefix("emotion_clips.")
        return True


class _ConsoleFormatter(logging.Formatter):
    COLOURS: ClassVar[dict[str, str]] = {
        "DEBUG": "\033[2m",
        "WARNING": "\033[33m",
        "ERROR": "\033[31m",
        "CRITICAL": "\033[1;31m",
    }

    def __init__(self, colour: bool) -> None:
        super().__init__()
        self.colour = colour

    def format(self, record: logging.LogRecord) -> str:
        ts = datetime.fromtimestamp(record.created).strftime("%H:%M:%S")
        ctx = f"{getattr(record, 'ctx', '')} | " if getattr(record, "ctx", "") else ""
        name = getattr(record, "short_name", record.name)
        line = f"[{ts}] {record.levelname:<5} {name:<18} {ctx}{record.getMessage()}"
        if record.exc_info:
            line += "\n" + self.formatException(record.exc_info)
        if self.colour and record.levelname in self.COLOURS:
            line = f"{self.COLOURS[record.levelname]}{line}\033[0m"
        return line


class _FileFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        ts = datetime.fromtimestamp(record.created).isoformat(timespec="milliseconds")
        ctx = f" [{getattr(record, 'ctx', '')}]" if getattr(record, "ctx", "") else ""
        line = f"{ts} {record.levelname:<8} {record.name}:{record.lineno}{ctx} {record.getMessage()}"
        if record.exc_info:
            line += "\n" + self.formatException(record.exc_info)
        return line


class _JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        out = {
            "ts": datetime.fromtimestamp(record.created, UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
            **getattr(record, "ctx_fields", {}),
        }
        if record.exc_info:
            out["exc"] = self.formatException(record.exc_info)
        return json.dumps(out, ensure_ascii=False, default=str)


def setup_logging(
    verbosity: int = 0, log_dir: Path | None = None, json_lines: bool = False, level: str | None = None
) -> None:
    """verbosity: -1 quiet (warnings and errors), 0 info, 1+ debug. Safe to call more than once."""
    console_level = level or {-1: "WARNING", 0: "INFO"}.get(verbosity, "DEBUG")
    root = logging.getLogger()
    for h in list(root.handlers):
        root.removeHandler(h)
    root.setLevel(logging.DEBUG)
    flt = _ContextFilter()

    console = logging.StreamHandler(sys.stderr)
    console.setLevel(console_level)
    console.addFilter(flt)
    console.setFormatter(_JsonFormatter() if json_lines else _ConsoleFormatter(sys.stderr.isatty()))
    root.addHandler(console)

    if log_dir is not None:
        try:
            log_dir.mkdir(parents=True, exist_ok=True)
            fh = logging.handlers.RotatingFileHandler(
                log_dir / "emotion-clips.log", maxBytes=10_000_000, backupCount=5, encoding="utf-8"
            )
            fh.setLevel(logging.DEBUG)
            fh.addFilter(flt)
            fh.setFormatter(_FileFormatter())
            root.addHandler(fh)
        except OSError as e:  # read-only disk etc.: keep going with the console only
            logging.getLogger(__name__).warning("Log file disabled: %s", e)

    for name in NOISY:  # third-party chatter only at WARNING, even with -v
        logging.getLogger(name).setLevel(logging.WARNING)
    # the API logs every request itself (with user, timing and database work): uvicorn's own
    # access line would only repeat it with less
    logging.getLogger("uvicorn.access").setLevel(logging.WARNING)
    logging.captureWarnings(True)
