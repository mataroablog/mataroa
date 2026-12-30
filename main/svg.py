from xml.etree import ElementTree


class SVGTreeBuilder(ElementTree.TreeBuilder):
    def doctype(self, name, pubid, system):
        # Reject DTDs before the parser can expand custom entities.
        raise ValueError("SVG document types are not supported.")


def _local_name(name):
    return name.rsplit("}", 1)[-1].casefold()


def strip_svg_scripts(data):
    """Remove common script sources. Keep the CSP sandbox on served images."""
    parser = ElementTree.XMLParser(target=SVGTreeBuilder())
    try:
        root = ElementTree.fromstring(data, parser=parser)
        if root.tag not in {"svg", "{http://www.w3.org/2000/svg}svg"}:
            raise ValueError("Expected an SVG root element.")

        pending = [root]
        while pending:
            element = pending.pop()
            element[:] = [
                child
                for child in element
                if _local_name(child.tag) not in {"script", "foreignobject"}
            ]
            pending.extend(element)
            for key, value in list(element.items()):
                name = _local_name(key)
                if name.startswith("on") or (
                    name in {"href", "src"}
                    and "".join(value.split()).casefold().startswith("javascript:")
                ):
                    del element.attrib[key]

        return ElementTree.tostring(root, encoding="utf-8")
    except (ElementTree.ParseError, LookupError, RecursionError) as exc:
        raise ValueError("Invalid SVG file.") from exc
