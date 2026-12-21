from datetime import timedelta
from unittest.mock import patch

from django.db import DatabaseError, IntegrityError, connection
from django.db.models import QuerySet
from django.test import Client, TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from main import models, moderation_deletion
from main import promotional_spam as scanner
from main.tests.test_promotional_spam import scan

GALLERY = """[View Full Gallery](https://offers.example/gallery)

> Curated gallery | 3 images

[![Preview one](https://images.example/one.jpg)](https://offers.example/gallery)

[![Preview two](https://images.example/two.jpg)](https://offers.example/gallery)

Free porn videos.
"""
GAMBLING = """Casino sign up bonus and real money offers. [Visit](https://casino.example/offer)

![Preview](https://images.example/photo.jpg)

## Offers
Details
## Games
Details
## Register
Details
"""


def posts(owner, bodies):
    return models.Post.objects.bulk_create(
        [
            models.Post(owner=owner, title=f"Sample {i}", slug=f"sample-{i}", body=body)
            for i, body in enumerate(bodies)
        ]
    )


class CampaignRuleTest(TestCase):
    def test_campaign_needs_category_layout_and_shared_destination(self):
        cases = [
            ("gallery", [GALLERY] * 3, True, "explicit-gallery"),
            ("one-gallery", [GALLERY], False, "explicit-gallery"),
            (
                "mixed",
                [GALLERY] * 2 + ["My travel diary"] * 8,
                False,
                "explicit-gallery",
            ),
            (
                "photos",
                [GALLERY.replace("Free porn videos.", "My wildlife photographs.")] * 3,
                False,
                "",
            ),
            (
                "discussion",
                [GALLERY + "Research study about porn addiction."] * 3,
                False,
                "",
            ),
            (
                "plain-links",
                ["Free porn videos. View Full Gallery https://offers.example/"] * 3,
                False,
                "",
            ),
            ("gambling", [GAMBLING], True, "gambling-article"),
            (
                "gambling-reference",
                ["Casino history. https://casino.example/"],
                False,
                "",
            ),
            ("social-host", [GAMBLING.replace("casino.example", "t.me")], False, ""),
        ]
        cases.append(
            (
                "reference-host",
                [GAMBLING.replace("casino.example", "ru.wikipedia.org")],
                False,
                "",
            )
        )
        owners = []
        for name, bodies, strong, family in cases:
            owner = models.User.objects.create(username=name)
            posts(owner, bodies)
            owners.append((owner, strong, family))
        scan()
        for owner, strong, family in owners:
            with self.subTest(owner=owner.username):
                finding = models.PromotionalSpamFinding.objects.get(owner=owner)
                self.assertEqual(finding.campaign_strong, strong)
                self.assertEqual(finding.evidence["campaign"].get("family", ""), family)
        photos = models.PromotionalSpamFinding.objects.get(owner__username="photos")
        self.assertEqual(photos.score, 0)

    def test_changed_content_removes_campaign_membership(self):
        owner = models.User.objects.create(username="gallery")
        posts(owner, [GALLERY] * 3)
        scan()
        self.assertTrue(
            models.PromotionalSpamFinding.objects.get(owner=owner).campaign_key
        )
        models.Post.objects.filter(owner=owner).update(body="Ordinary personal notes")
        scan()
        finding = models.PromotionalSpamFinding.objects.get(owner=owner)
        self.assertEqual(finding.campaign_key, "")
        self.assertFalse(finding.campaign_strong)


class CampaignSelectionTest(TestCase):
    def setUp(self):
        self.admin = models.User.objects.create(
            username="moderator", is_staff=True, is_superuser=True
        )
        self.owners = [
            models.User.objects.create(username=f"campaign-{i}") for i in range(3)
        ]
        for owner in self.owners:
            posts(owner, [GALLERY] * 3)
        scan()
        self.finding = models.PromotionalSpamFinding.objects.get(owner=self.owners[0])
        self.key = self.finding.campaign_key
        self.client.force_login(self.admin)
        self.url = reverse("moderation_campaign", args=[self.key])
        self.prepare_url = reverse("moderation_campaign_prepare", args=[self.key])

    def prepare(self):
        response = self.client.post(self.prepare_url)
        self.assertEqual(response.status_code, 302)
        selection = models.ModerationDeletionSelection.objects.latest("created_at")
        return selection, reverse("moderation_campaign_action", args=[selection.pk])

    def confirm(self, url):
        response = self.client.post(url, {"action": "confirm", "acknowledge": "yes"})
        self.assertEqual(response.status_code, 200)

    def test_recommendations_partition_inventory_and_filter_queue(self):
        from main.moderation_campaigns import recommendation_sets

        weak = models.User.objects.create(username="weak-gallery")
        posts(weak, [GALLERY])
        ordinary = models.User.objects.create(username="ordinary")
        posts(ordinary, ["Notes about gardening"])
        scan()
        models.User.objects.filter(pk=self.owners[0].pk).update(is_premium=True)
        groups = {
            key: set(qs.values_list("owner_id", flat=True))
            for key, qs in recommendation_sets().items()
        }
        self.assertEqual(groups["strong"], {u.pk for u in self.owners[1:]})
        self.assertEqual(groups["review"], {weak.pk})
        self.assertEqual(groups["none"], {ordinary.pk})
        self.assertEqual(groups["protected"], {self.admin.pk, self.owners[0].pk})
        for key, owners in groups.items():
            response = self.client.get(
                reverse("moderation_spam"),
                {"category": "all", "status": "all", "recommendation": key},
            )
            self.assertEqual({f.owner_id for f in response.context["rows"]}, owners)

    def test_review_examples_and_preview_never_delete(self):
        response = self.client.get(reverse("moderation_campaigns"))
        self.assertContains(response, "3 strong candidates eligible for deletion")
        response = self.client.get(self.url)
        self.assertEqual(response.context["eligible"], 3)
        self.assertEqual(
            set(response.context["examples"]),
            {"Representative", "Random", "Weakest matches"},
        )
        selection, action = self.prepare()
        self.assertEqual(selection.totals["blogs"], 3)
        self.assertEqual(selection.totals["posts"], 9)
        self.assertEqual(selection.items.count(), 3)
        self.assertFalse(selection.confirmed_at)
        self.assertEqual(models.Post.objects.count(), 9)
        self.assertEqual(
            self.client.post(action, {"action": "process"}).status_code, 400
        )
        self.assertEqual(
            self.client.post(action, {"action": "confirm"}).status_code, 400
        )
        self.assertEqual(
            models.User.objects.filter(pk__in=[u.pk for u in self.owners]).count(), 3
        )

    def extend_campaign(self, count):
        for i in range(count):
            owner = models.User.objects.create(username=f"additional-{i}")
            self.owners.append(owner)
            posts(owner, [GALLERY] * 3)
        scan()

    def test_process_100_at_a_time_and_resume_only_frozen_members(self):
        self.extend_campaign(99)
        selection, action = self.prepare()
        later = models.User.objects.create(username="later")
        posts(later, [GALLERY] * 3)
        scan()
        self.confirm(action)
        self.assertEqual(models.Post.objects.count(), 309)
        with CaptureQueriesContext(connection) as queries:
            result = self.client.post(
                action, {"action": "process", "limit": 1000}
            ).json()
        # No per-owner lookups, deletes or progress writes.
        self.assertLess(len(queries), 100)
        self.assertEqual(result["deleted"], 100)
        self.assertEqual(result["remaining"], 2)
        self.assertFalse(result["finished"])
        page = self.client.get(
            reverse("moderation_campaign_selection", args=[selection.pk])
        )
        self.assertContains(page, "Resume deletion")
        self.assertContains(page, "Pause after this batch")
        self.assertEqual(page.context["progress"]["remaining"], 2)
        models.User.objects.filter(pk=self.owners[-1].pk).update(is_approved=True)
        result = self.client.post(action, {"action": "process"}).json()
        self.assertTrue(result["finished"])
        self.assertEqual(result["deleted"], 101)
        self.assertEqual(result["skipped"], 1)
        self.assertEqual(result["remaining"], 0)
        self.assertEqual(selection.items.filter(status="deleted").count(), 101)
        self.assertTrue(models.User.objects.filter(pk=later.pk).exists())
        self.assertTrue(models.User.objects.filter(pk=self.owners[-1].pk).exists())
        self.assertEqual(models.Post.objects.count(), 6)
        retry = self.client.post(action, {"action": "process"}).json()
        self.assertEqual(retry, {**result, "last": None})

    def test_weak_and_protected_matches_excluded_from_selection(self):
        weak = models.User.objects.create(username="mixed")
        posts(weak, [GALLERY] * 2 + ["Personal diary"] * 5)
        for field in (
            "is_premium",
            "is_grandfathered",
            "is_approved",
            "is_staff",
            "is_superuser",
        ):
            owner = models.User.objects.create(username=field, **{field: True})
            posts(owner, [GALLERY] * 3)
        scan()
        selection, _ = self.prepare()
        self.assertEqual(
            set(selection.items.values_list("owner_id_snapshot", flat=True)),
            {u.pk for u in self.owners},
        )
        response = self.client.get(self.url)
        self.assertEqual(response.context["weak"], 1)
        self.assertEqual(response.context["protected"], 5)

    def test_new_protection_is_rechecked_immediately_before_deletion(self):
        fields = (
            "is_premium",
            "is_grandfathered",
            "is_approved",
            "is_staff",
            "is_superuser",
        )
        self.extend_campaign(3)
        selection, action = self.prepare()
        self.confirm(action)
        for owner, field in zip(self.owners[:-1], fields, strict=True):
            models.User.objects.filter(pk=owner.pk).update(**{field: True})
        result = self.client.post(action, {"action": "process"}).json()
        self.assertEqual((result["skipped"], result["deleted"]), (5, 1))
        self.assertEqual(
            selection.items.filter(
                status="skipped", result__contains="Protected"
            ).count(),
            5,
        )
        self.assertEqual(
            set(
                models.User.objects.exclude(pk=self.admin.pk).values_list(
                    "pk", flat=True
                )
            ),
            {u.pk for u in self.owners[:-1]},
        )

    def test_changed_missing_and_unchanged_accounts_in_one_batch(self):
        self.extend_campaign(5)
        selection, action = self.prepare()
        self.confirm(action)
        edited, dismissed, weak, moved, commented, uploaded, missing, eligible = (
            self.owners
        )
        post = models.Post.objects.filter(owner=edited).first()
        post.body += " New content"
        post.save()
        models.PromotionalSpamFinding.objects.filter(owner=dismissed).update(
            dismissed_at=timezone.now()
        )
        models.PromotionalSpamFinding.objects.filter(owner=weak).update(
            campaign_strong=False
        )
        models.PromotionalSpamFinding.objects.filter(owner=moved).update(
            campaign_key="different"
        )
        models.Comment.objects.create(
            post=models.Post.objects.filter(owner=commented).first(), body="New comment"
        )
        models.Image.objects.create(
            owner=uploaded, name="photo", slug="photo", data=b"x"
        )
        missing_id = missing.pk
        missing.delete()
        result = self.client.post(action, {"action": "process"}).json()
        self.assertEqual((result["deleted"], result["skipped"]), (1, 7))
        self.assertEqual(
            selection.items.get(owner_id_snapshot=missing_id).result, "Already deleted"
        )
        self.assertEqual(
            selection.items.get(status="deleted").owner_id_snapshot, eligible.pk
        )
        self.assertEqual(
            set(
                models.User.objects.exclude(pk=self.admin.pk).values_list(
                    "pk", flat=True
                )
            ),
            {u.pk for u in self.owners[:6]},
        )

    def test_mismatched_snapshot_rejects_entire_batch(self):
        selection, action = self.prepare()
        self.confirm(action)
        item = selection.items.first()
        item.snapshot["owner"] = self.admin.pk
        item.save()
        self.assertEqual(
            self.client.post(action, {"action": "process"}).status_code, 409
        )
        self.assertEqual(selection.items.filter(status="pending").count(), 3)
        self.assertEqual(models.Post.objects.count(), 9)

    def test_cancel_between_batches(self):
        selection, action = self.prepare()
        self.confirm(action)
        with patch.object(moderation_deletion, "PROCESS_BATCH_SIZE", 2):
            self.client.post(action, {"action": "process"})
        result = self.client.post(action, {"action": "cancel"}).json()
        self.assertTrue(result["cancelled"])
        self.assertEqual(result["remaining"], 1)
        self.assertEqual(
            self.client.post(action, {"action": "process"}).status_code, 409
        )
        self.assertEqual(selection.items.filter(status="pending").count(), 1)
        self.assertEqual(models.Post.objects.count(), 3)

    def test_cancel_and_expiration_prevent_further_deletion(self):
        selection, action = self.prepare()
        models.ModerationDeletionSelection.objects.filter(pk=selection.pk).update(
            created_at=timezone.now() - timedelta(hours=2)
        )
        self.assertEqual(
            self.client.post(
                action, {"action": "confirm", "acknowledge": "yes"}
            ).status_code,
            409,
        )
        selection, action = self.prepare()
        self.confirm(action)
        models.ModerationDeletionSelection.objects.filter(pk=selection.pk).update(
            confirmed_at=timezone.now() - timedelta(hours=25)
        )
        self.assertEqual(
            self.client.post(action, {"action": "process"}).status_code, 409
        )
        selection, action = self.prepare()
        self.confirm(action)
        self.assertEqual(
            self.client.post(action, {"action": "cancel"}).status_code, 200
        )
        self.assertEqual(
            self.client.post(action, {"action": "process"}).status_code, 409
        )
        self.assertEqual(models.Post.objects.count(), 9)

    def test_rule_changes_invalidate_selection(self):
        selection, action = self.prepare()
        self.confirm(action)
        with patch.object(scanner, "VERSION", scanner.VERSION + 1):
            self.assertEqual(
                self.client.post(action, {"action": "process"}).status_code, 409
            )
        self.assertEqual(models.Post.objects.count(), 9)

    def test_bulk_failure_rolls_back_before_individual_retry(self):
        selection, action = self.prepare()
        self.confirm(action)
        blocked_id = self.owners[1].pk
        original_bulk = QuerySet.delete
        original_single = models.User.delete

        def fail_bulk(qs):
            original_bulk(qs)
            raise DatabaseError("failure after cascade")

        def fail_one(owner):
            blocked = owner.pk == blocked_id
            original_single(owner)
            if blocked:
                raise IntegrityError("blocked")

        with (
            patch.object(QuerySet, "delete", fail_bulk),
            patch.object(models.User, "delete", fail_one),
            self.assertLogs("main.moderation_deletion", level="WARNING"),
        ):
            result = self.client.post(action, {"action": "process"}).json()
        self.assertEqual((result["deleted"], result["skipped"]), (2, 1))
        self.assertEqual(
            selection.items.get(status="skipped").owner_id_snapshot, blocked_id
        )
        self.assertEqual(models.Post.objects.filter(owner_id=blocked_id).count(), 3)
        self.assertEqual(models.Post.objects.count(), 3)

    def test_fallback_database_failure_leaves_whole_batch_pending(self):
        selection, action = self.prepare()
        self.confirm(action)
        original = models.User.delete

        def fail_second(owner):
            if owner.pk == self.owners[1].pk:
                raise DatabaseError("database unavailable")
            return original(owner)

        with (
            patch.object(QuerySet, "delete", side_effect=DatabaseError("batch failed")),
            patch.object(models.User, "delete", fail_second),
            self.assertLogs("main.moderation_deletion", level="WARNING"),
            self.assertRaises(DatabaseError),
        ):
            self.client.post(action, {"action": "process"})
        selection.refresh_from_db()
        self.assertEqual((selection.deleted, selection.skipped), (0, 0))
        self.assertEqual(selection.items.filter(status="pending").count(), 3)
        self.assertEqual(models.Post.objects.count(), 9)
        self.assertEqual(
            self.client.post(action, {"action": "process"}).json()["deleted"], 3
        )

    def test_failure_rolls_back_deletion_and_progress(self):
        selection, action = self.prepare()
        self.confirm(action)
        original = QuerySet.bulk_update

        def fail(qs, *args, **kwargs):
            original(qs, *args, **kwargs)
            raise DatabaseError("failure after progress write")

        with (
            patch.object(QuerySet, "bulk_update", fail),
            self.assertRaises(DatabaseError),
        ):
            self.client.post(action, {"action": "process"})
        selection.refresh_from_db()
        self.assertEqual(selection.deleted, 0)
        self.assertEqual(selection.items.filter(status="pending").count(), 3)
        self.assertEqual(models.Post.objects.count(), 9)

    def test_authorization_post_only_csrf_and_reviewer_binding(self):
        selection, action = self.prepare()
        url = reverse("moderation_campaign_selection", args=[selection.pk])
        self.assertEqual(self.client.get(action).status_code, 405)
        self.assertEqual(self.client.get(self.prepare_url).status_code, 405)
        csrf = Client(enforce_csrf_checks=True)
        csrf.force_login(self.admin)
        self.assertEqual(
            csrf.post(action, {"action": "confirm", "acknowledge": "yes"}).status_code,
            403,
        )
        self.assertEqual(csrf.post(self.prepare_url).status_code, 403)
        other = models.User.objects.create(username="other-mod", is_superuser=True)
        self.client.force_login(other)
        self.assertEqual(self.client.get(url).status_code, 404)
        self.assertEqual(
            self.client.post(action, {"action": "process"}).status_code, 404
        )
        for user in (self.owners[0], None):
            self.client.logout()
            if user:
                self.client.force_login(user)
            self.assertEqual(self.client.get(self.url).status_code, 404)
            self.assertEqual(self.client.post(self.prepare_url).status_code, 404)
            self.assertEqual(self.client.post(action).status_code, 404)

    def test_small_group_cannot_prepare_bulk_deletion(self):
        models.PromotionalSpamFinding.objects.filter(owner=self.owners[0]).update(
            campaign_strong=False
        )
        self.assertEqual(self.client.post(self.prepare_url).status_code, 409)

    def test_selection_has_no_thousand_account_limit(self):
        extra = models.User.objects.bulk_create(
            [models.User(username=f"extra-{i}") for i in range(1001)]
        )
        owners = list(scanner.owner_queryset().filter(pk__in=[u.pk for u in extra]))
        stats = scanner.metadata(owners)
        # These synthetic saved findings exercise selection size, not classification.
        models.PromotionalSpamFinding.objects.bulk_create(
            [
                models.PromotionalSpamFinding(
                    owner=owner,
                    source_signature=scanner.source_signature(owner, stats),
                    scanned_at=timezone.now(),
                    rule_version=scanner.VERSION,
                    evidence=self.finding.evidence,
                    campaign_key=self.key,
                    campaign_strong=True,
                    campaign_coverage=100,
                )
                for owner in owners
            ]
        )
        selection, _ = self.prepare()
        self.assertEqual(selection.items.count(), 1004)
        self.assertEqual(selection.totals["blogs"], 1004)
        self.assertEqual(
            models.User.objects.filter(pk__in=[u.pk for u in extra]).count(), 1001
        )
