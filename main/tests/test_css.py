from django.test import SimpleTestCase

from main import denylist
from main.sanitizer import clean_html
from main.sanitizer.css import clean_style


class InlineStyleTests(SimpleTestCase):
    def test_css_and_svg_properties(self):
        svg = (
            "fill",
            "fill-opacity",
            "fill-rule",
            "stroke",
            "stroke-width",
            "stroke-linecap",
            "stroke-linejoin",
            "stroke-opacity",
        )
        for prop in (*denylist.ALLOWED_CSS_STYLES, *svg):
            with self.subTest(prop=prop):
                self.assertEqual(clean_style(f"{prop}: inherit"), f"{prop}: inherit;")

    def test_property_escapes_and_ascii_case(self):
        self.assertEqual(
            clean_style(
                r"\63 olor:teal; p\6f sition:fixed; BacKground:blue; WIDTH: 4px"
            ),
            "color:teal; WIDTH: 4px;",
        )

    def test_semicolons_in_strings_and_escaped_names(self):
        self.assertEqual(
            clean_style(
                r"font-family:'A; B', D\'Angelo, X\;Y; position: fixed; color: red"
            ),
            r"""font-family:"A; B", D\'Angelo, X\;Y; color: red;""",
        )

    def test_attribute_quotes_after_css_serialisation(self):
        self.assertEqual(
            clean_html(
                """<p style="font-family: 'A; B'; color: red; position: fixed">x</p>"""
            ),
            """<p style='font-family: "A; B"; color: red;'>x</p>""",
        )

    def test_comments_and_important(self):
        self.assertEqual(
            clean_style(
                "color:red; /* keep; this */ position: absolute; "
                "padding: 1em ! /**/ IMPORTANT  "
            ),
            "color:red; /* keep; this */ padding: 1em !important;",
        )

    def test_nested_functions_and_url(self):
        self.assertEqual(
            clean_style(
                "background: URL(  /image;v2.png  ) no-repeat; left: 1px; "
                "width: calc(100% - var(--gap, 1em))"
            ),
            "background: url(/image;v2.png) no-repeat; width: calc(100% - var(--gap, 1em));",
        )

    def test_escaped_newlines(self):
        self.assertEqual(
            clean_style("font-family:Example\\\r\nName, 'One\\\nTwo'"),
            'font-family:Example\\\nName, "OneTwo";',
        )

    def test_adjacent_dimensions_stay_separate(self):
        self.assertEqual(
            clean_style("width:calc(10px+2px)"), "width:calc(10px/**/+2px);"
        )

    def test_invalid_declarations_and_at_rules(self):
        self.assertEqual(
            clean_style(
                "position: absolute; color; @import 'a.css'; "
                "@media print {color: red;} width: 1px {color:blue}; display: block"
            ),
            "display: block;",
        )

    def test_incomplete_values(self):
        for style, expected in (
            (
                "background: url(two words); width:2px",
                "background: url([bad url]); width:2px;",
            ),
            (
                "margin: var(--space, calc(1em + 2px",
                "margin: var(--space, calc(1em + 2px));",
            ),
            ("color:blue; /* tail", "color:blue; /* tail*/"),
            ('font-family:"unclosed; color:red', 'font-family:"unclosed; color:red;'),
        ):
            with self.subTest(style=style):
                self.assertEqual(clean_style(style), expected)

    def test_deeply_nested_values(self):
        value = "calc(" * 1500 + "1px" + ")" * 1500
        self.assertEqual(clean_style(f"width:{value}; left:0"), f"width:{value};")

    def test_escaped_and_quoted_urls(self):
        self.assertEqual(
            clean_style(r"background: url(/my\ image.png) #f3f3f3; color: #00ffcc"),
            r"background: url(/my\ image.png) #f3f3f3; color: #00ffcc;",
        )
        self.assertEqual(
            clean_style("background: url('image;v2.png') #123; width: 50%"),
            'background: url("image;v2.png") #123; width: 50%;',
        )

    def test_identifier_and_string_escapes(self):
        self.assertEqual(
            clean_style(r"font-family: \31 23, '\41 bc', sans-serif"),
            r'font-family: \31 23, "Abc", sans-serif;',
        )

    def test_unicode_range_spelling(self):
        self.assertEqual(
            clean_style("font-family: u+0a??, U+0041-005A"),
            "font-family: U+A00-AFF, U+41-5A;",
        )
