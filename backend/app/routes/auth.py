"""Account routes: sign up, sign in, sign out, password reset.

Routes (all under /api/auth):
  POST /register          email + password -> emails a 6-digit code
  POST /verify-email      email + code + password -> account created, signed in
  POST /login             email + password -> signed in
  POST /logout            ends this browser's session
  GET  /me                the signed-in account, or null
  POST /forgot-password   email -> emails a 6-digit reset code
  POST /reset-password    email + code + new password -> signed in
  POST /change-password   current + new password (signed in)

How signing up works, and why
-----------------------------
`register` does **not** create an account. It checks the address and the
password, then emails a code. The account is written by `verify-email`, from
the password sent *together with the code*. If the password were stored at
`register`, someone could sign up with another person's address, choose the
password, and wait for the real owner to type in the code they receive --
the owner would then be confirming an account whose password the attacker
knows. Tying the password to the code closes that.

Not revealing who has an account
--------------------------------
`register` and `forgot-password` give the same answer whether or not the
address is registered. A registered address gets a different email instead
("you already have an account"), which only its owner can read. Emails are
sent on a background thread (app/services/mailer.py) so response time does
not give the answer away either, and `login` spends the same scrypt effort on
an unknown address as on a wrong password.

Limits (app/utils/throttle.py, app/services/otp.py)
---------------------------------------------------
* sign-in: 5 wrong passwords per address, 30 per client, per 15 minutes;
* codes: one per address per minute, 5 per address and 30 per client per hour;
  a code lasts 10 minutes and dies after 5 wrong tries.
"""

from __future__ import annotations

from datetime import datetime, timezone

from flask import Blueprint, current_app, g, jsonify, request
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError
from werkzeug.security import check_password_hash, generate_password_hash

from ..config import mail_is_configured
from ..extensions import mongo
from ..models.user import (
    COLLECTION_NAME as USERS,
    USER_DATETIME_FIELDS,
    build_user,
    normalize_email,
    public_user,
    validate_password,
)
from ..services import mailer, otp
from ..utils import throttle
from ..utils.auth import (
    client_ip,
    current_token_hash,
    current_user,
    end_session,
    login_required,
    revoke_sessions,
    start_session,
)
from ..utils.language import request_language
from ..utils.serialization import serialize_doc

bp = Blueprint("auth", __name__)

#: A hash of a password nobody has, checked when the address has no account so
#: that a failed sign-in costs the same time either way.
_DUMMY_PASSWORD_HASH = generate_password_hash("this-password-belongs-to-no-account")

#: Deliberately identical for "no such account" and "wrong password".
LOGIN_FAILED = "Wrong email or password."
CODE_FAILED = ("That code is not right, or it has expired. "
               "Check the most recent email, or ask for a new code.")
MAIL_UNAVAILABLE = ("Email sending is not set up on this server yet, "
                    "so accounts cannot be created right now.")


# ── Helpers ────────────────────────────────────────────────────────────────

def _now() -> datetime:
    return datetime.now(timezone.utc)


def _json() -> dict:
    data = request.get_json(silent=True)
    return data if isinstance(data, dict) else {}


def _serialize(user: dict) -> dict:
    return serialize_doc(public_user(user), datetime_fields=USER_DATETIME_FIELDS)


def _too_many(seconds: int):
    minutes = max(1, round(seconds / 60))
    unit = "minute" if minutes == 1 else "minutes"
    response = jsonify({
        "error": f"Too many attempts. Please try again in {minutes} {unit}.",
        "retry_after": seconds,
    })
    response.headers["Retry-After"] = str(seconds)
    return response, 429


def _rate_limits():
    return mongo.db[throttle.COLLECTION_NAME]


def _codes():
    return mongo.db[otp.COLLECTION_NAME]


def _code_send_blocked(email: str, now: datetime):
    """Check and count one code email. Returns seconds to wait, or None.

    Counted before the handler looks at whether the address has an account,
    so the limit behaves the same for every address.
    """
    limits = _rate_limits()
    ip_key = throttle.throttle_key("code-send-ip", client_ip())
    email_key = throttle.throttle_key("code-send-email", email)
    wait = (throttle.retry_after(limits, ip_key, otp.MAX_CODE_SENDS_PER_IP, now)
            or throttle.retry_after(limits, email_key, otp.MAX_CODE_SENDS_PER_EMAIL, now))
    if wait:
        return wait
    throttle.hit(limits, ip_key, otp.CODE_SEND_WINDOW_SECONDS, now)
    throttle.hit(limits, email_key, otp.CODE_SEND_WINDOW_SECONDS, now)
    return None


def _issue_code(email: str, purpose: str, now: datetime, deliver: bool = True) -> None:
    """Store a new code for an address and, if `deliver`, email it.

    With ``deliver=False`` the code is stored in exactly the same way but sent
    to nobody, so nobody can ever use it. That is for the addresses that must
    not receive this email -- a password reset for an address with no
    account, a sign-up code for one that already has an account. Everything an
    outsider can observe afterwards is then the same as for any other address:
    the response, the database work behind it, and what a wrong code does.
    """
    codes = _codes()
    existing = codes.find_one({"email": email, "purpose": purpose})
    if otp.in_cooldown(existing, now):
        return  # the page shows the same countdown; the earlier code still works

    code = otp.generate_code()
    code_hash = otp.hash_code(code, current_app.config["SECRET_KEY"], email, purpose)
    codes.replace_one(
        {"email": email, "purpose": purpose},
        otp.build_code_document(email, purpose, code_hash, now),
        upsert=True,
    )
    if deliver:
        mailer.send_code(current_app.config, email, code, purpose, request_language())


def _consume_code(email: str, purpose: str, candidate: str, now: datetime) -> bool:
    """Check a submitted code and, if right, use it up.

    An attempt is reserved atomically *before* the comparison, so a burst of
    parallel guesses cannot exceed `otp.MAX_ATTEMPTS`; a right code is then
    deleted, and only the request that actually deleted it succeeds.
    """
    codes = _codes()
    doc = codes.find_one_and_update(
        {
            "email": email,
            "purpose": purpose,
            "attempts": {"$lt": otp.MAX_ATTEMPTS},
            "expires_at": {"$gt": now},
        },
        {"$inc": {"attempts": 1}},
        return_document=ReturnDocument.AFTER,
    )
    if doc is None:
        return False
    if not otp.code_matches(doc.get("code_hash"), candidate,
                            current_app.config["SECRET_KEY"], email, purpose):
        return False
    return codes.delete_one({"_id": doc["_id"]}).deleted_count == 1


def _code_failures_blocked(now: datetime):
    key = throttle.throttle_key("code-fail-ip", client_ip())
    return throttle.retry_after(_rate_limits(), key, throttle.CODE_FAILURES_PER_IP, now)


def _count_code_failure(now: datetime) -> None:
    key = throttle.throttle_key("code-fail-ip", client_ip())
    throttle.hit(_rate_limits(), key, throttle.CODE_FAILURES_WINDOW_SECONDS, now)


def _signed_in_response(user: dict, status: int):
    response = jsonify({"user": _serialize(user)})
    response.status_code = status
    start_session(response, str(user["_id"]))
    return response


def _code_sent_response(email: str):
    return jsonify({
        "status": "code_sent",
        "email": email,
        "expires_in_minutes": otp.CODE_TTL_MINUTES,
        "resend_after_seconds": otp.RESEND_COOLDOWN_SECONDS,
        # "log" when this server writes codes to its log instead of emailing
        # them (MAIL_BACKEND=console, a local review copy), so the page can say
        # where codes go instead of promising an email that never comes.
        # It depends on the server's settings only, never on the address.
        "delivery": "log" if current_app.config.get("MAIL_BACKEND") == "console" else "email",
    }), 202


@bp.after_request
def _no_store(response):
    """Account responses must never be cached by a browser or a proxy."""
    response.headers["Cache-Control"] = "no-store"
    return response


# ── Sign up ────────────────────────────────────────────────────────────────

@bp.post("/register")
def register():
    """Start creating an account: check the details and email a code.

    Body:
        email (str), password (str, 8-128 characters). The password is only
        checked here; it is sent again with the code (see module docstring).

    Returns:
        202 ``{"status": "code_sent", ...}`` for any valid address, registered
        or not; 400 for a malformed address or password; 429 when too many
        codes were requested; 503 when email sending is not configured.
    """
    data = _json()
    try:
        email = normalize_email(data.get("email"))
        validate_password(data.get("password"))
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400

    if not mail_is_configured(current_app.config):
        return jsonify({"error": MAIL_UNAVAILABLE}), 503

    now = _now()
    wait = _code_send_blocked(email, now)
    if wait:
        return _too_many(wait)

    registered = mongo.db[USERS].find_one({"email": email}, {"_id": 1}) is not None
    _issue_code(email, otp.PURPOSE_VERIFY_EMAIL, now, deliver=not registered)
    if registered:
        mailer.send_existing_account_notice(current_app.config, email, request_language())
    return _code_sent_response(email)


@bp.post("/verify-email")
def verify_email():
    """Finish creating an account with the emailed code.

    Body:
        email (str), code (str, 6 digits), password (str).

    Returns:
        201 ``{"user": {...}}`` and a session cookie; 400 for a wrong or
        expired code or an invalid password; 409 when the address already has
        an account; 429 after too many wrong codes from this client.
    """
    data = _json()
    try:
        email = normalize_email(data.get("email"))
        password = validate_password(data.get("password"))
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    code = otp.normalize_code(data.get("code"))
    if code is None:
        return jsonify({"error": "Enter the 6-digit code from the email."}), 400

    now = _now()
    wait = _code_failures_blocked(now)
    if wait:
        return _too_many(wait)

    if not _consume_code(email, otp.PURPOSE_VERIFY_EMAIL, code, now):
        _count_code_failure(now)
        return jsonify({"error": CODE_FAILED}), 400

    users = mongo.db[USERS]
    if users.find_one({"email": email}, {"_id": 1}):
        return jsonify({"error": "This email already has an account. Sign in instead."}), 409

    doc = build_user(email, generate_password_hash(password), now)
    doc["last_login_at"] = now
    try:
        doc["_id"] = users.insert_one(doc).inserted_id
    except DuplicateKeyError:
        return jsonify({"error": "This email already has an account. Sign in instead."}), 409

    return _signed_in_response(doc, 201)


# ── Sign in / out ──────────────────────────────────────────────────────────

@bp.post("/login")
def login():
    """Sign in with email and password.

    Body:
        email (str), password (str).

    Returns:
        200 ``{"user": {...}}`` and a session cookie; 401 with one message for
        every kind of failure; 429 after too many failures.
    """
    data = _json()
    password = data.get("password")
    password = password if isinstance(password, str) else ""
    try:
        email = normalize_email(data.get("email"))
    except ValueError:
        email = None

    now = _now()
    limits = _rate_limits()
    ip_key = throttle.throttle_key("login-ip", client_ip())
    email_key = throttle.throttle_key("login-email", email) if email else None
    wait = throttle.retry_after(limits, ip_key, throttle.LOGIN_FAILURES_PER_IP, now)
    if not wait and email_key:
        wait = throttle.retry_after(limits, email_key, throttle.LOGIN_FAILURES_PER_EMAIL, now)
    if wait:
        return _too_many(wait)

    user = mongo.db[USERS].find_one({"email": email}) if email else None
    if user is not None and password:
        ok = check_password_hash(user["password_hash"], password)
    else:
        check_password_hash(_DUMMY_PASSWORD_HASH, password or "-")
        ok = False

    if not ok:
        throttle.hit(limits, ip_key, throttle.LOGIN_WINDOW_SECONDS, now)
        if email_key:
            throttle.hit(limits, email_key, throttle.LOGIN_WINDOW_SECONDS, now)
        return jsonify({"error": LOGIN_FAILED}), 401

    throttle.reset(limits, email_key)
    mongo.db[USERS].update_one({"_id": user["_id"]}, {"$set": {"last_login_at": now}})
    user["last_login_at"] = now
    return _signed_in_response(user, 200)


@bp.post("/logout")
def logout():
    """End this browser's session. Safe to call when not signed in.

    Returns:
        200 ``{"status": "signed_out"}`` and an expired cookie.
    """
    response = jsonify({"status": "signed_out"})
    end_session(response)
    return response


@bp.get("/me")
def me():
    """Return the signed-in account.

    A signed-out visitor is a normal state for every public page, so this
    answers 200 with ``null`` rather than 401 -- the navbar asks on each page
    and should not fill the browser console with errors.

    Returns:
        200 ``{"user": {...}}`` or ``{"user": null}``.
    """
    user = current_user()
    return jsonify({"user": _serialize(user) if user else None}), 200


# ── Password reset ─────────────────────────────────────────────────────────

@bp.post("/forgot-password")
def forgot_password():
    """Email a reset code, if the address has an account.

    Body:
        email (str).

    Returns:
        202 ``{"status": "code_sent", ...}`` for any valid address; 400 for a
        malformed one; 429 when too many codes were requested; 503 when email
        sending is not configured.
    """
    data = _json()
    try:
        email = normalize_email(data.get("email"))
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400

    if not mail_is_configured(current_app.config):
        return jsonify({"error": MAIL_UNAVAILABLE}), 503

    now = _now()
    wait = _code_send_blocked(email, now)
    if wait:
        return _too_many(wait)

    exists = mongo.db[USERS].find_one({"email": email}, {"_id": 1}) is not None
    _issue_code(email, otp.PURPOSE_RESET_PASSWORD, now, deliver=exists)
    return _code_sent_response(email)


@bp.post("/reset-password")
def reset_password():
    """Choose a new password with an emailed reset code.

    Everyone signed in to the account elsewhere is signed out: whoever made
    the reset necessary may be one of them.

    Body:
        email (str), code (str, 6 digits), password (str, the new one).

    Returns:
        200 ``{"user": {...}}`` and a session cookie; 400 for a wrong or
        expired code or an invalid password; 429 after too many wrong codes.
    """
    data = _json()
    try:
        email = normalize_email(data.get("email"))
        password = validate_password(data.get("password"))
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    code = otp.normalize_code(data.get("code"))
    if code is None:
        return jsonify({"error": "Enter the 6-digit code from the email."}), 400

    now = _now()
    wait = _code_failures_blocked(now)
    if wait:
        return _too_many(wait)

    if not _consume_code(email, otp.PURPOSE_RESET_PASSWORD, code, now):
        _count_code_failure(now)
        return jsonify({"error": CODE_FAILED}), 400

    users = mongo.db[USERS]
    user = users.find_one({"email": email})
    if user is None:  # the account was deleted after the code was sent
        return jsonify({"error": CODE_FAILED}), 400

    users.update_one({"_id": user["_id"]}, {"$set": {
        "password_hash": generate_password_hash(password),
        "password_changed_at": now,
        "last_login_at": now,
    }})
    revoke_sessions(str(user["_id"]))
    throttle.reset(_rate_limits(), throttle.throttle_key("login-email", email))
    user["last_login_at"] = now
    return _signed_in_response(user, 200)


@bp.post("/change-password")
@login_required
def change_password():
    """Change the password of the signed-in account.

    Other browsers signed in to the account are signed out; this one stays.

    Body:
        current_password (str), new_password (str).

    Returns:
        200 ``{"status": "password_changed", "signed_out_elsewhere": n}``;
        400 for a wrong current password or an invalid new one; 429 after too
        many wrong current passwords.
    """
    data = _json()
    try:
        new_password = validate_password(data.get("new_password"))
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    current = data.get("current_password")
    current = current if isinstance(current, str) else ""

    ok, failure = check_account_password(current)
    if not ok:
        return failure
    if check_password_hash(g.user["password_hash"], new_password):
        return jsonify({"error": "Choose a password different from your current one."}), 400

    now = _now()
    mongo.db[USERS].update_one({"_id": g.user["_id"]}, {"$set": {
        "password_hash": generate_password_hash(new_password),
        "password_changed_at": now,
    }})
    signed_out = revoke_sessions(g.user_id, keep_token_hash=current_token_hash())
    return jsonify({"status": "password_changed", "signed_out_elsewhere": signed_out}), 200


def check_account_password(password: str):
    """Confirm the signed-in person knows the account's password.

    Asked before changing the password or deleting the account, so a session
    left open on a shared computer is not enough to do either. Wrong answers
    are counted per account.

    Args:
        password: What the person typed.

    Returns:
        ``(True, None)`` when right, otherwise ``(False, response)`` where
        `response` is the 400 or 429 to return.
    """
    now = _now()
    limits = _rate_limits()
    key = throttle.throttle_key("password-check", g.user_id)
    wait = throttle.retry_after(limits, key, throttle.PASSWORD_CHECK_FAILURES_PER_USER, now)
    if wait:
        return False, _too_many(wait)
    if not password or not check_password_hash(g.user["password_hash"], password):
        throttle.hit(limits, key, throttle.PASSWORD_CHECK_WINDOW_SECONDS, now)
        return False, (jsonify({"error": "That password is not correct."}), 400)
    throttle.reset(limits, key)
    return True, None
