"""Application configuration, read from the environment.

Every setting has a safe local default so the stack starts with no `.env`
file at all. Production-only safety checks live in `check_config`, which the
app factory runs at startup.
"""

import logging
import os
from pathlib import Path

from dotenv import load_dotenv

# Load backend/.env (gitignored) into the process environment before any
# os.getenv() calls below. Safe to call even when the file is absent.
load_dotenv(Path(__file__).resolve().parent.parent / ".env")

log = logging.getLogger("allergymap.config")

#: Values that ship in example files and defaults. A deployment reachable over
#: HTTPS must not run with one of these as its secret key.
PLACEHOLDER_SECRET_KEYS = frozenset({
    "",
    "dev-secret-key",
    "change-me",
    "change-me-in-production",
})

#: Mail backends `app.services.mailer` knows how to use.
MAIL_BACKENDS = ("console", "resend", "memory")


def _env_bool(name: str, default: bool) -> bool:
    """Read a true/false environment variable.

    Args:
        name: Variable name.
        default: Value when the variable is unset or empty.

    Returns:
        True for "1", "true", "yes" or "on" (any case), False for anything else.
    """
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


def _env_int(name: str, default: int) -> int:
    """Read a non-negative integer environment variable.

    Args:
        name: Variable name.
        default: Value when the variable is unset or empty.

    Returns:
        The parsed integer.

    Raises:
        ValueError: If the value is not a non-negative integer. Failing at
            startup is better than silently running with a wrong setting.
    """
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    value = int(raw.strip())
    if value < 0:
        raise ValueError(f"{name} must be >= 0.")
    return value


class BaseConfig:
    SECRET_KEY = os.getenv("SECRET_KEY", "dev-secret-key")
    MONGO_URI = os.getenv("MONGO_URI", "mongodb://localhost:27017/allergymap")

    # Google Maps Platform Pollen API key — primary pollen data source.
    # Falls back to Open-Meteo (no key required) when unset. Never hard-code
    # this value; it must come from backend/.env or the environment.
    GOOGLE_POLLEN_API_KEY = os.getenv("GOOGLE_POLLEN_API_KEY", "")

    #: Largest request body accepted (Flask answers 413 above it). The API only
    #: ever receives small JSON documents.
    MAX_CONTENT_LENGTH = 1024 * 1024

    # ── Accounts and sessions (see app/utils/auth.py) ─────────────────────
    #: How long a sign-in lasts before the participant has to sign in again.
    SESSION_LIFETIME_DAYS = _env_int("SESSION_LIFETIME_DAYS", 14)
    #: Send the session cookie only over HTTPS. True on the deployed site;
    #: false for the local stack, which is plain http://localhost.
    SESSION_COOKIE_SECURE = _env_bool("SESSION_COOKIE_SECURE", False)
    #: Reverse proxies in front of Flask whose X-Forwarded-* headers are
    #: trusted: 1 behind nginx (docker) or Render, 0 when `run.py` is exposed
    #: directly. Trusting the header with no proxy in front would let any
    #: client choose the IP address the throttling sees.
    TRUSTED_PROXY_COUNT = _env_int("TRUSTED_PROXY_COUNT", 0)
    #: Create/refresh MongoDB indexes when the app starts (app/db_indexes.py).
    ENSURE_INDEXES = _env_bool("ENSURE_INDEXES", True)

    # ── Email (see app/services/mailer.py) ────────────────────────────────
    #: "console" prints messages to the backend log (development, review);
    #: "resend" sends them through Resend's HTTPS API (the deployed site).
    MAIL_BACKEND = os.getenv("MAIL_BACKEND", "console").strip().lower()
    #: Sender, e.g. "AllergyMap <no-reply@your-domain.gr>". Required by Resend,
    #: and the domain must be verified in the Resend dashboard. The console
    #: backend prints a placeholder when it is unset.
    MAIL_FROM = os.getenv("MAIL_FROM", "")
    RESEND_API_KEY = os.getenv("RESEND_API_KEY", "")
    #: Send email on a background thread, so a request that sends a message
    #: takes as long as one that does not (see routes/auth.py for why).
    MAIL_ASYNC = _env_bool("MAIL_ASYNC", True)
    #: Public address of the site, used for links inside emails. Optional.
    APP_BASE_URL = os.getenv("APP_BASE_URL", "").rstrip("/")


class DevelopmentConfig(BaseConfig):
    DEBUG = True


class ProductionConfig(BaseConfig):
    DEBUG = False


class TestingConfig(BaseConfig):
    """Settings for the automated tests: no network, no real database."""

    TESTING = True
    SECRET_KEY = "test-secret-key"
    MONGO_URI = "mongodb://localhost:27017/allergymap_test"
    ENSURE_INDEXES = False     # the tests build indexes on mongomock themselves
    MAIL_BACKEND = "memory"
    MAIL_ASYNC = False
    SESSION_COOKIE_SECURE = False
    TRUSTED_PROXY_COUNT = 0


config_by_name = {
    "development": DevelopmentConfig,
    "production": ProductionConfig,
    "testing": TestingConfig,
}


def mail_is_configured(config) -> bool:
    """Report whether the configured mail backend can actually send.

    Args:
        config: The Flask config mapping.

    Returns:
        False when the Resend backend is selected but its key or sender is
        missing, True otherwise.
    """
    if config.get("MAIL_BACKEND") == "resend":
        return bool(config.get("RESEND_API_KEY")) and bool(config.get("MAIL_FROM"))
    return True


def check_config(config) -> None:
    """Refuse to start with settings that are unsafe or cannot work.

    Two rules, chosen so that the local review stack (plain http, console
    mail) always starts while a real deployment cannot run misconfigured:

    * A site that sends its session cookie only over HTTPS is reachable by
      other people, so it must not use a placeholder `SECRET_KEY`. The key
      protects the stored email-code hashes (app/services/otp.py).
    * An unknown `MAIL_BACKEND` is a typo, not a choice.

    A Resend backend without its key or sender is logged as an error rather
    than refused: the map and the dashboard are public and keep working, and
    the sign-up endpoints answer 503 until the key is set.

    Args:
        config: The Flask config mapping.

    Raises:
        RuntimeError: When one of the rules above is broken.
    """
    backend = config.get("MAIL_BACKEND")
    if backend not in MAIL_BACKENDS:
        raise RuntimeError(
            f"MAIL_BACKEND={backend!r} is not one of: {', '.join(MAIL_BACKENDS)}."
        )

    placeholder_key = config.get("SECRET_KEY", "") in PLACEHOLDER_SECRET_KEYS
    if placeholder_key and config.get("SESSION_COOKIE_SECURE"):
        raise RuntimeError(
            "SECRET_KEY is empty or a placeholder on an HTTPS deployment. "
            "Set a long random value, e.g. "
            "python -c \"import secrets; print(secrets.token_urlsafe(48))\"."
        )
    if placeholder_key and not config.get("TESTING"):
        log.warning("SECRET_KEY is a placeholder; fine for local review only.")

    if not mail_is_configured(config):
        log.error(
            "MAIL_BACKEND=resend but RESEND_API_KEY or MAIL_FROM is missing: "
            "sign-up and password reset will answer 503 until they are set."
        )
