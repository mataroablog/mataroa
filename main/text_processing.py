import io
import re
import uuid
import zipfile
from xml.etree import ElementTree

import markdown
import pygments
from django.utils.text import slugify
from pygments.formatters import HtmlFormatter
from pygments.lexers import ClassNotFound, get_lexer_by_name, get_lexer_for_filename

from main import denylist, models
from main.vendor import bleach
from main.vendor.bleach.css_sanitizer import CSSSanitizer


def get_approx_number(number):
    """Get approximate number, eg. 1823 -> 2k"""
    if number > 999:
        approx = round(number / 1000)
        return f"{approx}k"

    return number


def create_post_slug(post_title, owner, post=None):
    """
    Generate slug given post title. Optional post arg for post that already
    exists.
    """
    slug = slugify(post_title)

    # in case of post_title such as این متن است
    if not slug:
        generated_uuid = str(uuid.uuid4())[:8]
        slug = f"{generated_uuid[:3]}-{generated_uuid[3:5]}-{generated_uuid[5:]}"

    # if post is not None, then this is an update op
    if post is not None:
        post_with_same_slugs = models.Post.objects.filter(owner=owner, slug=slug)
        if post_with_same_slugs:
            if post_with_same_slugs.first().id == post.id:
                # if post being updating is the same one, then just return the same slug
                return slug
            else:
                # if post being updating is another one, then add a suffix to differentiate
                slug += "-" + str(uuid.uuid4())[:8]
                return slug

    # if post arg is None, then this is a new post
    # if slug already exists for another post, add a suffix to make it unique
    if models.Post.objects.filter(owner=owner, slug=slug).exists():
        slug += "-" + str(uuid.uuid4())[:8]

    return slug


def syntax_highlight(text):
    """Highlights markdown codeblocks within a markdown text."""

    processed_text = ""
    within_code_block = False
    lexer = None
    code_block = ""
    for line in text.split("\n"):
        # code block backticks found, either begin or end
        if line[:3] == "```":
            if not within_code_block:
                # then this is the beginning of a block
                lang = line[3:].strip()

                if lang:
                    # then this is a *code* block
                    within_code_block = True
                    lang_filename = "file." + lang
                    try:
                        lexer = get_lexer_for_filename(lang_filename)
                    except ClassNotFound:
                        try:
                            lexer = get_lexer_by_name(lang)
                        except ClassNotFound:
                            # can't find lexer, just use C lang as default
                            lexer = get_lexer_by_name("c")

                    # continue because we don't want to add backticks in the processed text
                    continue
                else:
                    # no lang, so just a generic block (non-code)
                    lexer = None

            else:
                # then this is the end of a code block
                # actual highlighting happens here
                within_code_block = False
                highlighted_block = pygments.highlight(
                    code_block,
                    lexer,
                    HtmlFormatter(style="solarized-light", noclasses=True, cssclass=""),
                )
                processed_text += highlighted_block
                code_block = ""  # reset code_block variable

                # continue because we don't want to add backticks in the processed text
                continue

        if within_code_block:
            code_block += line + "\n"
        else:
            processed_text += line + "\n"

    return processed_text


def clean_html(dirty_html, strip_tags=False):
    """Clean potentially evil HTML.

    - strip_tags: true will strip everything, false will escape.
    """
    if strip_tags:
        return bleach.clean(dirty_html, strip=True)

    css_sanitizer = CSSSanitizer(allowed_css_properties=denylist.ALLOWED_CSS_STYLES)
    return bleach.clean(
        dirty_html,
        tags=denylist.ALLOWED_HTML_ELEMENTS,
        attributes=denylist.ALLOWED_HTML_ATTRS,
        css_sanitizer=css_sanitizer,
    )


def md_to_html(markdown_string, strip_tags=False):
    """Return HTML formatted string, given a markdown one."""
    if not markdown_string:
        return ""
    dirty_html = markdown.markdown(
        syntax_highlight(markdown_string),
        extensions=[
            "markdown.extensions.fenced_code",
            "markdown.extensions.tables",
            "markdown.extensions.footnotes",
            "markdown.extensions.toc",
        ],
    )
    return clean_html(dirty_html, strip_tags)


class SVGTreeBuilder(ElementTree.TreeBuilder):
    def doctype(self, name, pubid, system):
        # Reject DTDs before the parser can expand custom entities.
        raise ValueError("SVG document types are not supported.")


def _xml_local_name(name):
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
                if _xml_local_name(child.tag) not in {"script", "foreignobject"}
            ]
            pending.extend(element)
            for key, value in list(element.items()):
                name = _xml_local_name(key)
                if name.startswith("on") or (
                    name in {"href", "src"}
                    and "".join(value.split()).casefold().startswith("javascript:")
                ):
                    del element.attrib[key]

        return ElementTree.tostring(root, encoding="utf-8")
    except (ElementTree.ParseError, LookupError, RecursionError) as exc:
        raise ValueError("Invalid SVG file.") from exc


def remove_control_chars(text):
    """Remove control characters from a string.

    We remove all characters of the Cc category of unicode, except for
    \t (tab), \n (new line), \r (carriage return).
    See http://www.unicode.org/reports/tr44/#General_Category_Values
    """
    control_char_string = "".join(denylist.DISALLOWED_CHARACTERS)
    control_char_re = re.compile(f"[{re.escape(control_char_string)}]")
    return control_char_re.sub(" ", text)


def remove_surrogate_chars(text):
    """Remove UTF-16 surrogate code points from a string."""
    return "".join(char for char in text if not 0xD800 <= ord(char) <= 0xDFFF)


def sanitize_text(text):
    """Remove characters that should not be persisted as user-provided text."""
    return remove_surrogate_chars(remove_control_chars(text))


def get_markdown_export_files(user):
    export_files = []

    posts = models.Post.objects.filter(owner=user)
    for post in posts:
        pub_date = post.published_at or post.created_at
        title = post.slug + ".md"
        body = f"# {post.title}\n\n"
        body += f"> Published on {pub_date.strftime('%b %-d, %Y')}\n\n"
        body += f"{post.body}\n"
        export_files.append((title, io.BytesIO(body.encode())))

    pages = models.Page.objects.filter(owner=user)
    for page in pages:
        title = f"pages/{page.slug}.md"
        body = f"# {page.title}\n\n"
        body += f"{page.body}\n"
        export_files.append((title, io.BytesIO(body.encode())))

    return export_files


def generate_markdown_export(user_id):
    """
    Generates a markdown export ZIP file in /tmp/.
    Returns (export name, export filepath).
    """
    user = models.User.objects.get(id=user_id)
    export_files = get_markdown_export_files(user)

    # write zip archive in /tmp/
    export_name = "export-markdown-" + str(uuid.uuid4())[:8]
    container_dir = f"{user.username}-mataroa-blog"
    zip_outfile = f"/tmp/{export_name}.zip"
    with zipfile.ZipFile(
        zip_outfile, "a", zipfile.ZIP_DEFLATED, False
    ) as export_archive:
        for file_name, data in export_files:
            export_archive.writestr(
                export_name + f"/{container_dir}/" + file_name, data.getvalue()
            )

    return (export_name, zip_outfile)


def escape_quotes(input_string):
    output_string = input_string.replace('"', '\\"')
    return output_string
