"""Page-scoped review of saved findings, shared by moderation queues."""

from urllib.parse import urlencode

from django.core import signing
from django.db.models import Count, F, IntegerField, Q
from django.db.models.functions import Cast
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST

from main import (
    gallery_campaigns,
    leak_review,
    models,
    moderation_bulk,
    moderation_campaigns,
)
from main import moderation_deletion as deletion
from main import promotional_spam as scanner
from main.views.moderation_campaigns import create_selection
from main.views.moderation_inbox import _canonical_redirect

PAGE_SIZES = (100, 250, 500, 1000)
QUEUES = {
    "strong": "Strong campaign",
    "weak": "Weaker matches",
    "other": "Other",
    "dismissed": "Dismissed",
}
TITLES = {"leaks": "Suspected leaks"}
KEYWORDS = {"leaks": leak_review.TERMS.keys()}
SORTS = {
    "score": ("Score", None),
    "posts": ("Posts", Cast("evidence__posts", IntegerField())),
    "new": ("Newest accounts", F("owner_id")),
}
SALT = "moderation-review-page-v1"


def findings(kind):
    return models.PromotionalSpamFinding.objects.filter(
        rule_version=scanner.VERSION, groups__kind=kind
    ).annotate(bucket=F("groups__key"))


def filters(kind, params):
    return {
        "queue": params.get("queue") if params.get("queue") in QUEUES else "strong",
        "q": params.get("q", "").strip()[:150],
        "domain": params.get("domain", "").strip()[:253],
        "keyword": params.get("keyword")
        if params.get("keyword") in KEYWORDS[kind]
        else "",
        "sort": params.get("sort") if params.get("sort") in SORTS else "score",
        "size": next((n for n in PAGE_SIZES if str(n) == params.get("size")), 500),
        "exception": params.get("exception", "")[:253]
        if params.get("queue") == "weak"
        else "",
    }


def filtered(qs, kind, values):
    if values["queue"] == "dismissed":
        qs = qs.filter(dismissed_at__isnull=False)
    else:
        qs = qs.filter(dismissed_at__isnull=True, bucket=values["queue"])
    if text := values["q"]:
        qs = qs.filter(
            Q(owner__username__icontains=text)
            | Q(owner__blog_title__icontains=text)
            | Q(**{f"evidence__{kind}__examples__icontains": text})
            | Q(evidence__leaks__filenames__icontains=text)
            | Q(evidence__campaign__counterexample__icontains=text)
        )
    if domain := values["domain"]:
        qs = qs.filter(
            pk__in=models.PromotionalSpamGroup.objects.filter(
                kind__in=("domain", "gallery_domain"), key__icontains=domain
            ).values("finding_id")
        )
    if values["keyword"]:
        qs = qs.filter(**{f"evidence__{kind}__terms__contains": [values["keyword"]]})
    if values["exception"]:
        qs = qs.filter(groups__kind="exception", groups__key=values["exception"])
    rank = SORTS[values["sort"]][1]
    if rank is None:
        rank = Cast(f"evidence__{kind}__score", IntegerField())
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


@never_cache
@require_GET
def index(request, kind):
    if response := _canonical_redirect(request):
        return response
    base = findings(kind)
    values = filters(kind, request.GET)
    queue = values["queue"]
    counts = dict(
        base.filter(dismissed_at__isnull=True)
        .values_list("bucket")
        .annotate(n=Count("pk"))
    )
    counts["dismissed"] = base.filter(dismissed_at__isnull=False).count()
    tabs = [
        (
            key,
            label,
            counts.get(key, 0),
            "?" + urlencode({**values, "queue": key, "exception": ""}),
        )
        for key, label in QUEUES.items()
    ]
    exceptions = []
    if queue == "weak":
        exceptions = (
            models.PromotionalSpamGroup.objects.filter(
                kind="exception",
                finding__in=filtered(base, kind, {**values, "exception": ""}),
            )
            .values("key")
            .annotate(n=Count("pk"))
            .order_by("-n", "key")[:50]
        )
    qs = filtered(base, kind, values)
    rows, previous, following = batch(qs, values, request.GET)
    comments = dict(
        models.Comment.objects.filter(post__owner_id__in=[f.owner_id for f in rows])
        .order_by()
        .values_list("post__owner_id")
        .annotate(n=Count("pk"))
    )
    reviewed = {}
    for row in rows:
        evidence = row.evidence
        row.review = evidence[kind]
        row.campaign = evidence["campaign"]
        domains = row.campaign.get("domains") or evidence["domains"]
        row.domain = (
            domains[0]["domain"]
            if domains
            else next(iter(evidence["profile_domains"]), "")
        )
        row.comments = comments.get(row.owner_id, 0)
        if not row.owner.moderation_protection and not row.dismissed_at:
            reviewed[str(row.owner_id)] = deletion.review_signature(row)
    return render(
        request,
        "main/moderation_review.html",
        {
            "kind": kind,
            "title": TITLES[kind],
            "prepare_url": f"moderation_{kind}_prepare",
            "inspect_url": f"moderation_{kind}_inspect",
            "rows": rows,
            "values": values,
            "tabs": tabs,
            "exceptions": exceptions,
            "sizes": PAGE_SIZES,
            "sorts": [(key, option[0]) for key, option in SORTS.items()],
            "keywords": KEYWORDS[kind],
            "previous": previous,
            "following": following,
            "total": qs.count(),
            "scan": models.PromotionalSpamScan.objects.first(),
            "outdated": models.PromotionalSpamFinding.objects.exclude(
                rule_version=scanner.VERSION
            ).count(),
            "preselect": queue == "strong"
            and counts.get("strong", 0) >= moderation_campaigns.MIN_GROUP_SIZE,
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
            "review": finding.evidence[kind],
            "campaign": finding.evidence["campaign"],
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
            bucket=queue,
        )
        .exclude(owner__in=moderation_bulk.protected_owners())
    )
    key = ""
    if queue == "strong":
        key = gallery_campaigns.KEY
        candidates = candidates.filter(campaign_strong=True, campaign_key=key)
    return create_selection(
        request.user,
        f"{TITLES[kind]} — {QUEUES[queue]}",
        candidates,
        campaign_key=key,
        reviewed={int(pk): page[pk] for pk in ids},
    )
