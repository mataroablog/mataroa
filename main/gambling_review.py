"""Evidence and ranking for blogs already classified as gambling promotions."""

from collections import Counter

from main import blog_classification, moderation_campaigns

FAMILY = "gambling-article"
REFERRAL_KEYS = {
    "affiliate",
    "affiliate_id",
    "aff",
    "aff_id",
    "affid",
    "ref",
    "referral",
    "ref_id",
}

# Second-level labels that are not brand names, as in mostbet.web.pk or x.co.cz.
GENERIC_SECOND_LEVEL = {
    "ac",
    "biz",
    "co",
    "com",
    "edu",
    "gov",
    "info",
    "net",
    "org",
    "web",
}


def brand_key(domain):
    """Approximate brand of a destination: mostbet-deu-de.com → mostbet."""
    labels = [
        label for label in domain.lower().removeprefix("www.").split(".") if label
    ]
    if not labels:
        return ""
    if len(labels) > 1:
        labels = labels[:-1]
    if len(labels) > 1 and labels[-1] in GENERIC_SECOND_LEVEL:
        labels = labels[:-1]
    if labels[-1].startswith("xn--"):
        return labels[-1]
    tokens = [token for token in labels[-1].split("-") if token]
    if not tokens:
        return labels[-1]
    brand = tokens[0]
    for token in tokens[1:]:
        if len(brand) >= 3:
            break
        brand += token
    return brand


def signals(title, preview):
    text = title + " " + preview.text
    terms = {
        match.group().casefold()
        for pattern in (
            blog_classification.GAMBLING,
            blog_classification.GAMBLING_OFFER,
        )
        for match in pattern.finditer(text)
    }
    destinations = sorted(
        domain
        for domain in preview.outbound
        if not moderation_campaigns.shared_host(domain)
    )
    return {
        "terms": terms,
        "domains": destinations,
        "referral": bool(preview.referrals.intersection(destinations)),
        "short": len(preview.text) <= 800,
    }


def classify(evidence, samples, examples, busiest):
    """Count each destination and brand at most once per promotional item."""
    domains, brands = Counter(), Counter()
    for item in samples:
        domains.update(item["domains"])
        brands.update({brand_key(domain) for domain in item["domains"]})
    campaign = evidence["campaign"]
    article = campaign.get("family") == FAMILY
    reasons = []
    for condition, points, reason in [
        (
            article,
            45,
            "Gambling offer with an image, article outline and external destination",
        ),
        (
            True,
            30,
            "Gambling terms, offer wording and an outbound link in the same item or profile",
        ),
        (
            article and campaign["matched"] >= 2,
            20,
            "Repeated promotional article structure and destination",
        ),
        (
            max(brands.values(), default=0) >= 2,
            20,
            "Multiple sampled promotions link to the same estimated brand",
        ),
        (
            any(item["referral"] for item in samples),
            15,
            "Affiliate or referral parameter on a promotion link",
        ),
        (
            busiest >= 20,
            10,
            f"{busiest} posts created on one day, excluding backdated posts",
        ),
        (
            sum(item["short"] for item in samples) >= 2,
            10,
            "Multiple short promotional items",
        ),
    ]:
        if condition:
            reasons.append({"points": points, "reason": reason})
    # Prioritize the verified campaign destination over secondary article links.
    ranked = sorted(
        domains, key=lambda d: (d != campaign.get("domain"), -domains[d], d)
    )
    return {
        "score": sum(reason["points"] for reason in reasons),
        "reasons": reasons,
        "terms": sorted(set().union(*(item["terms"] for item in samples))),
        "destinations": [{"domain": d, "brand": brand_key(d)} for d in ranked[:20]],
        "examples": [
            {key: item[key] for key in ("kind", "id", "title", "excerpt")}
            for item in examples
            if "gambling" in item["categories"]
        ][:5],
    }
