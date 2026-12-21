from urllib.parse import urlencode

from django.core import signing
from django.db import transaction
from django.db.models import Case, CharField, Count, Q, Value, When
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST

from main import (
    blog_classification,
    models,
    moderation_bulk,
    moderation_campaigns,
    moderation_deletion,
    promotional_spam,
)
from main.views.moderation_inbox import _canonical_redirect

QUEUES = {
    "strong": "Strong candidates",
    "review": "Needs review",
    "other": "Other",
    "dismissed": "Dismissed",
    "all": "All",
}


def review_findings():
    """Apply the bulk moderation recommendations before any page filters."""
    return models.PromotionalSpamFinding.objects.filter(
        rule_version=promotional_spam.VERSION
    ).annotate(
        bucket=Case(
            When(owner__in=moderation_bulk.protected_owners(), then=Value("other")),
            When(
                moderation_bulk.strong_q(moderation_bulk.strong_keys()),
                then=Value("strong"),
            ),
            When(moderation_bulk.flagged_q(), then=Value("review")),
            default=Value("other"),
            output_field=CharField(),
        )
    )


def classification_filters(qs, values, params):
    """Shared with the existing deletion preview and bookmarked group links."""
    category = params.get("category", "promotional")
    if category != "all" and category not in blog_classification.CATEGORIES:
        category = "promotional"
    values["category"] = category
    if category != "all":
        qs = qs.filter(groups__kind="category", groups__key=category)
    if params.get("kind") in ("domain", "template") and params.get("group"):
        values.update(kind=params["kind"], group=params["group"][:253])
        qs = qs.filter(groups__kind=values["kind"], groups__key=values["group"])
    return qs


def review_filters(qs, values, params):
    qs = classification_filters(qs, values, params)
    values["keyword"] = params.get("keyword", "").strip()[:100]
    if word := values["keyword"]:
        qs = qs.filter(
            Q(evidence__examples__icontains=word)
            | Q(evidence__profile_excerpt__icontains=word)
            | Q(evidence__reasons__icontains=word)
        )
    try:
        minimum = int(params.get("min_score", ""))
    except ValueError:
        minimum = 0
    values["min_score"] = max(0, min(minimum, 100)) or ""
    if values["min_score"]:
        qs = qs.filter(score__gte=values["min_score"])
    if params.get("queue") in QUEUES:
        values["queue"] = params["queue"]
    elif any(
        key in params for key in ("status", "recommendation", "category", "group")
    ):
        values["queue"] = "all"
    else:
        values["queue"] = ""
    if values["queue"] == "all":
        status_filters(values, params)
    return qs


def status_filters(values, params):
    status = params.get("status", "all" if params.get("queue") == "all" else "pending")
    values["status"] = (
        status if status in ("pending", "dismissed", "all") else "pending"
    )
    recommendation = params.get("recommendation")
    values["recommendation"] = (
        recommendation
        if recommendation in moderation_campaigns.RECOMMENDATIONS
        else "all"
    )


def all_results(qs, values):
    if values["status"] != "all":
        qs = qs.filter(dismissed_at__isnull=values["status"] == "pending")
    recommendation = values["recommendation"]
    if recommendation == "protected":
        return qs.filter(owner__in=moderation_bulk.protected_owners())
    if recommendation == "none":
        return qs.filter(bucket="other").exclude(
            owner__in=moderation_bulk.protected_owners()
        )
    if recommendation != "all":
        return qs.filter(bucket=recommendation)
    return qs


def related_groups(qs, values):
    groups = list(
        models.PromotionalSpamGroup.objects.filter(
            finding__in=qs, kind__in=["domain", "template"]
        )
        .values("kind", "key")
        .annotate(blogs=Count("finding", distinct=True))
        .filter(blogs__gte=2)
        .order_by("-blogs", "kind", "key")[:20]
    )
    for group in groups:
        group["url"] = "?" + urlencode(
            {**values, "kind": group["kind"], "group": group["key"]}
        )
    return groups


def review_evidence(finding, *, detail=False):
    evidence = finding.evidence
    review = {
        "score": finding.score,
        "examples": evidence["examples"],
        "categories": {
            blog_classification.CATEGORIES.get(key, key): reason
            for key, reason in evidence["category_reasons"].items()
        },
    }
    if not detail:
        return review
    key = "protected" if finding.owner.moderation_protection else finding.bucket
    review["recommendation"] = moderation_campaigns.RECOMMENDATIONS[
        "none" if key == "other" else key
    ]
    points = evidence.get("reason_points", [])
    domains = dict.fromkeys(evidence["profile_domains"], "Blog settings")
    domains.update(
        {
            d["domain"]: f"{d['count']} of {evidence['sampled']} samples"
            for d in evidence["domains"]
        }
    )
    domains.update(
        {
            d["domain"]: f"{d['count']} archive matches"
            for d in evidence["campaign"].get("domains", [])
        }
    )
    review["domains"] = domains
    review["reasons"] = [
        {"reason": reason, "points": points[i] if i < len(points) else None}
        for i, reason in enumerate(evidence["reasons"])
    ]
    return review


@never_cache
@require_POST
def bulk_preview(request):
    if response := _canonical_redirect(request):
        return response
    filters = {}
    findings = classification_filters(review_findings(), filters, request.POST)
    status_filters(filters, request.POST)
    findings = all_results(findings, filters)
    if request.POST.get("scope") != "matching":
        try:
            ids = {int(value) for value in request.POST.getlist("selected")}
        except ValueError:
            return HttpResponse("Invalid selection.", status=400)
        if len(ids) > moderation_deletion.MAX_BATCH:
            return HttpResponse("Too many selected blogs.", status=400)
        findings = findings.filter(owner_id__in=ids)
    findings = list(
        findings.filter(
            owner__in=models.User.objects.exclude(moderation_deletion.PROTECTED)
        ).order_by("-score", "-pk")[: moderation_deletion.MAX_BATCH]
    )
    if not findings:
        return HttpResponse(
            "No eligible blogs selected. Protected accounts cannot be deleted.",
            status=400,
        )
    by_owner = {f.owner_id: f for f in findings}
    owners = list(promotional_spam.owner_queryset().filter(pk__in=by_owner))
    stats = promotional_spam.metadata(owners)
    counts = moderation_deletion.counts(owners, stats)
    rows = []
    skipped_changed = 0
    totals = dict.fromkeys(("posts", "pages", "images", "comments"), 0)
    for owner in owners:
        finding = by_owner[owner.pk]
        if finding.source_signature != promotional_spam.source_signature(owner, stats):
            skipped_changed += 1
            continue
        rows.append(
            {
                "owner": owner,
                "counts": counts[owner.pk],
                "ticket": moderation_deletion.ticket(
                    request.user, owner, finding, counts[owner.pk]
                ),
            }
        )
        for key in totals:
            totals[key] += counts[owner.pk][key]
    return render(
        request,
        "main/moderation_bulk_delete.html",
        {
            "rows": rows,
            "skipped_changed": skipped_changed,
            "totals": totals,
            "max_batch": moderation_deletion.MAX_BATCH,
            "category_label": blog_classification.CATEGORIES.get(
                filters["category"], "All categories"
            ),
        },
        status=200 if rows else 409,
    )


@never_cache
@require_POST
def bulk_delete(request):
    if response := _canonical_redirect(request):
        return response
    try:
        selection = signing.loads(
            request.POST.get("ticket", ""),
            salt=moderation_deletion.SALT,
            max_age=moderation_deletion.MAX_AGE,
        )
    except signing.BadSignature:
        return JsonResponse(
            {"ok": False, "error": "Selection expired or invalid. Review again."},
            status=400,
        )
    if (
        selection["reviewer"] != request.user.pk
        or selection["version"] != promotional_spam.VERSION
    ):
        return JsonResponse(
            {
                "ok": False,
                "error": "Selection belongs to a different reviewer or rule version.",
            },
            status=409,
        )
    result = moderation_deletion.delete_snapshot(selection)
    return JsonResponse(result, status=200 if result["ok"] else 409)


@never_cache
@require_POST
def dismiss(request, user_id):
    if response := _canonical_redirect(request):
        return response
    with transaction.atomic():
        finding = get_object_or_404(
            models.PromotionalSpamFinding.objects.select_for_update(), owner_id=user_id
        )
        if request.POST.get("revision") != finding.source_signature:
            return HttpResponse(
                "This finding changed since you opened it. Reload the queue before reviewing it.",
                status=409,
            )
        if request.POST.get("action") == "restore":
            finding.dismissed_at = None
            finding.dismissed_baseline = {}
        else:
            finding.dismissed_at = timezone.now()
            finding.dismissed_baseline = promotional_spam.baseline(
                finding.score, finding.evidence
            )
        finding.save(update_fields=["dismissed_at", "dismissed_baseline"])
    if request.POST.get("queue") in ("leaks", "gambling", "spam"):
        return JsonResponse({"dismissed": finding.dismissed_at is not None})
    return redirect(
        reverse("moderation_spam") + "?" + request.POST.get("return_query", "")[:2000]
    )
