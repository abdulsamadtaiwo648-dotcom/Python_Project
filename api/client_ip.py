"""The address of the person making a request, when the app runs behind Render's proxy.

Render's proxy adds the address it received the request from to the end of X-Forwarded-For. The
entries before it come from the client and can be made up, so the left-most value is never used.
TRUSTED_PROXY_HOPS says how many proxies sit in front of the app (default 1): the address is the
entry that many places from the right.
"""

import os

from fastapi import Request


def trusted_hops():
    try:
        return max(0, int(os.environ.get("TRUSTED_PROXY_HOPS", "1")))
    except ValueError:
        return 1


def client_ip(request: Request) -> str:
    """The real client address, or the direct peer when no proxy header is present."""
    hops = trusted_hops()
    if hops:
        forwarded = [part.strip() for part in request.headers.get("x-forwarded-for", "").split(",") if part.strip()]
        if len(forwarded) >= hops:
            return forwarded[-hops]
    return request.client.host if request.client else ""
