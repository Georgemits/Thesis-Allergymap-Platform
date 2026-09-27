"""Send one test email with the configured mail settings and report the result.

Sign-up sends its emails on a background thread, so when a code does not
arrive the reason is only in the backend log. This script sends a message in
the foreground and prints the mail server's answer, which turns checking a new
setup (a Gmail app password, say) into one command.

Usage (from the backend/ directory)::

    python scripts/send_test_email.py you@example.com

With Docker (from the docker/ directory, while the stack is running)::

    docker compose exec backend python scripts/send_test_email.py you@example.com

Exit status 0 when the mail server accepted the message, 1 otherwise.
"""

from __future__ import annotations

import argparse
import html
import os
import sys
from pathlib import Path

# Make `app` importable when the script is run as a file.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.config import check_config, config_by_name, mail_is_configured  # noqa: E402
from app.services import mailer  # noqa: E402


def load_config(config_name: str) -> dict:
    """Read the settings the app would run with, without starting the app.

    Args:
        config_name: A key of `app.config.config_by_name`.

    Returns:
        The upper-case settings of that configuration, as a plain mapping.
    """
    source = config_by_name[config_name]
    return {key: getattr(source, key) for key in dir(source) if key.isupper()}


def main(argv=None) -> int:
    """Send the test message.

    Args:
        argv: Command-line arguments; ``sys.argv[1:]`` when None.

    Returns:
        The exit status: 0 when the message was accepted, 1 otherwise.
    """
    parser = argparse.ArgumentParser(description="Send one AllergyMap test email.")
    parser.add_argument("to", help="recipient address")
    args = parser.parse_args(argv)

    config = load_config(os.getenv("FLASK_ENV", "development"))
    check_config(config)
    backend = config["MAIL_BACKEND"]
    if not mail_is_configured(config):
        print(f"Not sent: MAIL_BACKEND={backend}, but its settings are incomplete "
              "(see .env.example).")
        return 1

    text = (f"This message was sent by scripts/send_test_email.py with "
            f"MAIL_BACKEND={backend}. If you can read it, AllergyMap's sign-up "
            "and password-reset codes will arrive too.")
    try:
        mailer.send_email(config, args.to, "AllergyMap test email", text,
                          f"<p>{html.escape(text)}</p>")
    except mailer.MailError as exc:
        print(f"Not sent: {exc}")
        return 1

    if backend == "console":
        print("MAIL_BACKEND=console: the message was written to the log, not emailed.")
    else:
        print(f"Accepted for delivery to {args.to} (MAIL_BACKEND={backend}). "
              "Check the inbox, and the spam folder.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
