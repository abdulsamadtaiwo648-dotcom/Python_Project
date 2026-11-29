"""Hosting detection: the same code runs on Render, Google Cloud Run, or a laptop."""

from server.hosting import app_version, commit_short, cookie_secure, hosted, on_cloud_run, on_render


def test_render_is_hosted():
    assert on_render({"RENDER": "true"}) and hosted({"RENDER": "true"})


def test_cloud_run_is_hosted():
    assert on_cloud_run({"K_SERVICE": "solobiz"}) and hosted({"K_SERVICE": "solobiz"})


def test_a_database_url_alone_counts_as_hosted():
    assert hosted({"DATABASE_URL": "postgresql://example"})


def test_a_laptop_is_not_hosted():
    assert not hosted({})


def test_secure_cookies_follow_the_host_unless_overridden():
    assert cookie_secure({"K_SERVICE": "solobiz"}, "SESSION_COOKIE_SECURE") is True
    assert cookie_secure({}, "SESSION_COOKIE_SECURE") is False
    assert cookie_secure({"RENDER": "true", "SESSION_COOKIE_SECURE": "false"}, "SESSION_COOKIE_SECURE") is False
    assert cookie_secure({"SESSION_COOKIE_SECURE": "1"}, "SESSION_COOKIE_SECURE") is True


def test_version_prefers_the_explicit_app_version_then_the_build_commit():
    assert app_version({"APP_VERSION": "2026.11.1", "GIT_COMMIT": "874bb64abcdef"}) == "2026.11.1"
    assert app_version({"GIT_COMMIT": "874bb64abcdef1234"}) == "874bb64abcde"
    assert app_version({"RENDER_GIT_COMMIT": "874bb64abcdef1234"}) == "874bb64abcde"
    assert app_version({}) == "dev"


def test_healthz_commit_is_seven_characters_from_either_build_variable():
    assert commit_short({"GIT_COMMIT": "874bb64abcdef"}) == "874bb64"
    assert commit_short({"RENDER_GIT_COMMIT": "874bb64abcdef"}) == "874bb64"
    assert commit_short({}) == ""
