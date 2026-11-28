from flask import Blueprint, current_app, render_template, send_from_directory

main_bp = Blueprint("main", __name__)

@main_bp.route("/")
def index():
    return render_template("index.html")


@main_bp.route("/favicon.ico")
def favicon():
    """Browsers request /favicon.ico directly; serve it with a long cache lifetime."""
    return send_from_directory(current_app.static_folder, "favicon.ico", mimetype="image/vnd.microsoft.icon", max_age=60 * 60 * 24 * 30)
