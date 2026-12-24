import json
import urllib.error
import urllib.request

from django.conf import settings

SESSIONS_URL = "https://app.dodomain.io/api/v1/sessions"


class DoDomainError(Exception):
    pass


def is_enabled():
    return bool(settings.DODOMAIN_SECRET_KEY and settings.CUSTOM_DOMAIN_IP)


def create_connect_url(domain, ip, return_url):
    """
    Create a doDomain connect session for a domain with one A record and
    return the URL of the page where the user checks the record.
    Only the domain, the IP and the return URL are sent.
    """
    payload = {
        "domain": domain,
        "records": [{"type": "A", "host": "@", "value": ip}],
        "returnUrl": return_url,
    }
    request = urllib.request.Request(
        SESSIONS_URL,
        data=json.dumps(payload).encode(),
        headers={
            "Authorization": f"Bearer {settings.DODOMAIN_SECRET_KEY}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            body = json.load(response)
    except urllib.error.HTTPError as e:
        if e.code == 402:
            raise DoDomainError("The doDomain connection limit was reached.") from None
        if e.code == 429:
            raise DoDomainError("doDomain is busy, try again in a minute.") from None
        raise DoDomainError("doDomain did not accept this domain.") from None
    except (urllib.error.URLError, TimeoutError, ValueError):
        raise DoDomainError("Could not reach doDomain.") from None

    connect_url = body.get("connectUrl") if isinstance(body, dict) else None
    if not isinstance(connect_url, str) or not connect_url.startswith("https://"):
        raise DoDomainError("doDomain sent an unexpected response.")
    return connect_url
