# Adapted by Mataroa from Bleach 6.4.0 linkifier.py for byline descriptions.
from . import html5lib_shim


def _without_links(tokens):
    """Keep the text of each anchor and preserve formatting outside anchors."""
    in_link = False
    for token in tokens:
        if token.get("name") == "a" and token["type"] in ("StartTag", "EndTag"):
            in_link = token["type"] == "StartTag"
        elif token["type"] == "Characters":
            for part in html5lib_shim.extract_entities(token):
                # The original callback retained only character data inside links.
                if not in_link or part["type"] == "Characters":
                    yield part
        elif not in_link or token["type"] == "SpaceCharacters":
            yield token


def remove_links(html):
    """Remove links from a byline after it has been sanitised."""
    if not html:
        return ""
    parser = html5lib_shim.BleachHTMLParser(
        tags=html5lib_shim.HTML_TAGS,
        strip=False,
        consume_entities=False,
        namespaceHTMLElements=False,
    )
    walker = html5lib_shim.getTreeWalker("etree")
    serializer = html5lib_shim.BleachHTMLSerializer(
        quote_attr_values="always", omit_optional_tags=False, resolve_entities=False
    )
    return serializer.render(_without_links(walker(parser.parseFragment(html))))
