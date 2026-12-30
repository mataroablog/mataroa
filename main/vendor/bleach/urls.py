# Adapted by Mataroa from Bleach 6.4.0 and CPython 3.6.14 urllib.parse.
# Retain only scheme recognition and host bracket checks. See LICENSE.python.
import re

from .html5lib_shim import convert_entities

ALLOWED_SCHEMES = {"http", "https", "mailto"}


def allowed_url(value):
    """Check href and src on a normalised copy. Keep the original for rendering."""
    # Ignore backticks, controls, whitespace and non-ASCII characters.
    url = re.sub(r"[`\x00-\x20\x7f-\U0010ffff]+", "", convert_entities(value)).lower()

    # Preserve the old parser's treatment of host:port as a relative URL.
    prefix, colon, rest = url.partition(":")
    if colon and re.fullmatch(r"[a-z0-9+.\-]+", prefix) and not rest.isdigit():
        if prefix not in ALLOWED_SCHEMES:
            return False
        url = rest

    if url.startswith("//"):
        authority = re.split(r"[/#?]", url[2:], maxsplit=1)[0]
        if ("[" in authority) != ("]" in authority):
            return False
    return True
