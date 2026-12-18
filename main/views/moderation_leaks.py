"""Page-scoped review of saved findings, including mixed gallery archives."""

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
SORTS = {
    "score": ("Score", Cast("evidence__leaks__score", IntegerField())),
    "posts": ("Posts", Cast("evidence__posts", IntegerField())),
    "new": ("Newest accounts", F("owner_id")),
}
SALT = "moderation-leak-page-v1"


def findings():
    return models.PromotionalSpamFinding.objects.filter(
        rule_version=scanner.VERSION, groups__kind="leaks"
    )


def filters(params):
    return {
        "queue": params.get("queue") if params.get("queue") in QUEUES else "strong",
        "q": params.get("q", "").strip()[:150],
        "domain": params.get("domain", "").strip()[:253],
        "keyword": params.get("keyword")
        if params.get("keyword") in leak_review.TERMS
        else "",
        "sort": params.get("sort") if params.get("sort") in SORTS else "score",
        "size": next((n for n in PAGE_SIZES if str(n) == params.get("size")), 500),
        "exception": params.get("exception", "")[:253]
        if params.get("queue") == "weak"
        else "",
    }


def filtered(values):
    qs = findings()
    if values["queue"] == "dismissed":
        qs = qs.filter(dismissed_at__isnull=False)
    else:
        qs = qs.filter(
            dismissed_at__isnull=True, evidence__leaks__queue=values["queue"]
        )
    if text := values["q"]:
        qs = qs.filter(
            Q(owner__username__icontains=text)
            | Q(owner__blog_title__icontains=text)
            | Q(evidence__leaks__examples__icontains=text)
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
        qs = qs.filter(evidence__leaks__terms__contains=[values["keyword"]])
    if values["exception"]:
        qs = qs.filter(groups__kind="exception", groups__key=values["exception"])
    return qs.annotate(rank=SORTS[values["sort"]][1])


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
def index(request):
    if response := _canonical_redirect(request):
        return response
    values = filters(request.GET)
    queue = values["queue"]
    counts = dict(
        findings()
        .filter(dismissed_at__isnull=True)
        .values_list("groups__key")
        .annotate(n=Count("pk"))
    )
    counts["dismissed"] = findings().filter(dismissed_at__isnull=False).count()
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
                kind="exception", finding__in=filtered({**values, "exception": ""})
            )
            .values("key")
            .annotate(n=Count("pk"))
            .order_by("-n", "key")[:50]
        )
    qs = filtered(values)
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
        row.review = evidence["leaks"]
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
        "main/moderation_leaks.html",
        {
            "rows": rows,
            "values": values,
            "tabs": tabs,
            "exceptions": exceptions,
            "sizes": PAGE_SIZES,
            "sorts": [(key, option[0]) for key, option in SORTS.items()],
            "keywords": leak_review.TERMS.keys(),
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
                [request.user.pk, queue, reviewed], salt=SALT, compress=True
            ),
            "eligible": len(reviewed),
        },
    )


@never_cache
@require_GET
def inspect(request, user_id):
    if response := _canonical_redirect(request):
        return response
    finding = get_object_or_404(findings().select_related("owner"), owner_id=user_id)
    return render(
        request,
        "main/moderation_leaks_inspect.html",
        {
            "finding": finding,
            "review": finding.evidence["leaks"],
            "campaign": finding.evidence["campaign"],
        },
    )


@never_cache
@require_POST
def prepare(request):
    if response := _canonical_redirect(request):
        return response
    try:
        reviewer, queue, page = signing.loads(
            request.POST.get("ticket", ""), salt=SALT, max_age=deletion.MAX_AGE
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
        findings()
        .filter(
            owner_id__in=ids,
            dismissed_at__isnull=True,
            evidence__leaks__queue=queue,
        )
        .exclude(owner__in=moderation_bulk.protected_owners())
    )
    key = ""
    if queue == "strong":
        key = gallery_campaigns.KEY
        candidates = candidates.filter(campaign_strong=True, campaign_key=key)
    return create_selection(
        request.user,
        f"Suspected leaks — {QUEUES[queue]}",
        candidates,
        campaign_key=key,
        reviewed={int(pk): page[pk] for pk in ids},
    )
