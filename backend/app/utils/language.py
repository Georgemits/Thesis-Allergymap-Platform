"""The language of a request: English or Greek.

The site is in two languages (frontend/js/i18n.js). The pages translate their
own texts, and the error messages of this backend, in the browser. The backend
needs the language only for what it writes itself and nobody translates
afterwards: the emails (app/services/mailer.py).

`frontend/js/api.js` sends the participant's choice with every request in the
standard ``Accept-Language`` header, so the choice is not stored with the
account. A request without the site (curl, another client) carries its own
header or none, and gets English unless it asks for Greek.
"""

from flask import request

from ..services.mailer import DEFAULT_LANGUAGE, LANGUAGES


def request_language() -> str:
    """Return the language the current request asks for.

    Returns:
        ``"el"`` when Greek is the request's preferred language of the two
        (``el``, ``el-GR``, or Greek ranked above English), else ``"en"``.
    """
    return request.accept_languages.best_match(LANGUAGES, default=DEFAULT_LANGUAGE)
