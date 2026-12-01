"""AllergyMap backend: the Flask application factory."""

import logging
import os
import sys
from urllib.parse import urlsplit

from flask import Flask, jsonify, request
from werkzeug.middleware.proxy_fix import ProxyFix

from .config import check_config, config_by_name
from .db_indexes import safe_ensure_indexes
from .db_upgrades import safe_run_upgrades
from .extensions import mongo

#: Methods that change state. Only these need the cross-site request check.
UNSAFE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})


def _configure_logging() -> None:
    """Send the app's own log lines (logger "allergymap.*") to stderr.

    Gunicorn configures only its own loggers, so without this the console
    mail backend's output and the startup warnings would have no handler.
    """
    logger = logging.getLogger("allergymap")
    if logger.handlers:
        return
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s [%(name)s] %(message)s"))
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    logger.propagate = False


def _same_site_request() -> bool:
    """Whether a state-changing request comes from this site's own pages.

    The session cookie is SameSite=Lax, which already keeps it off cross-site
    form posts; this check is the second layer (defence in depth against
    cross-site request forgery). Browsers send `Origin` on every POST, PUT,
    PATCH and DELETE they make; when it is missing, `Referer` is used, and
    when both are missing the request did not come from a web page at all
    (curl, the test client), so there is no forged browser request to stop.

    Hostnames are compared without the port: SameSite cookies do not tell
    ports apart either, and a proxy may drop the port from the Host header.
    """
    source = request.headers.get("Origin")
    if source is None:
        source = request.headers.get("Referer")
        if source is None:
            return True
    if source == "null":
        return False
    source_host = (urlsplit(source).hostname or "").lower()
    own_host = (urlsplit("//" + request.host).hostname or "").lower()
    return bool(source_host) and source_host == own_host


def create_app(config_name: str = None) -> Flask:
    if config_name is None:
        config_name = os.getenv("FLASK_ENV", "development")

    _configure_logging()
    # static_folder=None: this package has no static/ directory, and the
    # frontend is served by the site blueprint below. Without this, Flask
    # registers a /static/<path> route onto a directory that does not
    # exist, and it would shadow /static/* for the blueprint's catch-all.
    app = Flask(__name__, static_folder=None)
    app.config.from_object(config_by_name[config_name])
    check_config(app.config)

    # Behind nginx (docker) or Render's proxy, the client address and scheme
    # arrive in X-Forwarded-* headers. Trust exactly as many proxies as there
    # are -- see TRUSTED_PROXY_COUNT in config.py.
    proxies = app.config["TRUSTED_PROXY_COUNT"]
    if proxies:
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=proxies, x_proto=proxies)

    mongo.init_app(app)
    if app.config["ENSURE_INDEXES"]:
        safe_ensure_indexes(mongo.db)
    if app.config["RUN_DATA_UPGRADES"]:
        safe_run_upgrades(mongo.db)

    @app.before_request
    def reject_cross_site_writes():
        if (request.method in UNSAFE_METHODS
                and request.path.startswith("/api/")
                and not _same_site_request()):
            return jsonify({"error": "Cross-site request refused."}), 403
        return None

    @app.after_request
    def security_headers(response):
        # strict-origin-when-cross-origin, not something stricter: the map's
        # background tiles come from another server (js/mapstyle.js), and
        # public tile servers may refuse a request that names no origin.
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        if request.path.startswith("/api/") and request.path.rstrip("/").endswith("/me"):
            response.headers["Cache-Control"] = "no-store"
        return response

    from .routes.health import bp as health_bp
    from .routes.reports import bp as reports_bp
    from .routes.env_data import bp as env_bp
    from .routes.users import bp as users_bp
    from .routes.profiles import bp as profiles_bp
    from .routes.auth import bp as auth_bp
    from .routes.correlations import bp as correlations_bp
    from .routes.grid import bp as grid_bp
    from .routes.stations import bp as stations_bp
    from .routes.status import bp as status_bp
    from .routes.site import bp as site_bp, frontend_dir

    app.register_blueprint(health_bp)
    app.register_blueprint(reports_bp, url_prefix="/api/reports")
    app.register_blueprint(env_bp, url_prefix="/api/env")
    app.register_blueprint(users_bp, url_prefix="/api/users")
    app.register_blueprint(profiles_bp, url_prefix="/api/profiles")
    app.register_blueprint(auth_bp, url_prefix="/api/auth")
    app.register_blueprint(correlations_bp, url_prefix="/api/correlations")
    app.register_blueprint(grid_bp, url_prefix="/api/env/grid")
    app.register_blueprint(stations_bp, url_prefix="/api/env/stations")
    app.register_blueprint(status_bp, url_prefix="/api/status")

    # Single-service deployment: when the frontend ships alongside the API,
    # serve it from the same origin. Registered last so it can claim "/" and
    # the catch-all path without shadowing any /api route.
    directory = frontend_dir()
    if directory is not None:
        app.config["FRONTEND_DIR"] = str(directory)
        app.register_blueprint(site_bp)

    return app
