"""Outgoing email: the verification and password-reset codes.

Three backends, chosen with ``MAIL_BACKEND``:

* ``console`` (default) -- writes the message to the backend log. Used for
  development and by anyone reviewing the project: sign-up works with no
  email account, and the code is read from ``docker compose logs backend``.
* ``resend`` -- sends through Resend's HTTPS API (the deployed site). HTTPS
  and not SMTP because Render's free tier blocks outbound SMTP ports
  (25, 465, 587). Resend delivers to other people's inboxes only from a domain
  verified in its dashboard, so ``MAIL_FROM`` must use that domain.
* ``memory`` -- appends to `OUTBOX`; for the automated tests.

The module takes the Flask config as a plain mapping and never imports Flask,
so the message texts and the request Resend receives can be unit-tested.
"""

from __future__ import annotations

import html
import json
import logging
import threading
import urllib.error
import urllib.request

from .otp import CODE_TTL_MINUTES, PURPOSE_RESET_PASSWORD, PURPOSE_VERIFY_EMAIL

log = logging.getLogger("allergymap.mail")

RESEND_ENDPOINT = "https://api.resend.com/emails"
RESEND_TIMEOUT_SECONDS = 10

#: Messages sent with the ``memory`` backend, newest last. Tests read it.
OUTBOX: list = []

#: Shown by the console backend when MAIL_FROM is not set.
PLACEHOLDER_SENDER = "AllergyMap <no-reply@localhost>"


class MailError(Exception):
    """A message could not be handed to the mail provider."""


# ── Message texts ──────────────────────────────────────────────────────────

def _layout(title: str, paragraphs: list, code: str | None = None) -> str:
    """Wrap message paragraphs in a small, email-client-safe HTML page.

    Inline styles only: most email clients ignore <style> blocks. Colours are
    the site's brand blue and body grey (frontend/css/style.css).
    """
    parts = [
        '<div style="font-family:Arial,Helvetica,sans-serif;color:#545454;'
        'max-width:520px;margin:0 auto;padding:24px;line-height:1.55">',
        '<p style="font-weight:700;letter-spacing:.06em;color:#004380;'
        'text-transform:uppercase;margin:0 0 16px">AllergyMap</p>',
        f'<h1 style="font-size:20px;color:#004380;margin:0 0 16px">{html.escape(title)}</h1>',
    ]
    for index, text in enumerate(paragraphs):
        parts.append(f'<p style="margin:0 0 14px">{html.escape(text)}</p>')
        if index == 0 and code:
            parts.append(
                '<p style="font-family:Consolas,monospace;font-size:30px;letter-spacing:8px;'
                'color:#004380;background:#e6eef5;border-radius:10px;padding:14px 18px;'
                f'margin:0 0 18px;text-align:center">{html.escape(code)}</p>'
            )
    parts.append(
        '<p style="font-size:12px;color:#5f6b76;margin:24px 0 0">'
        "AllergyMap is a university research platform (University of Patras). "
        "This is an automatic message; replies are not read.</p></div>"
    )
    return "".join(parts)


def render_code_email(code: str, purpose: str, base_url: str = "") -> tuple:
    """Build the subject, plain text and HTML for a code email.

    The code is also in the subject line, so it can be read from a phone's
    notification without opening the message.

    Args:
        code: The six digits.
        purpose: ``verify_email`` or ``reset_password``.
        base_url: Public site address, added as a link when known.

    Returns:
        ``(subject, text, html)``.

    Raises:
        ValueError: If `purpose` is unknown.
    """
    if purpose == PURPOSE_VERIFY_EMAIL:
        subject = f"{code} is your AllergyMap verification code"
        title = "Confirm your email address"
        paragraphs = [
            "Enter this code to finish creating your AllergyMap account:",
            f"The code expires in {CODE_TTL_MINUTES} minutes.",
            "If you did not try to create an account, you can ignore this email. "
            "No account is created without this code.",
        ]
    elif purpose == PURPOSE_RESET_PASSWORD:
        subject = f"{code} is your AllergyMap password reset code"
        title = "Reset your password"
        paragraphs = [
            "Enter this code to choose a new password for your AllergyMap account:",
            f"The code expires in {CODE_TTL_MINUTES} minutes.",
            "If you did not ask to reset your password, you can ignore this email. "
            "Your password stays the same.",
        ]
    else:
        raise ValueError(f"Unknown code purpose: {purpose!r}.")

    if base_url:
        paragraphs.append(f"AllergyMap: {base_url}")

    text = "\n\n".join([paragraphs[0], f"    {code}", *paragraphs[1:]])
    return subject, text, _layout(title, paragraphs, code)


def render_existing_account_email(base_url: str = "") -> tuple:
    """Build the message sent when someone signs up with a registered address.

    Sign-up answers the same way whether or not an address already has an
    account (so the form cannot be used to find out who uses AllergyMap);
    this email is how the real owner learns what happened.

    Args:
        base_url: Public site address, added as a link when known.

    Returns:
        ``(subject, text, html)``.
    """
    subject = "You already have an AllergyMap account"
    title = "You already have an account"
    paragraphs = [
        "Someone, probably you, tried to create an AllergyMap account with this "
        "email address. An account with this address already exists.",
        "If it was you, sign in instead. If you have forgotten your password, "
        "use \"Forgot password?\" on the sign-in page.",
        "If it was not you, you can ignore this email. Nothing has changed.",
    ]
    if base_url:
        paragraphs.append(f"Sign in: {base_url}/login.html")
    text = "\n\n".join(paragraphs)
    return subject, text, _layout(title, paragraphs)


# ── Backends ───────────────────────────────────────────────────────────────

def build_resend_request(api_key: str, sender: str, to: str, subject: str,
                         text: str, html_body: str) -> urllib.request.Request:
    """Build the HTTP request that hands one message to Resend.

    Args:
        api_key: Resend API key.
        sender: The ``from`` header; its domain must be verified in Resend.
        to: Recipient address.
        subject: Subject line.
        text: Plain-text body.
        html_body: HTML body.

    Returns:
        A ready-to-send `urllib.request.Request`.
    """
    payload = {
        "from": sender,
        "to": [to],
        "subject": subject,
        "text": text,
        "html": html_body,
    }
    return urllib.request.Request(
        RESEND_ENDPOINT,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "User-Agent": "AllergyMap/2.0 (University of Patras thesis)",
        },
        method="POST",
    )


def _send_resend(config, to: str, subject: str, text: str, html_body: str) -> None:
    request = build_resend_request(
        config.get("RESEND_API_KEY", ""), config.get("MAIL_FROM", ""),
        to, subject, text, html_body,
    )
    try:
        with urllib.request.urlopen(request, timeout=RESEND_TIMEOUT_SECONDS) as response:
            if response.status >= 300:
                raise MailError(f"Resend answered HTTP {response.status}.")
    except urllib.error.HTTPError as exc:
        # The provider's explanation (e.g. "domain is not verified") is worth
        # logging; the request body is not -- it contains the code.
        detail = exc.read(300).decode("utf-8", "replace")
        raise MailError(f"Resend answered HTTP {exc.code}: {detail}") from None
    except (urllib.error.URLError, TimeoutError) as exc:
        raise MailError(f"Could not reach Resend: {exc}") from None


def _send_console(config, to: str, subject: str, text: str) -> None:
    sender = config.get("MAIL_FROM") or PLACEHOLDER_SENDER
    log.warning(
        "\n===== EMAIL (MAIL_BACKEND=console, not actually sent) =====\n"
        "From: %s\nTo: %s\nSubject: %s\n\n%s\n"
        "============================================================",
        sender, to, subject, text,
    )


def send_email(config, to: str, subject: str, text: str, html_body: str) -> None:
    """Deliver one message with the configured backend, synchronously.

    Args:
        config: The Flask config mapping.
        to: Recipient address.
        subject: Subject line.
        text: Plain-text body.
        html_body: HTML body.

    Raises:
        MailError: When the provider rejects or cannot be reached.
    """
    backend = config.get("MAIL_BACKEND", "console")
    if backend == "resend":
        _send_resend(config, to, subject, text, html_body)
    elif backend == "memory":
        OUTBOX.append({"to": to, "subject": subject, "text": text, "html": html_body})
    else:
        _send_console(config, to, subject, text)


def dispatch(config, to: str, subject: str, text: str, html_body: str) -> None:
    """Send a message without letting it change how long the request takes.

    With ``MAIL_ASYNC`` on, the message is handed to a background thread and
    the request returns at once. That matters for privacy: "forgot password"
    sends an email only when the address has an account, and a response that
    took the extra few hundred milliseconds of a Resend call would reveal
    exactly that. A failed send is logged; the page tells the person they can
    ask for a new code.

    Args:
        config: The Flask config mapping (copied, so the thread does not hold
            on to the app).
        to, subject, text, html_body: As for `send_email`.
    """
    settings = {key: config.get(key) for key in (
        "MAIL_BACKEND", "MAIL_FROM", "RESEND_API_KEY",
    )}

    def deliver():
        try:
            send_email(settings, to, subject, text, html_body)
        except MailError as exc:
            log.error("Email to %s was not sent: %s", _mask(to), exc)
        except Exception:  # never let a mail problem kill the worker thread silently
            log.exception("Unexpected error while sending email to %s", _mask(to))

    if config.get("MAIL_ASYNC", True):
        threading.Thread(target=deliver, name="allergymap-mail", daemon=True).start()
    else:
        deliver()


def send_code(config, email: str, code: str, purpose: str) -> None:
    """Email a verification or password-reset code.

    Args:
        config: The Flask config mapping.
        email: Recipient.
        code: The six digits.
        purpose: ``verify_email`` or ``reset_password``.
    """
    subject, text, html_body = render_code_email(code, purpose, config.get("APP_BASE_URL", ""))
    dispatch(config, email, subject, text, html_body)


def send_existing_account_notice(config, email: str) -> None:
    """Tell the owner of an address that someone tried to sign up with it.

    Args:
        config: The Flask config mapping.
        email: Recipient.
    """
    subject, text, html_body = render_existing_account_email(config.get("APP_BASE_URL", ""))
    dispatch(config, email, subject, text, html_body)


def _mask(email: str) -> str:
    """Shorten an address for logs: ``george@example.com`` -> ``g***@example.com``."""
    local, _, domain = str(email).partition("@")
    return f"{local[:1]}***@{domain}" if domain else "***"
