"""Structured file & console logging for ETL runs."""
from __future__ import annotations

import logging
import sys
from logging.handlers import RotatingFileHandler

from etl.config import LOGS_DIR


def get_logger(name: str = "etl", level: str = "INFO") -> logging.Logger:
    LOGS_DIR.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger(name)
    if logger.handlers:
        return logger

    numeric_level = getattr(logging, level.upper(), logging.INFO)
    logger.setLevel(numeric_level)
    fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(name)s - %(message)s")

    # Route < ERROR to stdout so Apache Hop GUI logs them as [Basic] rather than red [Error].
    out_h = logging.StreamHandler(sys.stdout)
    out_h.setFormatter(fmt)
    out_h.addFilter(lambda record: record.levelno < logging.ERROR)
    logger.addHandler(out_h)

    err_h = logging.StreamHandler(sys.stderr)
    err_h.setLevel(logging.ERROR)
    err_h.setFormatter(fmt)
    logger.addHandler(err_h)

    fh = RotatingFileHandler(
        LOGS_DIR / "etl_errors.log",
        maxBytes=5 * 1024 * 1024,
        backupCount=5,
        encoding="utf-8",
        delay=True,
    )
    fh.setLevel(logging.ERROR)
    fh.setFormatter(fmt)
    logger.addHandler(fh)
    return logger
