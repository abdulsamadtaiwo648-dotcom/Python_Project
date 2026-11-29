"""Where SoloBiz is running. Render and Google Cloud Run each set variables we can read,
so the same code runs on either host. Nothing here depends on a particular host name."""

import os
from typing import Mapping, Optional

_TRUTHY = {"1", "true", "yes", "on"}


def truthy(value: Optional[str]) -> bool:
    return str(value or "").strip().lower() in _TRUTHY


def on_render(env: Mapping[str, str] = os.environ) -> bool:
    return bool(env.get("RENDER"))


def on_cloud_run(env: Mapping[str, str] = os.environ) -> bool:
    return bool(env.get("K_SERVICE"))


def hosted(env: Mapping[str, str] = os.environ) -> bool:
    """True on any hosted platform, or whenever a real database is configured."""
    return bool(env.get("DATABASE_URL") or on_render(env) or on_cloud_run(env))


def cookie_secure(env: Mapping[str, str], override: str) -> bool:
    """Secure cookies on hosted platforms, unless the environment overrides it explicitly."""
    value = env.get(override)
    if value is None:
        return hosted(env)
    return truthy(value)


def app_version(env: Mapping[str, str] = os.environ) -> str:
    """The version shown in /healthz: an explicit APP_VERSION, else the build's commit."""
    return (
        (env.get("APP_VERSION") or "").strip()
        or (env.get("GIT_COMMIT") or "").strip()[:12]
        or (env.get("RENDER_GIT_COMMIT") or "").strip()[:12]
        or "dev"
    )


def commit_short(env: Mapping[str, str] = os.environ) -> str:
    """The short commit for /healthz, from the build's commit variables (Render or Cloud Run builds)."""
    return ((env.get("GIT_COMMIT") or env.get("RENDER_GIT_COMMIT") or "").strip())[:7]
