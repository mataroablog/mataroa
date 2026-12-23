"""Collect brand evidence during the scheduled scan, without requesting any URLs."""

from collections import Counter, defaultdict

from django.conf import settings
from django.utils import timezone

from main import models
from main import support_impersonation as support
from main.views.moderation_inbox import ContentPreview

OTHER, SUSPICIOUS, PRIORITY = range(3)
TOLL_FREE = {"800", "833", "844", "855", "866", "877", "888"}
EXAMPLES = 3


def external(host, excluded):
    return not any(host == root or host.endswith("." + root) for root in excluded)


def items(owners):
    """Stream full published archives, including posts outside the spam sample."""
    for user in models.User.objects.filter(pk__in=owners).only(
        "username", "blog_title", "blog_byline", "footer_note", "custom_domain"
    ):
        profile = " ".join(
            filter(
                None,
                [
                    user.blog_title,
                    user.blog_byline,
                    user.footer_note,
                    user.custom_domain,
                ],
            )
        )
        yield user.pk, "profile", user.pk, user.username, "", profile

    for kind, qs in (
        ("page", models.Page.objects.all()),
        ("post", models.Post.objects.filter(published_at__lte=timezone.now().date())),
    ):
        rows = (
            qs.filter(owner_id__in=owners)
            .order_by("pk")
            .values_list("owner_id", "pk", "title", "slug", "body")
        )
        for owner_id, pk, title, slug, body in rows.iterator(chunk_size=50):
            yield owner_id, kind, pk, title, slug, body or ""


class Evidence:
    def __init__(self, brand):
        self.brand = brand
        self.counts = Counter()
        self.published = 0
        self.domains = Counter()
        self.phones = Counter()
        self.examples = []
        self.priority = OTHER

    def add(self, kind, pk, title, term, preview, phones, domains):
        self.counts[kind] += 1
        if kind == "post":
            # A destination appearing 100 times in one article still counts once.
            self.domains.update(domains)
            self.phones.update(phones.keys())
        text = preview.text
        priority = OTHER
        reason = f"Mentions {term}"
        if support.WARNING.search(title):
            reason = "Warning in title"
        elif term in title.lower():
            if kind == "profile":
                priority, reason = SUSPICIOUS, "Brand in username"
            elif any(n[2:5] in TOLL_FREE for n in phones):
                priority, reason = PRIORITY, "Toll-free number in a brand article"
            elif phones and max(phones.values()) >= 5:
                priority, reason = PRIORITY, "Phone number repeated at least five times"
            elif phones and support.SUPPORT.search(text):
                priority, reason = PRIORITY, "Support language with a phone number"
            elif phones:
                priority, reason = SUSPICIOUS, "Brand in title with a phone number"
            elif domains:
                priority, reason = SUSPICIOUS, "Brand in title with an external link"
        self.priority = max(self.priority, priority)
        position = text.lower().find(term)
        if phones and (number := support.PHONE.search(text)):
            position = number.start()
        start = max(0, position - 100)
        self.examples.append(
            {
                "priority": priority,
                "reason": reason,
                "kind": kind,
                "id": pk,
                "title": title,
                "excerpt": text[start : start + 320],
                "phones": dict(phones.most_common(3)),
                "domains": sorted(domains)[:5],
            }
        )
        self.examples.sort(key=lambda e: -e["priority"])
        del self.examples[EXAMPLES:]


def scan(owners):
    rules = {
        brand: [term.lower() for term in brand.terms]
        for brand in models.ModerationBrand.objects.filter(enabled=True)
    }
    results = defaultdict(dict)
    if not rules:
        return results
    users = {owner.pk: owner for owner in owners}
    published = Counter()
    for owner_id, kind, pk, title, slug, body in items(users):
        if kind == "post":
            published[owner_id] += 1
        head = title.lower()
        content = (slug + " " + body).lower()
        preview = None
        for brand, terms in rules.items():
            term = next((t for t in terms if t in head), None) or next(
                (t for t in terms if t in content), None
            )
            if not term:
                continue
            if preview is None:
                user = users[owner_id]
                preview = ContentPreview(body, user.blog_absolute_url + "/")
                phones = support.phone_counts(support.normalize(preview.text))
            excluded = {settings.CANONICAL_HOST.split(":")[0], user.custom_domain or ""}
            excluded.update(brand.official_domains.split(", "))
            domains = {
                domain
                for d in preview.domains
                if (domain := d.lower().removeprefix("www.").rstrip("."))
                and len(domain) <= 253
                and external(domain, excluded)
            }
            matches = results[owner_id]
            if brand.pk not in matches:
                matches[brand.pk] = Evidence(brand)
            matches[brand.pk].add(kind, pk, title, term, preview, phones, domains)
    for owner_id, matches in results.items():
        for evidence in matches.values():
            evidence.published = published[owner_id]
    return results


def save_matches(finding, results, previous):
    """Called with the owner and finding locked. Preserve unchanged dismissals."""
    for brand_id, old in previous.items():
        if brand_id not in results:
            old.delete()
    for brand_id, result in results.items():
        # Editing a rule clears its matches. Never put pre-edit results back.
        if (
            not models.ModerationBrand.objects.filter(
                pk=brand_id, updated_at=result.brand.updated_at
            )
            .select_for_update()
            .exists()
        ):
            continue
        evidence = {
            "counts": dict(result.counts),
            "examples": result.examples,
            "domains": dict(result.domains),
            "phones": dict(result.phones),
        }
        if old := previous.get(brand_id):
            if old.evidence == evidence:
                # An unrelated publication changes coverage, not the review decision.
                if old.published != result.published:
                    old.published = result.published
                    old.save(update_fields=["published"])
                continue
            old.delete()
        match = models.BrandMatch.objects.create(
            brand_id=brand_id,
            finding=finding,
            posts=result.counts["post"],
            published=result.published,
            priority=result.priority,
            evidence=evidence,
        )
        models.BrandDestination.objects.bulk_create(
            [
                models.BrandDestination(
                    match=match, kind=kind, value=value, posts=count
                )
                for kind, totals in (
                    ("domain", result.domains),
                    ("phone", result.phones),
                )
                for value, count in totals.items()
            ]
        )
