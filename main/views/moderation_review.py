"""Page-scoped review of saved findings, shared by moderation queues."""

from urllib.parse import urlencode

from django.core import signing
from django.db.models import Case, CharField, Count, F, IntegerField, Q, Value, When
from django.db.models.functions import Cast
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST

from main import (
    blog_classification,
    gallery_campaigns,
    gambling_review,
    leak_review,
    models,
    moderation_bulk,
    moderation_campaigns,
)
from main import moderation_deletion as deletion
from main import promotional_spam as scanner
from main.views import moderation_spam
from main.views.moderation_campaigns import create_selection
from main.views.moderation_inbox import _canonical_redirect

PAGE_SIZES = (100, 250, 500, 1000)
QUEUES = {
    "strong": "Strong campaign",
    "weak": "Weaker matches",
    "other": "Other",
    "dismissed": "Dismissed",
}
TITLES = {
    "leaks": "Suspected leaks",
    "gambling": "Gambling",
    "spam": "Blog classifications",
}
EXCEPTIONS = {"leaks": "exception", "gambling": "gambling_except"}
SORTS = {
    "score": ("Score", None),
    "posts": ("Posts", Cast("evidence__posts", IntegerField())),
    "new": ("Newest accounts", F("owner_id")),
}
SALT = "moderation-review-page-v1"


def findings(kind):
    if kind == "spam":
        return moderation_spam.review_findings()
    qs = models.PromotionalSpamFinding.objects.filter(
        rule_version=scanner.VERSION, groups__kind=kind
    ).annotate(bucket=F("groups__key"))
    if kind == "leaks":
        return qs
    # Each destination and heading outline must qualify independently, before
    # applying the moderator's filters. Dismissals can change this between scans.
    verified = Q(bucket="strong", campaign_strong=True, campaign_coverage=100)
    keys = (
        qs.filter(verified, dismissed_at__isnull=True)
        .exclude(campaign_key="")
        .values("campaign_key")
        .annotate(n=Count("pk"))
        .filter(n__gte=moderation_campaigns.MIN_GROUP_SIZE)
        .values("campaign_key")
    )
    return qs.annotate(
        bucket=Case(
            When(bucket="other", then=Value("other")),
            When(verified, campaign_key__in=keys, then=Value("strong")),
            default=Value("weak"),
            output_field=CharField(),
        )
    )


def campaign_for(kind, evidence):
    campaign = evidence["campaign"]
    if kind == "spam":
        return campaign
    article = campaign.get("family") == gambling_review.FAMILY
    if kind == "gambling":
        return campaign if article else {}
    return {} if article else campaign


def filters(kind, params, keywords):
    return {
        "queue": params.get("queue") if params.get("queue") in QUEUES else "strong",
        "q": params.get("q", "").strip()[:150],
        "domain": params.get("domain", "").strip()[:253],
        "brand": params.get("brand", "").strip().lower()[:253]
        if kind == "gambling"
        else "",
        "keyword": params.get("keyword") if params.get("keyword") in keywords else "",
        "sort": params.get("sort") if params.get("sort") in SORTS else "score",
        "size": next((n for n in PAGE_SIZES if str(n) == params.get("size")), 500),
        "exception": params.get("exception", "")[:253]
        if kind in EXCEPTIONS and params.get("queue") == "weak"
        else "",
    }


def search_findings(qs, kind, values):
    if text := values["q"]:
        search = Q(owner__username__icontains=text) | Q(
            owner__blog_title__icontains=text
        )
        if kind == "spam":
            search |= Q(evidence__examples__icontains=text) | Q(
                evidence__profile_excerpt__icontains=text
            )
        else:
            search |= Q(**{f"evidence__{kind}__examples__icontains": text})
            if kind == "leaks":
                search |= Q(evidence__leaks__filenames__icontains=text)
        qs = qs.filter(search | Q(evidence__campaign__counterexample__icontains=text))
    if values["domain"] or values["brand"]:
        kinds = (
            ("gambling_domain",) if kind == "gambling" else ("domain", "gallery_domain")
        )
        destinations = models.PromotionalSpamGroup.objects.filter(
            kind__in=kinds, key__icontains=values["domain"]
        )
        if brand := values["brand"]:
            # Match both filters on the same link, even on multi-brand blogs.
            domains = destinations.order_by().values_list("key", flat=True).distinct()
            destinations = destinations.filter(
                key__in=[d for d in domains if brand in gambling_review.brand_key(d)]
            )
        qs = qs.filter(pk__in=destinations.values("finding_id"))
    if kind != "spam" and values["keyword"]:
        qs = qs.filter(**{f"evidence__{kind}__terms__contains": [values["keyword"]]})
    return qs


def filtered(qs, kind, values):
    if values["queue"] == "all":
        qs = moderation_spam.all_results(qs, values)
    elif values["queue"] == "dismissed":
        qs = qs.filter(dismissed_at__isnull=False)
    else:
        qs = qs.filter(dismissed_at__isnull=True, bucket=values["queue"])
    if values["exception"]:
        qs = qs.filter(groups__kind=EXCEPTIONS[kind], groups__key=values["exception"])
    rank = SORTS[values["sort"]][1]
    if rank is None:
        rank = (
            F("score")
            if kind == "spam"
            else Cast(f"evidence__{kind}__score", IntegerField())
        )
    return qs.annotate(rank=rank)


def batch(qs, values, params):
    # A position in the ordering survives deletion of the entire previous page.
    backwards = bool(params.get("before"))
    cursor = params.get("before") or params.get("after", "")
    if cursor:
        try:
            rank, pk = map(int, cursor.split(":"))
            if not (0 <= rank < 2**63 and 0 < pk < 2**63):
                raise ValueError
        except ValueError:
            cursor = ""
            backwards = False
        else:
            if backwards:
                qs = qs.filter(Q(rank__gt=rank) | Q(rank=rank, owner_id__gt=pk))
            else:
                qs = qs.filter(Q(rank__lt=rank) | Q(rank=rank, owner_id__lt=pk))
    qs = qs.order_by("-rank", "-owner_id")
    if backwards:
        qs = qs.reverse()
    size = values["size"]
    rows = list(
        qs.select_related("owner").only(
            "owner__username",
            "owner__date_joined",
            "owner__is_staff",
            "owner__is_superuser",
            "owner__is_premium",
            "owner__is_grandfathered",
            "owner__is_approved",
            "evidence",
            "score",
            "campaign_key",
            "campaign_strong",
            "source_signature",
            "rule_version",
            "dismissed_at",
        )[: size + 1]
    )
    more = len(rows) > size
    rows = rows[:size]
    if backwards:
        rows.reverse()

    def link(key, row):
        return "?" + urlencode({**values, key: f"{row.rank}:{row.owner_id}"})

    previous = (
        link("before", rows[0]) if rows and (more if backwards else cursor) else ""
    )
    following = (
        link("after", rows[-1]) if rows and (cursor if backwards else more) else ""
    )
    return rows, previous, following


def comment_counts(owner_ids):
    return dict(
        models.Comment.objects.filter(post__owner_id__in=owner_ids)
        .order_by()
        .values_list("post__owner_id")
        .annotate(n=Count("pk"))
    )


@never_cache
@require_GET
def index(request, kind):
    if response := _canonical_redirect(request):
        return response
    if kind == "gambling" and "term" in request.GET:
        # Preserve bookmarked brand searches from the old overview.
        return redirect(reverse("moderation_gambling_statistics", query=request.GET))
    base = findings(kind)
    keywords = leak_review.TERMS.keys()
    if kind == "gambling":
        keywords = list(
            models.PromotionalSpamGroup.objects.filter(
                kind="gambling_term", finding__rule_version=scanner.VERSION
            )
            .order_by("key")
            .values_list("key", flat=True)
            .distinct()
        )
    values = filters(kind, request.GET, keywords)
    queues = QUEUES
    if kind == "spam":
        queues = moderation_spam.QUEUES
        base = moderation_spam.review_filters(base, values, request.GET)
    queue = values["queue"]
    searched = search_findings(base, kind, values)
    if kind == "spam":
        base = searched
    counts = dict(
        base.filter(dismissed_at__isnull=True)
        .values_list("bucket")
        .annotate(n=Count("pk"))
    )
    counts["dismissed"] = base.filter(dismissed_at__isnull=False).count()
    if kind == "spam":
        counts["all"] = sum(counts.values())
    if not queue or (kind == "gambling" and "queue" not in request.GET):
        queue = values["queue"] = next(
            (
                key
                for key in queues
                if key not in ("dismissed", "all") and counts.get(key)
            ),
            "strong",
        )
    tab_filters = {
        k: v
        for k, v in values.items()
        if k not in ("status", "recommendation", "exception")
    }
    tabs = [
        (
            key,
            label,
            counts.get(key, 0),
            "?" + urlencode({**tab_filters, "queue": key}),
        )
        for key, label in queues.items()
    ]
    exceptions = []
    if queue == "weak":
        exceptions = (
            models.PromotionalSpamGroup.objects.filter(
                kind=EXCEPTIONS[kind],
                finding__in=filtered(searched, kind, {**values, "exception": ""}),
            )
            .values("key")
            .annotate(n=Count("pk"))
            .order_by("-n", "key")[:50]
        )
    qs = filtered(searched, kind, values)
    rows, previous, following = batch(qs, values, request.GET)
    comments = comment_counts([f.owner_id for f in rows])
    reviewed = {}
    for row in rows:
        evidence = row.evidence
        row.review = (
            moderation_spam.review_evidence(row) if kind == "spam" else evidence[kind]
        )
        row.campaign = campaign_for(kind, evidence)
        if kind == "gambling":
            destination = next(
                (
                    d
                    for d in row.review["destinations"]
                    if values["brand"] in d["brand"]
                    and values["domain"].lower() in d["domain"]
                ),
                {},
            )
            row.brand = destination.get("brand")
            row.domain = destination.get("domain")
        else:
            domains = [
                d["domain"]
                for d in row.campaign.get("domains", []) + evidence["domains"]
            ]
            domains.extend(evidence["profile_domains"])
            row.domain = next((d for d in domains if values["domain"].lower() in d), "")
        row.comments = comments.get(row.owner_id, 0)
        if not row.owner.moderation_protection and not row.dismissed_at:
            reviewed[str(row.owner_id)] = deletion.review_signature(row)
    return render(
        request,
        "main/moderation_review.html",
        {
            "kind": kind,
            "title": TITLES[kind],
            "prepare_url": reverse(f"moderation_{kind}_prepare"),
            "batch_size": deletion.PROCESS_BATCH_SIZE,
            "inspect_url": f"moderation_{kind}_inspect",
            "rows": rows,
            "values": values,
            "tabs": tabs,
            "categories": blog_classification.CATEGORIES.items(),
            "recommendations": moderation_campaigns.RECOMMENDATIONS.items(),
            "groups": moderation_spam.related_groups(qs, values)
            if kind == "spam"
            else [],
            "clear_group": "?"
            + urlencode(
                {k: v for k, v in values.items() if k not in ("kind", "group")}
            ),
            "exceptions": exceptions,
            "sizes": PAGE_SIZES,
            "sorts": [(key, option[0]) for key, option in SORTS.items()],
            "keywords": keywords,
            "first": "?" + urlencode(values),
            "previous": previous,
            "following": following,
            "total": qs.count(),
            "scan": models.PromotionalSpamScan.objects.first(),
            "outdated": models.PromotionalSpamFinding.objects.exclude(
                rule_version=scanner.VERSION
            ).count(),
            "preselect": queue == "strong"
            and (
                kind == "spam"
                or counts.get("strong", 0) >= moderation_campaigns.MIN_GROUP_SIZE
            ),
            "ticket": signing.dumps(
                [request.user.pk, queue, reviewed], salt=f"{SALT}:{kind}", compress=True
            ),
            "eligible": len(reviewed),
        },
    )


@never_cache
@require_GET
def inspect(request, kind, user_id):
    if response := _canonical_redirect(request):
        return response
    finding = get_object_or_404(
        findings(kind).select_related("owner"), owner_id=user_id
    )
    return render(
        request,
        "main/moderation_review_inspect.html",
        {
            "finding": finding,
            "kind": kind,
            "review": moderation_spam.review_evidence(finding, detail=True)
            if kind == "spam"
            else finding.evidence[kind],
            "campaign": campaign_for(kind, finding.evidence),
        },
    )


@never_cache
@require_POST
def prepare(request, kind):
    if response := _canonical_redirect(request):
        return response
    try:
        reviewer, queue, page = signing.loads(
            request.POST.get("ticket", ""),
            salt=f"{SALT}:{kind}",
            max_age=deletion.MAX_AGE,
        )
        ids = set(request.POST.get("ids", "").split(","))
        if (
            reviewer != request.user.pk
            or not ids <= page.keys()
            or len(ids) > max(PAGE_SIZES)
        ):
            raise ValueError
    except (signing.BadSignature, ValueError):
        return HttpResponse(
            "Invalid or expired selection. Reload the queue.", status=400
        )
    candidates = (
        findings(kind)
        .filter(
            owner_id__in=ids,
            dismissed_at__isnull=True,
        )
        .exclude(owner__in=moderation_bulk.protected_owners())
    )
    if queue != "all":
        candidates = candidates.filter(bucket=queue)
    key = ""
    if kind == "leaks" and queue == "strong":
        key = gallery_campaigns.KEY
        candidates = candidates.filter(campaign_strong=True, campaign_key=key)
    queues = moderation_spam.QUEUES if kind == "spam" else QUEUES
    return create_selection(
        request.user,
        f"{TITLES[kind]} — {queues[queue]}",
        candidates,
        campaign_key=key,
        reviewed={int(pk): page[pk] for pk in ids},
    )
