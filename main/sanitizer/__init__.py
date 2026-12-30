# Adapted by Mataroa from Bleach 6.4.0 (Apache 2.0). See LICENSE.
"""Sanitise rendered Markdown for use in HTML fragments."""

import re

from main import denylist
from main.vendor import tinycss2
from main.vendor.html5lib.constants import namespaces, prefixes

from .entities import Serializer, extract_entities
from .parser import FragmentParser
from .urls import allowed_url

HTML_TAGS = frozenset(denylist.ALLOWED_HTML_ELEMENTS)
BYLINE_TAGS = frozenset(
    [
        "a",
        "abbr",
        "acronym",
        "b",
        "blockquote",
        "code",
        "em",
        "i",
        "li",
        "ol",
        "strong",
        "ul",
    ]
)
BYLINE_ATTRIBUTES = {"a": {"href", "title"}, "abbr": {"title"}, "acronym": {"title"}}

# These additional inline properties were enabled by the original CSS filter.
SVG_PROPERTIES = {
    "fill",
    "fill-opacity",
    "fill-rule",
    "stroke",
    "stroke-width",
    "stroke-linecap",
    "stroke-linejoin",
    "stroke-opacity",
}
URL_ATTRIBUTES = {(None, "href"), (None, "src"), (namespaces["xlink"], "href")}
CONTROL_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")


def _clean_style(style):
    """Keep allowed declarations and the spacing and comments between them."""
    kept = []
    for token in tinycss2.parse_declaration_list(style):
        if token.type == "declaration":
            if (
                token.lower_name in denylist.ALLOWED_CSS_STYLES
                or token.lower_name in SVG_PROPERTIES
            ):
                kept.append(token)
        elif (
            token.type in ("comment", "whitespace")
            and kept
            and kept[-1].type != token.type
        ):
            kept.append(token)
    return tinycss2.serialize(kept).strip()


def _clean_attributes(tag, attributes, strip):
    allowed = BYLINE_ATTRIBUTES.get(tag, ()) if strip else denylist.ALLOWED_HTML_ATTRS
    cleaned = {}
    for key, value in attributes.items():
        _, name = key
        if name not in allowed:
            continue
        if key in URL_ATTRIBUTES and not allowed_url(value):
            continue
        if key == (None, "style"):
            value = _clean_style(value)
        cleaned[key] = value
    return cleaned


def _literal_tag(token):
    """Render a disallowed tag introduced by HTML tree repair as escaped text."""
    name = token["name"]
    if token["type"] == "EndTag":
        return f"</{name}>"
    attrs = []
    for (namespace, attr), value in token["data"].items():
        if namespace and not attr:
            attr = namespace
        elif namespace in prefixes:
            attr = f"{prefixes[namespace]}:{attr}"
        attrs.append(f' {attr}="{value}"')
    end = "/>" if token.get("selfClosing") else ">"
    return f"<{name}{''.join(attrs)}{end}"


def _filter_tokens(tokens, tags, strip):
    # Check the tree again after parsing. HTML repair can insert elements.
    for token in tokens:
        kind = token["type"]
        if kind == "Comment":
            continue
        if kind == "Characters":
            token["data"] = CONTROL_CHARS.sub("?", token["data"])
            yield from extract_entities(token)
            continue
        if kind in ("StartTag", "EmptyTag", "EndTag"):
            if token["name"] not in tags:
                if not strip:
                    yield {"type": "Characters", "data": _literal_tag(token)}
                continue
            if "data" in token:
                token["data"] = _clean_attributes(token["name"], token["data"], strip)
        yield token


def _clean(html, tags, strip):
    if not isinstance(html, str):
        raise TypeError("Expected HTML text")
    if not html:
        return ""
    # The parser has mutable state. Each fragment needs a fresh instance.
    tokens = FragmentParser(tags, strip).parse(html)
    return Serializer(escape_lt_in_attrs=True).render(
        _filter_tokens(tokens, tags, strip)
    )


def clean_html(html, strip_tags=False):
    """Escape disallowed tags, or strip down to limited formatting for bylines."""
    if strip_tags:
        return _clean(html, BYLINE_TAGS, strip=True)
    return _clean(html, HTML_TAGS, strip=False)


def strip_html(html):
    """Strip all tags from a rendered post, retaining paragraph breaks."""
    return _clean(html, frozenset(), strip=True)


def _without_links(tokens):
    in_link = False
    for token in tokens:
        if token.get("name") == "a" and token["type"] in ("StartTag", "EndTag"):
            in_link = token["type"] == "StartTag"
        elif token["type"] == "Characters":
            for part in extract_entities(token):
                # The original callback retained only character data inside links.
                if not in_link or part["type"] == "Characters":
                    yield part
        elif not in_link or token["type"] == "SpaceCharacters":
            yield token


def remove_links(html):
    """Flatten links in a sanitised byline, keeping formatting outside anchors."""
    if not html:
        return ""
    # The old second pass escaped the obsolete acronym tag.
    tokens = FragmentParser(BYLINE_TAGS - {"acronym"}, strip=False).parse(html)
    return Serializer().render(_without_links(tokens))
