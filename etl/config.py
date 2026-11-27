"""Centralized .env and directory configuration."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

ROOT_DIR = Path(__file__).resolve().parent.parent
ENV_PATH = ROOT_DIR / ".env"
MAPPING_PATH = ROOT_DIR / "config" / "mapping.yml"
SQL_DIR = ROOT_DIR / "sql"
DATA_DIR = ROOT_DIR / "data"
INCOMING_DIR = DATA_DIR / "incoming"
STATE_DIR = DATA_DIR / "state"
STAGING_INIT_FLAG = STATE_DIR / "staging_initialized.flag"
LOGS_DIR = ROOT_DIR / "logs"
BATCH_LOGS_DIR = LOGS_DIR / "batches"


@dataclass(frozen=True)
class DbConfig:
    host: str
    port: int
    dbname: str
    user: str
    password: str
    sslmode: str = "require"

    def connect_kwargs(self) -> dict:
        return {
            "host": self.host,
            "port": self.port,
            "dbname": self.dbname,
            "user": self.user,
            "password": self.password,
            "sslmode": self.sslmode,
            "connect_timeout": 15,
        }


@dataclass(frozen=True)
class Settings:
    drive_folder_id: str
    target_sheets: tuple[str, ...]
    google_api_key: str
    staging_db: DbConfig
    business_db: DbConfig
    batch_size: int
    log_level: str
    schedule_mode: str
    schedule_minutes: int
    schedule_daily_at: str
    watch_interval_seconds: int
    api_host: str
    api_port: int
    api_key: str
    hop_home: str
    hop_project_name: str
    hop_run_config: str


def _db_from_env(prefix: str) -> DbConfig:
    host = os.getenv(f"{prefix}_HOST", "").strip()
    user = os.getenv(f"{prefix}_USER", "").strip()
    password = os.getenv(f"{prefix}_PASSWORD", "")
    if not host or not user or not password:
        raise RuntimeError(f"Missing required DB env vars for {prefix}_* in {ENV_PATH}")
    return DbConfig(
        host=host,
        port=int(os.getenv(f"{prefix}_PORT", "5432")),
        dbname=os.getenv(f"{prefix}_NAME", "postgres").strip(),
        user=user,
        password=password,
        sslmode=os.getenv(f"{prefix}_SSLMODE", "require").strip(),
    )


def load_settings(env_path: Path | None = None) -> Settings:
    load_dotenv(env_path or ENV_PATH, encoding="utf-8-sig", interpolate=False, override=False)
    sheets = tuple(
        s.strip()
        for s in os.getenv("DRIVE_TARGET_SHEETS", "LadiPageMP,LadiPageGD").split(",")
        if s.strip()
    )
    schedule_mode = os.getenv("ETL_SCHEDULE_MODE", "interval").strip().lower()
    if schedule_mode not in ("interval", "daily", "off"):
        schedule_mode = "interval"
    return Settings(
        drive_folder_id=os.getenv("DRIVE_FOLDER_ID", "1RpTQloCedjWesFJ5Hg4ZnQBDCgWVqhdp").strip(),
        target_sheets=sheets,
        google_api_key=os.getenv("GOOGLE_API_KEY", "").strip(),
        staging_db=_db_from_env("STAGING_DB"),
        business_db=_db_from_env("BUSINESS_DB"),
        batch_size=int(os.getenv("ETL_BATCH_SIZE", "1000")),
        log_level=os.getenv("ETL_LOG_LEVEL", "INFO").strip().upper(),
        schedule_mode=schedule_mode,
        schedule_minutes=max(1, int(os.getenv("ETL_SCHEDULE_MINUTES", "15"))),
        schedule_daily_at=os.getenv("ETL_SCHEDULE_DAILY_AT", "02:00").strip(),
        watch_interval_seconds=max(10, int(os.getenv("DRIVE_WATCH_INTERVAL_SECONDS", "60"))),
        api_host=os.getenv("API_HOST", "127.0.0.1").strip(),
        api_port=int(os.getenv("API_PORT", "8000")),
        api_key=os.getenv("API_KEY", "").strip(),
        hop_home=os.getenv("HOP_HOME", "C:/Users/minhd/apache-hop-2.20.0/hop").strip(),
        hop_project_name=os.getenv("HOP_PROJECT_NAME", "etl").strip(),
        hop_run_config=os.getenv("HOP_RUN_CONFIG", "local").strip(),
    )
