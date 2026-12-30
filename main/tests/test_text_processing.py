from django.test import SimpleTestCase

from main import denylist, models, text_processing


class RemoveControlCharsTestCase(SimpleTestCase):
    def test_replaces_disallowed_control_chars_with_spaces(self):
        text = "".join(denylist.DISALLOWED_CHARACTERS)

        self.assertEqual(
            text_processing.remove_control_chars(text),
            " " * len(denylist.DISALLOWED_CHARACTERS),
        )

    def test_preserves_allowed_control_chars(self):
        text = "tab:\t newline:\n carriage-return:\r"

        self.assertEqual(text_processing.remove_control_chars(text), text)


class RemoveSurrogateCharsTestCase(SimpleTestCase):
    def test_removes_high_and_low_surrogate_chars(self):
        text = "before\ud835middle\udc00after"

        self.assertEqual(
            text_processing.remove_surrogate_chars(text),
            "beforemiddleafter",
        )

    def test_preserves_valid_non_bmp_chars(self):
        text = "Mathematical A: \U0001d400; emoji: \U0001f600"

        self.assertEqual(text_processing.remove_surrogate_chars(text), text)


class SanitizeTextTestCase(SimpleTestCase):
    def test_sanitizes_control_and_surrogate_chars(self):
        text = "before\x00control\ud835surrogate"

        self.assertEqual(
            text_processing.sanitize_text(text),
            "before controlsurrogate",
        )


class RenderMarkdownTests(SimpleTestCase):
    def test_disallowed_markup_is_escaped_and_comments_are_removed(self):
        self.assertEqual(
            text_processing.md_to_html("Hi <example>literal</example> <!-- ignore -->"),
            "<p>Hi &lt;example&gt;literal&lt;/example&gt; </p>",
        )

    def test_disallowed_urls_and_event_attributes_are_removed(self):
        self.assertEqual(
            text_processing.md_to_html(
                '<a href="javascript:example()">link</a> '
                '<img src="data:text/html,test" alt="sample" onerror="bad()">'
            ),
            '<p><a>link</a> <img alt="sample"></p>',
        )

    def test_inline_css_is_filtered(self):
        self.assertEqual(
            text_processing.md_to_html(
                '<span style="color: red; position: absolute; padding: 2px">red</span>'
            ),
            '<p><span style="color: red; padding: 2px;">red</span></p>',
        )

    def test_mathml_and_embeds(self):
        math = "<math><mfrac><mi>x</mi><mn>2</mn></mfrac></math>"
        self.assertEqual(text_processing.md_to_html(math), math)
        self.assertEqual(
            text_processing.md_to_html(
                '<iframe src="https://example.org" allowfullscreen></iframe>'
            ),
            '<iframe src="https://example.org" allowfullscreen=""></iframe>',
        )
        self.assertEqual(
            text_processing.md_to_html('<audio controls src="/file.ogg"></audio>'),
            '<p><audio controls src="/file.ogg"></audio></p>',
        )

    def test_heading_and_anchor(self):
        self.assertEqual(
            text_processing.md_to_html("## Hello\n\nHi [world](#hello)."),
            '<h2 id="hello">Hello</h2>\n<p>Hi <a href="#hello">world</a>.</p>',
        )

    def test_byline_text_preserves_formatting_and_removes_links(self):
        user = models.User(blog_byline="**One** & [two](/url) https://example.org")
        self.assertEqual(
            user.blog_byline_as_text,
            "<strong>One</strong> &amp; two https://example.org",
        )

    def test_pending_comments_use_the_same_filter_as_posts(self):
        body = '<a href="https://example.org" onclick="example()">link</a>'
        expected = '<p><a href="https://example.org">link</a></p>'
        self.assertEqual(models.Comment(body=body).body_as_html, expected)
        self.assertEqual(models.Post(body=body).body_as_html, expected)

    def test_byline_flattens_links_and_leaves_addresses_as_text(self):
        user = models.User(
            blog_byline="[A **bold** & _nice_ link](/url) with a@example.org"
        )
        self.assertEqual(
            user.blog_byline_as_text, "A bold &amp; nice link with a@example.org"
        )

    def test_byline_matches_existing_entity_handling_inside_links(self):
        user = models.User(blog_byline="[a &copy; b &amp; c](/url) &copy;")
        self.assertEqual(user.blog_byline_as_text, "a  b &amp; c &copy;")

    def test_css_property_names_ignore_only_ascii_case(self):
        self.assertEqual(
            text_processing.clean_html(
                '<span style="COLOR: teal; BacKground: red; width: calc(100% - 1em)">abc</span>'
            ),
            '<span style="COLOR: teal; width: calc(100% - 1em);">abc</span>',
        )

    def test_attribute_escaping_preserves_existing_entities(self):
        self.assertEqual(
            text_processing.clean_html(
                '<a href="/?a=1&amp;b=2" title="1 < 2 & 3">🐈</a>'
            ),
            '<a href="/?a=1&amp;b=2" title="1 &lt; 2 &amp; 3">🐈</a>',
        )

    def test_table_repairs_preserve_surrounding_text(self):
        self.assertEqual(
            text_processing.clean_html(
                "<p>one<table><tr><td>two</td></tr></table>three</p>"
            ),
            "<p>one</p><table><tbody><tr><td>two</td></tr></tbody></table>three<p></p>",
        )

    def test_post_text_strips_formatting_and_keeps_paragraph_breaks(self):
        post = models.Post(body="## Heading\n\nA [link](/a) &amp; **bold**.")
        self.assertEqual(post.body_as_text, "Heading\n\nA link &amp; bold.")

    def test_byline_keeps_only_limited_formatting(self):
        byline = '<div><abbr title="Author" class="name">A</abbr> <span style="color: red">B</span></div>'
        user = models.User(blog_byline=byline)
        self.assertEqual(user.blog_byline_as_text, '<abbr title="Author">A</abbr> B')

    def test_byline_escapes_obsolete_acronym_tag(self):
        user = models.User(blog_byline="<acronym>NY</acronym>")
        self.assertEqual(user.blog_byline_as_text, "&lt;acronym&gt;NY&lt;/acronym&gt;")

    def test_link_targets_retain_their_original_spelling(self):
        for target in (
            "/about",
            "#part",
            "example.org:8080",
            "//example.org/path",
            "https://[::1]/",
            "mailto:hello@example.org",
            "HTTPS://example.org",
            "https&#58;//example.org/?x=1&amp;y=2",
        ):
            with self.subTest(target=target):
                html = f'<a href="{target}">link</a>'
                self.assertEqual(text_processing.clean_html(html), html)

    def test_unsupported_scheme_and_unbalanced_host_brackets(self):
        for target in ("ftp://example.org", "https://[broken", "//broken]"):
            with self.subTest(target=target):
                html = f'<a href="{target}">link</a><img src="{target}">'
                self.assertEqual(text_processing.clean_html(html), "<a>link</a><img>")

    def test_svg_style_properties_stay_available_in_inline_css(self):
        self.assertEqual(
            text_processing.clean_html(
                '<span style="fill: red; position: static; stroke: blue">ok</span>'
            ),
            '<span style="fill: red; stroke: blue;">ok</span>',
        )

    def test_entities_and_unfinished_tags(self):
        self.assertEqual(
            text_processing.clean_html("A & B &#169; &copy; &unknown; &amp; <sample"),
            "A &amp; B &#169; &copy; &amp;unknown; &amp; &lt;sample",
        )
