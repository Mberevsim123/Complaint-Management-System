"""Browser tab icon (favicon), home-screen icons and web manifest."""
import json

import pytest

from tests.conftest import login, make_user


def test_favicon_assets_are_served(app):
    client = app.test_client()
    ico = client.get("/favicon.ico")
    assert ico.status_code == 200 and ico.mimetype == "image/vnd.microsoft.icon" and ico.data[:4] == b"\x00\x00\x01\x00"
    svg = client.get("/static/img/favicon.svg")
    assert svg.status_code == 200 and svg.mimetype == "image/svg+xml" and b"<svg" in svg.data
    for name in ("favicon-16.png", "favicon-32.png", "apple-touch-icon.png", "icon-192.png", "icon-512.png", "icon-maskable-512.png"):
        response = client.get(f"/static/img/{name}")
        assert response.status_code == 200 and response.data[:8] == b"\x89PNG\r\n\x1a\n", name


def test_manifest_is_valid_and_points_at_real_icons(app):
    client = app.test_client()
    response = client.get("/static/site.webmanifest")
    assert response.status_code == 200 and response.mimetype == "application/manifest+json"
    manifest = json.loads(response.data)
    assert manifest["theme_color"] == "#0f766e"
    for icon in manifest["icons"]:
        assert client.get(icon["src"]).status_code == 200, icon["src"]


@pytest.mark.parametrize("url,staff", [("/", False), ("/auth/login", False), ("/auth/admin/login", False), ("/admin/", False),
                                       ("/user/dashboard", "user"), ("/admin/dashboard", "admin")])
def test_every_layout_links_the_icons(app, url, staff):
    client = app.test_client()
    if staff == "user":
        login(client, make_user("tab@example.com").email)
    elif staff == "admin":
        login(client, make_user("tabadmin@example.com", role="admin").email, staff=True)
    html = client.get(url).get_data(as_text=True)
    assert 'rel="icon" href="/static/img/favicon.svg"' in html and 'rel="apple-touch-icon"' in html and 'name="theme-color"' in html, url
