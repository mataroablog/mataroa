"""Superuser review of brand matches saved by scanpromotionalspam."""

import re

from django.conf import settings
from django.contrib import messages
from django.core import signing
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Count, Q, Sum
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from main import brand_review, forms, models
from main import moderation_deletion as deletion
from main import promotional_spam as scanner
from main.views.moderation_campaigns import create_selection
from main.views.moderation_inbox import _canonical_redirect
from main.views.moderation_review import comment_counts

SALT = "moderation-brand-page"
PAGE_SIZE = 100
QUEUES = {
    "pending": Q(dismissed_at=None),
    "priority": Q(dismissed_at=None, priority=brand_review.PRIORITY),
    "suspicious": Q(dismissed_at=None, priority=brand_review.SUSPICIOUS),
    "other": Q(dismissed_at=None, priority=brand_review.OTHER),
    "dismissed": Q(dismissed_at__isnull=False),
}


@never_cache
@require_GET
def index(request):
    if response := _canonical_redirect(request):
        return response
    current = Q(matches__finding__rule_version=scanner.VERSION)
    pending = current & Q(matches__dismissed_at=None)
    brands = models.ModerationBrand.objects.order_by("name").annotate(
        blogs=Count("matches", filter=current),
        posts=Sum("matches__posts", filter=current, default=0),
        priority=Count(
            "matches", filter=pending & Q(matches__priority=brand_review.PRIORITY)
        ),
        pending=Count("matches", filter=pending),
    )
    return render(
        request,
        "main/moderation_brands.html",
        {"brands": brands, "scan": models.PromotionalSpamScan.objects.first()},
    )


@never_cache
@require_http_methods(["GET", "POST"])
@transaction.atomic
def edit(request, brand_id=None):
    if response := _canonical_redirect(request):
        return response
    brand = (
        get_object_or_404(
            models.ModerationBrand.objects.select_for_update(), pk=brand_id
        )
        if brand_id
        else None
    )
    form = forms.ModerationBrandForm(
        request.POST if request.method == "POST" else None, instance=brand
    )
    if request.method == "POST" and form.is_valid():
        if not brand or form.has_changed():
            brand = form.save()
            brand.matches.all().delete()
        return redirect("moderation_brands")
    return render(
        request, "main/moderation_brand_form.html", {"form": form, "brand": brand}
    )


def search(matches, query):
    if not query:
        return matches
    term = query.lower().replace("[.]", ".")
    host = term.removeprefix("https://").removeprefix("http://").split("/")[0]
    suffix = "." + settings.CANONICAL_HOST.split(":")[0]
    if host.endswith(suffix):
        return matches.filter(finding__owner__username=host.removesuffix(suffix))
    if "/" in term:
        term = host.removeprefix("www.")
    if re.fullmatch(r"[+\d(). -]+", term):
        term = re.sub(r"\D", "", term) or term
    return matches.filter(
        Q(finding__owner__username__icontains=term)
        | Q(finding__owner__custom_domain__iexact=term)
        | Q(destinations__value__icontains=term)
    ).distinct()


@never_cache
@require_GET
def detail(request, brand_id):
    if response := _canonical_redirect(request):
        return response
    brand = get_object_or_404(models.ModerationBrand, pk=brand_id, enabled=True)
    queue = request.GET.get("queue", "pending")
    if queue not in QUEUES:
        queue = "pending"
    group = request.GET.get("group", "blog")
    q = request.GET.get("q", "").strip()[:300]
    value = request.GET.get("value", "")[:253]
    matches = search(brand.matches.filter(finding__rule_version=scanner.VERSION), q)
    if value:
        matches = matches.filter(destinations__value=value)
    counts = matches.aggregate(
        **{f"{k}_count": Count("pk", filter=v) for k, v in QUEUES.items()}
    )
    matches = matches.filter(QUEUES[queue])
    if group in ("domain", "phone"):
        rows = (
            models.BrandDestination.objects.filter(match__in=matches, kind=group)
            .values("value")
            .annotate(blogs=Count("match", distinct=True), posts=Sum("posts"))
            .order_by("-blogs", "-posts", "value")
        )
    else:
        group = "blog"
        rows = matches.select_related("finding__owner").order_by(
            "-priority", "-posts", "pk"
        )
    page = Paginator(rows, PAGE_SIZE).get_page(request.GET.get("page"))
    reviewed = {}
    eligible = 0
    if group == "blog":
        comments = comment_counts(
            [row.finding.owner_id for row in page if not row.dismissed_at]
        )
        for row in page:
            owner = row.finding.owner
            row.owner = owner
            row.comments = comments.get(owner.pk, 0)
            if not owner.moderation_protection and not row.dismissed_at:
                eligible += 1
            row.coverage = row.posts * 100 // row.published if row.published else 0
            row.phones = sorted(
                row.evidence["phones"], key=row.evidence["phones"].get, reverse=True
            )
            row.domains = sorted(
                row.evidence["domains"], key=row.evidence["domains"].get, reverse=True
            )
            reviewed[str(row.pk)] = deletion.review_signature(row.finding)
    params = request.GET.copy()
    params.pop("page", None)
    return render(
        request,
        "main/moderation_brand.html",
        {
            "brand": brand,
            "queue": queue,
            "group": group,
            "q": q,
            "value": value,
            "counts": {k: counts[f"{k}_count"] for k in QUEUES},
            "page_obj": page,
            "eligible": eligible,
            "prepare_url": reverse("moderation_brand_action", args=[brand.pk]),
            "batch_size": deletion.PROCESS_BATCH_SIZE,
            # Deleting a page shifts later matches into the current page.
            "following": request.get_full_path(),
            "querystring": params.urlencode(),
            "ticket": signing.dumps(
                [request.user.pk, brand.pk, queue, reviewed], salt=SALT, compress=True
            ),
        },
    )


@never_cache
@require_POST
@transaction.atomic
def action(request, brand_id):
    if response := _canonical_redirect(request):
        return response
    command = request.POST.get("action")
    inline = command == "delete" and "ids" in request.POST
    try:
        reviewer, brand, queue, page = signing.loads(
            request.POST.get("ticket", ""), salt=SALT, max_age=deletion.MAX_AGE
        )
        ids = (
            set(request.POST["ids"].split(","))
            if inline
            else set(request.POST.getlist("selected"))
        )
        if (
            reviewer != request.user.pk
            or brand != brand_id
            or not ids
            or not ids.issubset(page)
        ):
            raise ValueError
    except (signing.BadSignature, ValueError):
        return HttpResponse("Select blogs on a current review page.", status=400)
    if command not in (
        {"restore"} if queue == "dismissed" else {"dismiss", "delist", "delete"}
    ):
        return HttpResponse("Invalid action.", status=400)
    matches = models.BrandMatch.objects.filter(
        QUEUES[queue],
        brand_id=brand_id,
        brand__enabled=True,
        pk__in=ids,
        finding__rule_version=scanner.VERSION,
    )
    # Use the same lock order as the scanner and deletion worker.
    owners = list(
        scanner.owner_queryset(
            "is_staff", "is_superuser", "is_approved", "is_premium", "is_grandfathered"
        )
        .filter(pk__in=matches.values("finding__owner_id"))
        .select_for_update()
    )
    rows = list(
        matches.select_related("finding__owner", "brand").select_for_update(
            of=("self", "finding")
        )
    )
    if (
        len(rows) != len(ids)
        or len(owners) != len(ids)
        or any(
            page[str(row.pk)] != deletion.review_signature(row.finding) for row in rows
        )
    ):
        return HttpResponse("Review changed. Refresh and select again.", status=409)
    if command in ("dismiss", "restore"):
        matches.update(dismissed_at=timezone.now() if command == "dismiss" else None)
    else:
        if any(owner.moderation_protection for owner in owners):
            return HttpResponse("Unselect protected accounts first.", status=409)
        by_owner = {row.finding.owner_id: row for row in rows}
        if command == "delete":
            return create_selection(
                request.user,
                f"Brand review — {rows[0].brand.name}",
                models.PromotionalSpamFinding.objects.filter(owner_id__in=by_owner),
                brand_matches=by_owner,
                reviewed={pk: page[str(row.pk)] for pk, row in by_owner.items()}
                if inline
                else None,
            )
        stats = scanner.metadata(owners)
        if any(
            scanner.source_signature(owner, stats)
            != by_owner[owner.pk].finding.source_signature
            for owner in owners
        ):
            return HttpResponse("Content changed. Review after scanning.", status=409)
        models.User.objects.filter(pk__in=by_owner).update(is_delisted=True)
    verb = {"dismiss": "Dismissed", "restore": "Restored", "delist": "Delisted"}[
        command
    ]
    messages.success(
        request, f"{verb} {len(ids)} {'blog' if len(ids) == 1 else 'blogs'}."
    )
    return redirect("moderation_brand", brand_id=brand_id)
