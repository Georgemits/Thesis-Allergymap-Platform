"""Account data routes.

Routes:
  DELETE /api/users/me   -- erase the signed-in account (right to erasure)

Reading the account is `GET /api/auth/me`; everything about signing in lives
in routes/auth.py. There is no route that takes a user id in the path or the
query string: the API only ever speaks about "me", the account the session
cookie belongs to, so one participant cannot address another's record by
editing a URL.

Every collection that holds per-participant data must be handled in
`erase_me`. Today that is users, allergy_profiles, sessions, email_codes and
the `user_id` link on reports.
"""

from flask import Blueprint, g, jsonify, request

from ..extensions import mongo
from ..models.allergy_profile import COLLECTION_NAME as PROFILE_COLLECTION
from ..models.user import COLLECTION_NAME as USERS
from ..services.otp import COLLECTION_NAME as EMAIL_CODES
from ..services.sessions import COLLECTION_NAME as SESSIONS
from ..utils.auth import clear_cookie, login_required
from .auth import check_account_password

bp = Blueprint("users", __name__)


@bp.delete("/me")
@login_required
def erase_me():
    """Erase this participant: account, allergy profile, sessions, and links.

    The account, the allergy profile, every session and any pending email code
    are deleted outright. Symptom reports are, by default, **anonymised rather
    than deleted**: the ``user_id`` field is unset, which severs the link to
    the participant while leaving the observation itself in the dataset. A
    report is a measurement of the environment at a place and time; removing
    it would silently rewrite results already published from that data, and
    once the link is gone the remaining document says nothing about who
    submitted it.

    A participant who wants the observations gone as well can say so
    explicitly.

    Body:
        password (str): The account password, so an unattended signed-in
            browser is not enough to erase someone.

    Query params:
        delete_reports (str): ``true`` to delete the reports outright instead
            of anonymising them.

    Returns:
        200 with a per-collection count of what the call changed, and an
        expired session cookie; 400 for a wrong password; 429 after too many.
    """
    data = request.get_json(silent=True)
    password = data.get("password") if isinstance(data, dict) else None
    ok, failure = check_account_password(password if isinstance(password, str) else "")
    if not ok:
        return failure

    delete_reports = request.args.get("delete_reports", "").strip().lower() in ("1", "true", "yes")
    user_id = g.user_id

    user_result = mongo.db[USERS].delete_one({"_id": g.user["_id"]})
    profile_result = mongo.db[PROFILE_COLLECTION].delete_many({"user_id": user_id})
    sessions_result = mongo.db[SESSIONS].delete_many({"user_id": user_id})
    mongo.db[EMAIL_CODES].delete_many({"email": g.user.get("email")})

    if delete_reports:
        reports_deleted = mongo.db.reports.delete_many({"user_id": user_id}).deleted_count
        reports_anonymized = 0
    else:
        reports_deleted = 0
        reports_anonymized = mongo.db.reports.update_many(
            {"user_id": user_id},
            {"$unset": {"user_id": ""}},
        ).modified_count

    response = jsonify({
        "deleted": {
            "user": user_result.deleted_count,
            "profile": profile_result.deleted_count,
            "sessions": sessions_result.deleted_count,
            "reports_deleted": reports_deleted,
            "reports_anonymized": reports_anonymized,
        }
    })
    response.headers["Cache-Control"] = "no-store"
    clear_cookie(response)
    return response, 200
