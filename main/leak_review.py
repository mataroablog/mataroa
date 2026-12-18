"""Review signals for possible redistribution. Never infer ownership from a score."""

import re
import unicodedata
from collections import defaultdict

from main import blog_classification, gallery_campaigns

TERMS = {
    "OnlyFans": r"\b[o0]nly\s*fans\b",
    "Other platforms": r"\b(?:fansly|fanvue|manyvids|fancentro)\b",
    "Leaks": r"\b(?:leaks?|leaked|stolen|rip(?:ped)? packs?)\b",
    "Nudes": r"\b(?:nudes?|naked)\b",
    "Sex pics / videos": r"\bsex\s*(?:pics?|photos?|videos?|tapes?)\b",
    "Porn": r"\b(?:porn(?:o|ography)?|xxx|nsfw|uncensored)\b",
    "Collections": r"\b(?:full (?:packs?|collection|gallery)|download (?:all|pack)|mega folder)\b",
}
PATTERNS = {key: re.compile(value) for key, value in TERMS.items()}
ADULT = set(TERMS) - {"Leaks", "Collections"}
CREATOR = re.compile(
    r"^@?([\w.]{3,40})\s+((?:[o0]nly\s*fans|fansly|nudes?|leaked)\b.*)$"
)


def normalize(value):
    text = unicodedata.normalize("NFKC", value).casefold()
    return re.sub(r"[\s._-]+", " ", text.replace("\u200b", "")).strip()


def keywords(text):
    return {key for key, pattern in PATTERNS.items() if pattern.search(text)}


def signals(title, text, slug="", images=0, linked_images=0):
    title = normalize(title)
    content = " ".join((title, normalize(slug), normalize(text)))
    if blog_classification.DISCUSSION.search(content):
        return {}
    terms = keywords(content)
    if not terms & ADULT:
        return {}
    return {
        "terms": terms,
        "gallery": images >= 2 and len(text) <= 800,
        "linked": linked_images >= 2,
        "creator": CREATOR.match(title),
    }


def classify(evidence, samples, busiest, repeated):
    campaign = evidence["campaign"]
    archive = campaign.get("family") == gallery_campaigns.FAMILY
    explicit = "pornography" in evidence["category_reasons"]
    items = [item for item in samples if item]
    # Require context within a single item. A creator profile or a directory
    # linking to OnlyFans alone is not evidence of redistribution.
    leak = any("Leaks" in item["terms"] for item in items)
    galleries = sum(item["gallery"] for item in items)
    linked = sum(item["linked"] for item in items)
    if not (explicit or leak or (archive and items) or galleries or linked):
        return {}
    creators = defaultdict(set)
    for item in items:
        if match := item["creator"]:
            creators[match[2]].add(match[1])
    terms = set().union(*(item["terms"] for item in items))
    reasons = []
    for condition, points, reason in [
        (archive, 45, "Gallery template with corroborating destination or tracking"),
        (leak, 30, "Leak wording alongside an adult term or platform"),
        (
            galleries >= 2 or (archive and campaign["matched"] >= 2),
            20,
            "Repeated gallery layout",
        ),
        (
            any(len(names) >= 3 for names in creators.values()),
            15,
            "Same title with at least three different leading names",
        ),
        (linked >= 2, 15, "Multiple linked thumbnails in repeated posts or pages"),
        (repeated, 10, "Repeated titles or body text"),
        (
            busiest >= 20,
            10,
            f"{busiest} posts created on one day, excluding backdated posts",
        ),
        (galleries >= 2, 10, "Short text accompanying multiple images"),
        (terms or explicit, 5, "Adult terms or explicit distribution wording"),
    ]:
        if condition:
            reasons.append({"points": points, "reason": reason})
    return {
        "score": sum(reason["points"] for reason in reasons),
        "reasons": reasons,
        "terms": sorted(terms),
        "queue": ("strong" if campaign["strong"] else "weak") if archive else "other",
    }
