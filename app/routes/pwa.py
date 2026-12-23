from flask import Blueprint, Response, jsonify, make_response, render_template, send_from_directory, current_app

pwa_bp = Blueprint("pwa", __name__)


@pwa_bp.route("/health")
def health():
    """Lightweight health check endpoint for Render."""
    return jsonify({"status": "ok"}), 200


@pwa_bp.route("/manifest.webmanifest")
def manifest():
    """Serve the Web App Manifest from the root scope."""
    resp = make_response(send_from_directory(current_app.static_folder, "manifest.webmanifest"))
    resp.headers["Content-Type"] = "application/manifest+json; charset=utf-8"
    resp.headers["Cache-Control"] = "public, max-age=3600"
    return resp


@pwa_bp.route("/sw.js")
def service_worker():
    """Serve the Service Worker from root scope with no aggressive SW script caching."""
    resp = make_response(send_from_directory(current_app.static_folder, "sw.js"))
    resp.headers["Content-Type"] = "application/javascript; charset=utf-8"
    resp.headers["Service-Worker-Allowed"] = "/"
    resp.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
    return resp


@pwa_bp.route("/offline")
def offline():
    """Static offline fallback page used when navigation fails offline."""
    return render_template("offline.html")
