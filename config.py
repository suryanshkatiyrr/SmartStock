import os
from datetime import timedelta
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")


def normalize_database_url(raw_url: str | None) -> str:
    """Normalize local SQLite or Render PostgreSQL DATABASE_URL for SQLAlchemy 2 + psycopg."""
    if not raw_url:
        return f"sqlite:///{(BASE_DIR / 'instance' / 'smartstock.db').as_posix()}"
    url = raw_url.strip()
    if url.startswith("postgres://"):
        url = "postgresql+psycopg://" + url[len("postgres://") :]
    elif url.startswith("postgresql://"):
        url = "postgresql+psycopg://" + url[len("postgresql://") :]
    return url


def build_engine_options(db_uri: str) -> dict:
    """Return engine options appropriate for the active database backend."""
    if db_uri.startswith("sqlite"):
        return {"connect_args": {"check_same_thread": False}}
    return {
        "pool_pre_ping": True,
        "pool_recycle": 300,
        "pool_size": 3,
        "max_overflow": 2,
    }


DEV_DEFAULT_SECRET_KEY = "smartstock-dev-secret-key-change-me"


class Config:
    """Base application configuration."""

    SECRET_KEY = os.environ.get("SECRET_KEY") or DEV_DEFAULT_SECRET_KEY
    SQLALCHEMY_DATABASE_URI = normalize_database_url(os.environ.get("DATABASE_URL"))
    SQLALCHEMY_TRACK_MODIFICATIONS = False
    SQLALCHEMY_ENGINE_OPTIONS = build_engine_options(SQLALCHEMY_DATABASE_URI)

    MAX_CONTENT_LENGTH = 4 * 1024 * 1024  # 4 MB request cap

    WTF_CSRF_ENABLED = True
    WTF_CSRF_TIME_LIMIT = 3600

    RATELIMIT_ENABLED = os.environ.get("RATELIMIT_ENABLED", "1") == "1"
    RATELIMIT_HEADERS_ENABLED = True

    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Lax"
    REMEMBER_COOKIE_HTTPONLY = True
    REMEMBER_COOKIE_SAMESITE = "Lax"
    PERMANENT_SESSION_LIFETIME = timedelta(hours=8)

    APP_NAME = os.environ.get("APP_NAME", "SmartStock")
    CURRENCY_SYMBOL = os.environ.get("CURRENCY_SYMBOL", "$")

    # Phase 5 AI Business Assistant provider configuration (env-var backed only)
    AI_PROVIDER = os.environ.get("AI_PROVIDER", "none").strip().lower()
    AI_API_KEY = os.environ.get("AI_API_KEY", "").strip()
    AI_MODEL = os.environ.get("AI_MODEL", "").strip()
    AI_BASE_URL = os.environ.get("AI_BASE_URL", "").strip()
    AI_TIMEOUT_SECONDS = float(os.environ.get("AI_TIMEOUT_SECONDS", "12") or "12")


class DevelopmentConfig(Config):
    """Development configuration."""

    DEBUG = True


class TestingConfig(Config):
    """Testing configuration using isolated in-memory SQLite."""

    TESTING = True
    DEBUG = False
    SQLALCHEMY_DATABASE_URI = "sqlite:///:memory:"
    SQLALCHEMY_ENGINE_OPTIONS = {"connect_args": {"check_same_thread": False}}
    WTF_CSRF_ENABLED = False
    RATELIMIT_ENABLED = False
    AI_PROVIDER = "none"
    AI_API_KEY = ""
    AI_TIMEOUT_SECONDS = 2.0


class ProductionConfig(Config):
    """Production configuration for Render / HTTPS deployments."""

    DEBUG = False
    SESSION_COOKIE_SECURE = os.environ.get("SESSION_COOKIE_SECURE", "1") == "1"
    REMEMBER_COOKIE_SECURE = os.environ.get("SESSION_COOKIE_SECURE", "1") == "1"
    PREFERRED_URL_SCHEME = "https"


config_by_name = {
    "development": DevelopmentConfig,
    "testing": TestingConfig,
    "production": ProductionConfig,
}
