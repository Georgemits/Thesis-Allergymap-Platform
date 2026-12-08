"""Outgoing email: the verification and password-reset codes.

The messages exist in the site's two languages, English and Greek. The
caller says which (`language`); the routes take it from the request, which
carries the participant's choice of language (app/utils/language.py).

Four backends, chosen with ``MAIL_BACKEND``:

* ``console`` (default) -- writes the message to the backend log. Used for
  development and by anyone reviewing the project: sign-up works with no
  email account, and the code is read from ``docker compose logs backend``.
* ``smtp`` -- sends through an ordinary mail server; the defaults suit a
  Gmail address with an app password. It needs no domain of one's own, which
  makes it the way to get real email from the stack on one's own machine.
  It cannot be used on Render's free tier, which blocks outbound SMTP ports
  (25, 465, 587).
* ``resend`` -- sends through Resend's HTTPS API (the deployed site): HTTPS
  and not SMTP because of that Render block. Resend delivers to other
  people's inboxes only from a domain verified in its dashboard, so
  ``MAIL_FROM`` must use that domain.
* ``memory`` -- appends to `OUTBOX`; for the automated tests.

The module takes the Flask config as a plain mapping and never imports Flask,
so the message texts and what the providers receive can be unit-tested.
"""

from __future__ import annotations

import html
import json
import logging
import smtplib
import ssl
import threading
import urllib.error
import urllib.request
from email.message import EmailMessage
from email.utils import formatdate, make_msgid, parseaddr

from .otp import CODE_TTL_MINUTES, PURPOSE_RESET_PASSWORD, PURPOSE_VERIFY_EMAIL

log = logging.getLogger("allergymap.mail")

RESEND_ENDPOINT = "https://api.resend.com/emails"
RESEND_TIMEOUT_SECONDS = 10

SMTP_TIMEOUT_SECONDS = 15

#: Gmail's SMTP servers. Google shows an app password as four groups of four
#: letters; the spaces are only there for reading, so they are dropped.
GMAIL_SMTP_HOSTS = frozenset({"smtp.gmail.com", "smtp.googlemail.com"})

#: Every setting a backend reads. `dispatch` hands exactly these to the
#: sending thread, so a new backend's settings must be listed here.
MAIL_SETTINGS = (
    "MAIL_BACKEND", "MAIL_FROM", "RESEND_API_KEY",
    "SMTP_HOST", "SMTP_PORT", "SMTP_SECURITY", "SMTP_USERNAME", "SMTP_PASSWORD",
)

#: Messages sent with the ``memory`` backend, newest last. Tests read it.
OUTBOX: list = []

#: Shown by the console backend when MAIL_FROM is not set.
PLACEHOLDER_SENDER = "AllergyMap <no-reply@localhost>"


class MailError(Exception):
    """A message could not be handed to the mail provider."""


# ── Message texts ──────────────────────────────────────────────────────────

DEFAULT_LANGUAGE = "en"

#: The emails in the site's two languages. The English is what was sent
#: before the site had Greek. The Greek follows the site's wording
#: (frontend/js/lang/el.js): the polite plural, "κωδικός πρόσβασης" for a
#: password, so that it is never taken for the emailed code ("κωδικός").
#: `{code}`, `{minutes}` and `{url}` are filled in when a message is built.
TEXTS = {
    "en": {
        PURPOSE_VERIFY_EMAIL: {
            "subject": "{code} is your AllergyMap verification code",
            "title": "Confirm your email address",
            "paragraphs": [
                "Enter this code to finish creating your AllergyMap account:",
                "The code expires in {minutes} minutes.",
                "If you did not try to create an account, you can ignore this email. "
                "No account is created without this code.",
            ],
        },
        PURPOSE_RESET_PASSWORD: {
            "subject": "{code} is your AllergyMap password reset code",
            "title": "Reset your password",
            "paragraphs": [
                "Enter this code to choose a new password for your AllergyMap account:",
                "The code expires in {minutes} minutes.",
                "If you did not ask to reset your password, you can ignore this email. "
                "Your password stays the same.",
            ],
        },
        "existing_account": {
            "subject": "You already have an AllergyMap account",
            "title": "You already have an account",
            "paragraphs": [
                "Someone, probably you, tried to create an AllergyMap account with this "
                "email address. An account with this address already exists.",
                "If it was you, sign in instead. If you have forgotten your password, "
                "use \"Forgot password?\" on the sign-in page.",
                "If it was not you, you can ignore this email. Nothing has changed.",
            ],
        },
        "site": "AllergyMap: {url}",
        "sign_in": "Sign in: {url}/login.html",
        "footer": "AllergyMap is a university research platform (University of Patras). "
                  "This is an automatic message; replies are not read.",
    },
    "el": {
        PURPOSE_VERIFY_EMAIL: {
            "subject": "{code} είναι ο κωδικός επαλήθευσής σας στο AllergyMap",
            "title": "Επιβεβαιώστε τη διεύθυνση email σας",
            "paragraphs": [
                "Γράψτε αυτόν τον κωδικό για να ολοκληρώσετε τη δημιουργία του λογαριασμού "
                "σας στο AllergyMap:",
                "Ο κωδικός λήγει σε {minutes} λεπτά.",
                "Αν δεν προσπαθήσατε να δημιουργήσετε λογαριασμό, μπορείτε να αγνοήσετε "
                "αυτό το email. Κανένας λογαριασμός δεν δημιουργείται χωρίς αυτόν τον κωδικό.",
            ],
        },
        PURPOSE_RESET_PASSWORD: {
            "subject": "{code} είναι ο κωδικός σας για νέο κωδικό πρόσβασης στο AllergyMap",
            "title": "Ορίστε νέο κωδικό πρόσβασης",
            "paragraphs": [
                "Γράψτε αυτόν τον κωδικό για να ορίσετε νέο κωδικό πρόσβασης για τον "
                "λογαριασμό σας στο AllergyMap:",
                "Ο κωδικός λήγει σε {minutes} λεπτά.",
                "Αν δεν ζητήσατε νέο κωδικό πρόσβασης, μπορείτε να αγνοήσετε αυτό το email. "
                "Ο κωδικός πρόσβασής σας μένει ο ίδιος.",
            ],
        },
        "existing_account": {
            "subject": "Έχετε ήδη λογαριασμό στο AllergyMap",
            "title": "Έχετε ήδη λογαριασμό",
            "paragraphs": [
                "Κάποιος, πιθανότατα εσείς, προσπάθησε να δημιουργήσει λογαριασμό στο "
                "AllergyMap με αυτή τη διεύθυνση email. Υπάρχει ήδη λογαριασμός με αυτή τη "
                "διεύθυνση.",
                "Αν ήσασταν εσείς, συνδεθείτε. Αν ξεχάσατε τον κωδικό πρόσβασής σας, πατήστε "
                "«Ξεχάσατε τον κωδικό;» στη σελίδα σύνδεσης.",
                "Αν δεν ήσασταν εσείς, μπορείτε να αγνοήσετε αυτό το email. Δεν άλλαξε τίποτα.",
            ],
        },
        "site": "AllergyMap: {url}",
        "sign_in": "Σύνδεση: {url}/login.html",
        "footer": "Το AllergyMap είναι ερευνητική πλατφόρμα του Πανεπιστημίου Πατρών. "
                  "Αυτό είναι αυτόματο μήνυμα. Οι απαντήσεις δεν διαβάζονται.",
    },
}

LANGUAGES = tuple(TEXTS)


def _known(language: str) -> str:
    """`language` when the messages exist in it, else English."""
    return language if language in TEXTS else DEFAULT_LANGUAGE


def _layout(title: str, paragraphs: list, code: str | None = None,
            language: str = DEFAULT_LANGUAGE) -> str:
    """Wrap message paragraphs in a small, email-client-safe HTML page.

    Inline styles only: most email clients ignore <style> blocks. Colours are
    the site's brand blue and body grey (frontend/css/style.css). A message
    that is not in English says so (`lang`), for a screen reader.
    """
    language = _known(language)
    spoken = "" if language == DEFAULT_LANGUAGE else f' lang="{language}"'
    parts = [
        f'<div{spoken} style="font-family:Arial,Helvetica,sans-serif;color:#545454;'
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
        f'{html.escape(TEXTS[language]["footer"])}</p></div>'
    )
    return "".join(parts)


def render_code_email(code: str, purpose: str, base_url: str = "",
                      language: str = DEFAULT_LANGUAGE) -> tuple:
    """Build the subject, plain text and HTML for a code email.

    The code is also in the subject line, so it can be read from a phone's
    notification without opening the message.

    Args:
        code: The six digits.
        purpose: ``verify_email`` or ``reset_password``.
        base_url: Public site address, added as a link when known.
        language: ``"en"`` or ``"el"``; any other is written in English.

    Returns:
        ``(subject, text, html)``.

    Raises:
        ValueError: If `purpose` is unknown.
    """
    if purpose not in (PURPOSE_VERIFY_EMAIL, PURPOSE_RESET_PASSWORD):
        raise ValueError(f"Unknown code purpose: {purpose!r}.")
    language = _known(language)
    texts = TEXTS[language]
    message = texts[purpose]
    subject = message["subject"].format(code=code)
    paragraphs = [text.format(minutes=CODE_TTL_MINUTES) for text in message["paragraphs"]]
    if base_url:
        paragraphs.append(texts["site"].format(url=base_url))

    text = "\n\n".join([paragraphs[0], f"    {code}", *paragraphs[1:]])
    return subject, text, _layout(message["title"], paragraphs, code, language)


def render_existing_account_email(base_url: str = "", language: str = DEFAULT_LANGUAGE) -> tuple:
    """Build the message sent when someone signs up with a registered address.

    Sign-up answers the same way whether or not an address already has an
    account (so the form cannot be used to find out who uses AllergyMap);
    this email is how the real owner learns what happened.

    Args:
        base_url: Public site address, added as a link when known.
        language: ``"en"`` or ``"el"``; any other is written in English.

    Returns:
        ``(subject, text, html)``.
    """
    language = _known(language)
    texts = TEXTS[language]
    message = texts["existing_account"]
    paragraphs = list(message["paragraphs"])
    if base_url:
        paragraphs.append(texts["sign_in"].format(url=base_url))
    text = "\n\n".join(paragraphs)
    return message["subject"], text, _layout(message["title"], paragraphs, language=language)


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


def smtp_sender(config) -> str:
    """The ``From`` header for the smtp backend.

    `MAIL_FROM` when set, otherwise the login address: Gmail sends only as
    the signed-in account (or an alias configured in it) anyway.

    Args:
        config: The Flask config mapping.

    Returns:
        A header value such as ``AllergyMap <name@gmail.com>``.
    """
    return config.get("MAIL_FROM") or f"AllergyMap <{config.get('SMTP_USERNAME') or ''}>"


def build_smtp_message(sender: str, to: str, subject: str, text: str,
                       html_body: str) -> EmailMessage:
    """Build one message with a plain-text and an HTML version.

    Args:
        sender: The ``From`` header.
        to: Recipient address.
        subject: Subject line.
        text: Plain-text body.
        html_body: HTML body; left out when empty.

    Returns:
        An `EmailMessage`, multipart/alternative when there is HTML.
    """
    message = EmailMessage()
    message["From"] = sender
    message["To"] = to
    message["Subject"] = subject
    message["Date"] = formatdate(usegmt=True)
    domain = parseaddr(sender)[1].rpartition("@")[2] or "allergymap.invalid"
    message["Message-ID"] = make_msgid(domain=domain)
    message.set_content(text)
    if html_body:
        message.add_alternative(html_body, subtype="html")
    return message


def _smtp_password(config) -> str:
    password = config.get("SMTP_PASSWORD") or ""
    if str(config.get("SMTP_HOST") or "").lower() in GMAIL_SMTP_HOSTS:
        password = "".join(password.split())
    return password


def _smtp_reason(exc: smtplib.SMTPResponseException) -> str:
    detail = exc.smtp_error
    if isinstance(detail, bytes):
        detail = detail.decode("utf-8", "replace")
    return " ".join(f"{exc.smtp_code} {detail}".split())


def _send_smtp(config, to: str, subject: str, text: str, html_body: str) -> None:
    host = config.get("SMTP_HOST") or "smtp.gmail.com"
    port = int(config.get("SMTP_PORT") or 587)
    use_ssl = config.get("SMTP_SECURITY") == "ssl"
    message = build_smtp_message(smtp_sender(config), to, subject, text, html_body)
    context = ssl.create_default_context()
    try:
        if use_ssl:
            server = smtplib.SMTP_SSL(host, port, timeout=SMTP_TIMEOUT_SECONDS, context=context)
        else:
            server = smtplib.SMTP(host, port, timeout=SMTP_TIMEOUT_SECONDS)
        with server:
            if not use_ssl:
                server.starttls(context=context)
            server.login(config.get("SMTP_USERNAME") or "", _smtp_password(config))
            server.send_message(message)
    except smtplib.SMTPAuthenticationError as exc:
        hint = (" Gmail needs an app password here (https://myaccount.google.com/apppasswords),"
                " not the account's own password." if host.lower() in GMAIL_SMTP_HOSTS else "")
        raise MailError(f"{host} refused the login: {_smtp_reason(exc)}.{hint}") from None
    except smtplib.SMTPRecipientsRefused:
        # Its text repeats the address, which the logs only ever show masked.
        raise MailError(f"{host} refused the recipient address.") from None
    except smtplib.SMTPResponseException as exc:
        raise MailError(f"{host} did not accept the message: {_smtp_reason(exc)}") from None
    except (smtplib.SMTPException, OSError) as exc:
        # No usable answer: DNS failure, refused or timed-out connection, TLS
        # failure. On Render's free tier the SMTP port block looks like this.
        raise MailError(f"Could not talk to {host}:{port}: {exc}") from None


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
    elif backend == "smtp":
        _send_smtp(config, to, subject, text, html_body)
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
    settings = {key: config.get(key) for key in MAIL_SETTINGS}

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


def send_code(config, email: str, code: str, purpose: str,
              language: str = DEFAULT_LANGUAGE) -> None:
    """Email a verification or password-reset code.

    Args:
        config: The Flask config mapping.
        email: Recipient.
        code: The six digits.
        purpose: ``verify_email`` or ``reset_password``.
        language: The language of the message, ``"en"`` or ``"el"``.
    """
    subject, text, html_body = render_code_email(
        code, purpose, config.get("APP_BASE_URL", ""), language)
    dispatch(config, email, subject, text, html_body)


def send_existing_account_notice(config, email: str, language: str = DEFAULT_LANGUAGE) -> None:
    """Tell the owner of an address that someone tried to sign up with it.

    Args:
        config: The Flask config mapping.
        email: Recipient.
        language: The language of the message, ``"en"`` or ``"el"``.
    """
    subject, text, html_body = render_existing_account_email(
        config.get("APP_BASE_URL", ""), language)
    dispatch(config, email, subject, text, html_body)


def _mask(email: str) -> str:
    """Shorten an address for logs: ``george@example.com`` -> ``g***@example.com``."""
    local, _, domain = str(email).partition("@")
    return f"{local[:1]}***@{domain}" if domain else "***"
