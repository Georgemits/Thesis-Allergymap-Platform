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
MAIL_BACKENDS = ("console", "smtp", "resend", "memory")

#: How the smtp backend protects the connection: a STARTTLS upgrade (port 587)
#: or TLS from the first byte (port 465). Plain-text SMTP is not offered: the
#: password would cross the network readable.
SMTP_SECURITY_MODES = ("starttls", "ssl")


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


def _env_str(name: str, default: str) -> str:
    """Read a text environment variable, treating a blank value as unset.

    docker-compose passes a variable written as ``${NAME:-}`` through as an
    empty string instead of leaving it out, so ``os.getenv(name, default)``
    alone would replace a sensible default with "".

    Args:
        name: Variable name.
        default: Value when the variable is unset or blank.

    Returns:
        The value without surrounding whitespace, or `default`.
    """
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    return raw.strip()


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
    #: Bring stored documents up to date when the app starts
    #: (app/db_upgrades.py): symptom reports from the 0-10 scale to 0-12.
    RUN_DATA_UPGRADES = _env_bool("RUN_DATA_UPGRADES", True)

    # ── Email (see app/services/mailer.py) ────────────────────────────────
    #: "console" prints messages to the backend log (development, review);
    #: "smtp" sends them through a mail server such as Gmail (the stack on
    #: your own machine); "resend" sends them through Resend's HTTPS API (the
    #: deployed site, whose free tier blocks SMTP).
    MAIL_BACKEND = _env_str("MAIL_BACKEND", "console").lower()
    #: Sender, e.g. "AllergyMap <no-reply@your-domain.gr>". Required by Resend,
    #: and the domain must be verified in the Resend dashboard. The smtp
    #: backend defaults to the SMTP_USERNAME address; the console backend
    #: prints a placeholder when it is unset.
    MAIL_FROM = os.getenv("MAIL_FROM", "").strip()
    RESEND_API_KEY = os.getenv("RESEND_API_KEY", "").strip()
    #: The smtp backend. The defaults suit Gmail: SMTP_USERNAME is the Gmail
    #: address and SMTP_PASSWORD a 16-letter app password
    #: (https://myaccount.google.com/apppasswords, needs 2-Step Verification),
    #: never the account's own password.
    SMTP_HOST = _env_str("SMTP_HOST", "smtp.gmail.com")
    SMTP_PORT = _env_int("SMTP_PORT", 587)
    #: "starttls" or "ssl" (SMTP_SECURITY_MODES). When unset it follows the
    #: port, so SMTP_PORT=465 alone is enough to switch to "ssl".
    SMTP_SECURITY = _env_str("SMTP_SECURITY", "ssl" if SMTP_PORT == 465 else "starttls").lower()
    SMTP_USERNAME = _env_str("SMTP_USERNAME", "")
    SMTP_PASSWORD = os.getenv("SMTP_PASSWORD", "")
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
    RUN_DATA_UPGRADES = False  # and run the upgrades themselves, where they test them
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
        False when the Resend backend lacks its key or sender, or the SMTP
        backend its server or login; True otherwise.
    """
    backend = config.get("MAIL_BACKEND")
    if backend == "resend":
        return bool(config.get("RESEND_API_KEY")) and bool(config.get("MAIL_FROM"))
    if backend == "smtp":
        return all(config.get(key) for key in ("SMTP_HOST", "SMTP_USERNAME", "SMTP_PASSWORD"))
    return True


def check_config(config) -> None:
    """Refuse to start with settings that are unsafe or cannot work.

    Two rules, chosen so that the local review stack (plain http, console
    mail) always starts while a real deployment cannot run misconfigured:

    * A site that sends its session cookie only over HTTPS is reachable by
      other people, so it must not use a placeholder `SECRET_KEY`. The key
      protects the stored email-code hashes (app/services/otp.py).
    * An unknown `MAIL_BACKEND` or `SMTP_SECURITY` is a typo, not a choice.

    A mail backend without its credentials is logged as an error rather than
    refused: the map and the dashboard are public and keep working, and the
    sign-up endpoints answer 503 until the credentials are set. The console
    backend is announced with a warning, because with it no email is ever
    sent -- the codes exist only in the log.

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
    if backend == "smtp" and config.get("SMTP_SECURITY") not in SMTP_SECURITY_MODES:
        raise RuntimeError(
            f"SMTP_SECURITY={config.get('SMTP_SECURITY')!r} is not one of: "
            f"{', '.join(SMTP_SECURITY_MODES)}."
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
        missing = {
            "resend": "RESEND_API_KEY or MAIL_FROM",
            "smtp": "SMTP_USERNAME or SMTP_PASSWORD",
        }.get(backend, "a setting")
        log.error(
            "MAIL_BACKEND=%s but %s is missing: sign-up and password reset "
            "will answer 503 until they are set.", backend, missing,
        )
    elif backend == "console" and not config.get("TESTING"):
        log.warning(
            "MAIL_BACKEND=console: sign-up and password-reset codes are written "
            "to this log, not emailed. Set MAIL_BACKEND=smtp (e.g. Gmail) or "
            "resend to send them."
        )
    elif backend == "smtp":
        log.info(
            "MAIL_BACKEND=smtp: sending through %s:%s (%s) as %s.",
            config.get("SMTP_HOST"), config.get("SMTP_PORT"),
            config.get("SMTP_SECURITY"), config.get("SMTP_USERNAME"),
        )
