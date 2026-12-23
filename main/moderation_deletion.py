"""Explicit, signed deletion selections. Account protection is checked at execution."""

import logging

from django.core import signing
from django.db import DatabaseError, IntegrityError, transaction
from django.db.models import Count, Max, Q

from main import models, promotional_spam

logger = logging.getLogger(__name__)

PROTECTED = (
    Q(is_premium=True)
    | Q(is_grandfathered=True)
    | Q(is_approved=True)
    | Q(is_staff=True)
    | Q(is_superuser=True)
)
SALT = "moderation-bulk-delete-v1"
MAX_BATCH = 1000
PROCESS_BATCH_SIZE = 100
MAX_AGE = 3600


def counts(owners, stats):
    ids = [owner.pk for owner in owners]
    comments = {
        row["post__owner_id"]: row
        for row in models.Comment.objects.filter(post__owner_id__in=ids)
        .order_by()
        .values("post__owner_id")
        .annotate(count=Count("pk"), last=Max("pk"))
    }
    return {
        owner.pk: {
            "posts": stats["post"].get(owner.pk, {}).get("count", 0),
            "pages": stats["page"].get(owner.pk, {}).get("count", 0),
            "images": stats["image"].get(owner.pk, {}).get("count", 0),
            "comments": comments.get(owner.pk, {}).get("count", 0),
            "last_image": stats["image"].get(owner.pk, {}).get("last_id"),
            "last_comment": comments.get(owner.pk, {}).get("last"),
        }
        for owner in owners
    }


def snapshot(user, owner, finding, totals):
    return {
        "reviewer": user.pk,
        "owner": owner.pk,
        "source": finding.source_signature,
        "version": promotional_spam.VERSION,
        "review": review_signature(finding),
        "counts": totals,
    }


def ticket(user, owner, finding, totals):
    return signing.dumps(
        snapshot(user, owner, finding, totals), salt=SALT, compress=True
    )


def review_signature(finding):
    return promotional_spam.digest(
        [
            finding.source_signature,
            finding.rule_version,
            finding.dismissed_at,
            finding.evidence.get("category_reasons", {}),
            finding.evidence.get("campaign", {}),
            finding.evidence.get("leaks", {}),
            finding.evidence.get("gambling", {}),
            finding.campaign_key,
            finding.campaign_strong,
        ]
    )


def delete_snapshot(selection, campaign_key=""):
    """Single signed tickets use the same checks as saved selections."""
    return delete_snapshots([selection], campaign_key)[selection["owner"]]


def _lock_content(owner_ids):
    # An owner lock alone doesn't block edits to existing posts or pages.
    # Lock in a stable order before computing the counts and edit timestamps.
    for model, field in (
        (models.Post, "owner_id"),
        (models.Page, "owner_id"),
        (models.Image, "owner_id"),
        (models.Comment, "post__owner_id"),
    ):
        list(
            model.objects.filter(**{f"{field}__in": owner_ids})
            .select_for_update(of=("self",))
            .order_by("pk")
            .values_list("pk", flat=True)
        )


@transaction.atomic
def delete_snapshots(snapshots, campaign_key=""):
    """Recheck the frozen accounts together and return an outcome per owner ID."""
    targets = {row["owner"]: row for row in snapshots}
    if len(targets) != len(snapshots) or len(targets) > PROCESS_BATCH_SIZE:
        raise ValueError("Invalid deletion batch")
    owners = {
        owner.pk: owner
        for owner in promotional_spam.owner_queryset(
            "is_premium", "is_grandfathered", "is_approved", "is_staff", "is_superuser"
        )
        .filter(pk__in=targets)
        .select_for_update()
    }
    findings = {
        finding.owner_id: finding
        for finding in models.PromotionalSpamFinding.objects.filter(owner_id__in=owners)
        .order_by("owner_id")
        .select_for_update()
    }
    brand_ids = [row["brand_match"] for row in snapshots if "brand_match" in row]
    current_matches = dict(
        models.BrandMatch.objects.filter(
            pk__in=brand_ids, dismissed_at=None, brand__enabled=True
        )
        .select_for_update(of=("self",))
        .values_list("pk", "finding_id")
    )
    outcomes = {}
    candidates = {}
    for pk, row in targets.items():
        owner = owners.get(pk)
        finding = findings.get(pk)
        if row["version"] != promotional_spam.VERSION:
            outcomes[pk] = {
                "ok": False,
                "error": "Classification rules changed. Review again.",
            }
        elif not owner:
            outcomes[pk] = {"ok": True, "already_deleted": True}
        elif owner.moderation_protection:
            outcomes[pk] = {
                "ok": False,
                "error": "Protected account: " + owner.moderation_protection,
            }
        elif (
            not finding
            or review_signature(finding) != row["review"]
            or (
                "brand_match" in row
                and current_matches.get(row["brand_match"]) != finding.pk
            )
            or (
                campaign_key
                and (
                    finding.campaign_key != campaign_key
                    or not finding.campaign_strong
                    or finding.dismissed_at
                )
            )
        ):
            outcomes[pk] = {
                "ok": False,
                "error": "Classification changed. Review again.",
            }
        else:
            candidates[pk] = owner
    if not candidates:
        return outcomes

    _lock_content(candidates)
    stats = promotional_spam.metadata(candidates.values())
    totals = counts(candidates.values(), stats)
    eligible = []
    for pk, owner in candidates.items():
        if (
            promotional_spam.source_signature(owner, stats) != targets[pk]["source"]
            or totals[pk] != targets[pk]["counts"]
        ):
            outcomes[pk] = {
                "ok": False,
                "error": "Content changed. Review again after scanning.",
            }
        else:
            eligible.append(pk)
    if not eligible:
        return outcomes

    outcomes.update(_delete_eligible(eligible, owners))
    return outcomes


def _delete_eligible(eligible, owners):
    # Roll back all cascades before retrying individual owners. Locks acquired
    # before this savepoint stay held through the fallback and progress update.
    try:
        with transaction.atomic():
            models.User.objects.filter(pk__in=eligible).delete()
    except DatabaseError:
        logger.warning("Batch deletion failed, retrying individually", exc_info=True)
        outcomes = {}
        for pk in eligible:
            try:
                with transaction.atomic():
                    owners[pk].delete()
            except IntegrityError:
                logger.exception("Could not delete account %s", pk)
                outcomes[pk] = {
                    "ok": False,
                    "error": "Database constraint blocked deletion. Review again.",
                }
            else:
                outcomes[pk] = {"ok": True}
        return outcomes
    return {pk: {"ok": True} for pk in eligible}
