"""Sign-in state for the AllergyMap API: sessions, cookies, `login_required`.

The model is described in `app.services.sessions`. This module is the Flask
and MongoDB side of it:

* `start_session` creates a session and sets the cookie on a response;
* `end_session` / `revoke_sessions` remove sessions;
* `current_user` resolves the cookie on the current request;
* `login_required` guards every route that reads or writes a participant's
  own data, and puts the account on `flask.g`.

Convention for every per-participant route (reports, allergy profile,
correlations, and later risk scores and alerts): decorate it with
`@login_required`, identify the participant **only** by ``g.user_id``, and add
its collection to the erasure handler in routes/users.py.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from functools import wraps

from bson import ObjectId
from bson.errors import InvalidId
from flask import current_app, g, jsonify, request

from ..extensions import mongo
from ..models.user import COLLECTION_NAME as USERS_COLLECTION
from ..services import sessions as session_rules

#: What a protected route answers when nobody is signed in.
SIGN_IN_REQUIRED = "Sign in to continue."


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _sessions():
    return mongo.db[session_rules.COLLECTION_NAME]


def client_ip() -> str:
    """Return the client address as seen after ProxyFix (see app/__init__.py)."""
    return request.remote_addr or "unknown"


def _cookie_token() -> str | None:
    token = request.cookies.get(session_rules.COOKIE_NAME)
    if not token or len(token) > 200:
        return None
    return token


def start_session(response, user_id: str) -> None:
    """Sign a user in: store a new session and set its cookie.

    Always a new token, never a reused one, so a session value planted in the
    browser beforehand cannot become a signed-in session (session fixation).
    Any session the browser was already carrying is ended first.

    Args:
        response: The Flask response that will carry the cookie.
        user_id: String form of the user's `_id`.
    """
    old = _cookie_token()
    if old:
        _sessions().delete_one({"token_hash": session_rules.hash_token(old)})

    now = _now()
    lifetime = timedelta(days=current_app.config["SESSION_LIFETIME_DAYS"])
    token = session_rules.new_token()
    _sessions().insert_one(session_rules.build_session(
        user_id, token, now, lifetime, request.headers.get("User-Agent")
    ))
    response.set_cookie(
        session_rules.COOKIE_NAME,
        token,
        max_age=int(lifetime.total_seconds()),
        httponly=True,
        secure=current_app.config["SESSION_COOKIE_SECURE"],
        samesite="Lax",
        path="/",
    )


def clear_cookie(response) -> None:
    """Tell the browser to drop the session cookie."""
    response.delete_cookie(
        session_rules.COOKIE_NAME,
        path="/",
        secure=current_app.config["SESSION_COOKIE_SECURE"],
        httponly=True,
        samesite="Lax",
    )


def end_session(response) -> None:
    """Sign the current browser out: delete its session and its cookie.

    Safe to call when nobody is signed in.

    Args:
        response: The Flask response that will clear the cookie.
    """
    token = _cookie_token()
    if token:
        _sessions().delete_one({"token_hash": session_rules.hash_token(token)})
    clear_cookie(response)


def current_token_hash() -> str | None:
    """Hash of the session cookie on this request, if there is one."""
    token = _cookie_token()
    return session_rules.hash_token(token) if token else None


def revoke_sessions(user_id: str, keep_token_hash: str | None = None) -> int:
    """End every session of a user, optionally except one.

    Used after a password reset (all of them: whoever knew the old password
    may be signed in somewhere) and after a password change (all but the
    browser that made the change).

    Args:
        user_id: String form of the user's `_id`.
        keep_token_hash: A session to leave alone.

    Returns:
        How many sessions were removed.
    """
    query = {"user_id": str(user_id)}
    if keep_token_hash:
        query["token_hash"] = {"$ne": keep_token_hash}
    return _sessions().delete_many(query).deleted_count


def current_user() -> dict | None:
    """Return the signed-in user for this request, or None.

    The result is cached on `flask.g`, so a route and its decorator do not
    look the session up twice.

    Returns:
        The users document, or None when the cookie is missing, unknown,
        expired, or points at an account that no longer exists.
    """
    if "auth_user" in g:
        return g.auth_user

    g.auth_user = None
    token = _cookie_token()
    if not token:
        return None

    now = _now()
    session_doc = _sessions().find_one({"token_hash": session_rules.hash_token(token)})
    if not session_rules.is_active(session_doc, now):
        return None

    try:
        user = mongo.db[USERS_COLLECTION].find_one({"_id": ObjectId(session_doc["user_id"])})
    except (InvalidId, TypeError):
        user = None
    if user is None:
        return None

    if session_rules.needs_touch(session_doc, now):
        _sessions().update_one({"_id": session_doc["_id"]}, {"$set": {"last_seen_at": now}})

    g.auth_user = user
    return user


def login_required(view):
    """Reject a request from someone who is not signed in.

    On success the account is available to the view as ``g.user`` and its id
    as ``g.user_id`` (a string, the form stored in reports and profiles). On
    failure the view is not called and the client receives HTTP 401.

    Args:
        view: The Flask view function to wrap.

    Returns:
        The wrapped view function.

    Examples:
        >>> @bp.get('/me')  # doctest: +SKIP
        ... @login_required
        ... def read_me():
        ...     return jsonify({'user_id': g.user_id})
    """

    @wraps(view)
    def wrapper(*args, **kwargs):
        user = current_user()
        if user is None:
            return jsonify({"error": SIGN_IN_REQUIRED}), 401
        g.user = user
        g.user_id = str(user["_id"])
        return view(*args, **kwargs)

    return wrapper
