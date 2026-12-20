from unittest.mock import patch

from django.db import connection
from django.test import Client, TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from main import models, promotional_spam
from main.tests.test_gallery_campaigns import KNOWN
from main.tests.test_moderation_campaigns import GALLERY, posts
from main.tests.test_promotional_spam import scan


class LeakQueueTest(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = models.User.objects.create(username="reviewer", is_superuser=True)
        cls.owners = [
            models.User.objects.create(username=f"gallery-{i}") for i in range(5)
        ]
        for owner in cls.owners:
            posts(owner, [KNOWN, KNOWN])
        cls.mixed = models.User.objects.create(username="mixed")
        posts(cls.mixed, [KNOWN, GALLERY, "My own notes"])
        cls.other = models.User.objects.create(username="other")
        models.Post.objects.create(
            owner=cls.other,
            title="<script>alert(1)</script>",
            slug="sample",
            body="OnlyFans leaks",
        )
        scan()
        cls.url = reverse("moderation_leaks")
        cls.prepare = reverse("moderation_leaks_prepare")
        cls.detail = reverse("moderation_leaks_inspect", args=[cls.mixed.pk])

    def setUp(self):
        self.client.force_login(self.admin)

    def test_scoped_access(self):
        self.assertContains(self.client.get(reverse("moderation_index")), self.url)
        self.assertEqual(self.client.get(self.prepare).status_code, 405)
        self.assertEqual(self.client.post(self.url).status_code, 405)
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.admin)
        self.assertEqual(client.post(self.prepare).status_code, 403)
        self.client.force_login(self.other)
        for url in (self.url, self.detail):
            self.assertEqual(self.client.get(url).status_code, 404)
        self.assertEqual(self.client.post(self.prepare).status_code, 404)

    def test_defaults_filters_and_lazy_escaped_inspection(self):
        self.owners[0].is_approved = True
        self.owners[0].save()
        page = self.client.get(self.url)
        self.assertEqual(page.context["values"]["size"], 500)
        self.assertContains(page, 'data-comments="0" checked', count=4)
        self.assertContains(page, "Protected")
        self.assertNotContains(page, "images.example/one.jpg")
        self.assertEqual(page.context["tabs"][0][2], 5)
        self.assertIn("no-store", page.headers["Cache-Control"])
        page = self.client.get(
            self.url,
            {
                "queue": "weak",
                "domain": "cbrop",
                "exception": "Gallery link to offers.example",
            },
        )
        self.assertContains(page, "mixed")
        self.assertFalse(page.context["preselect"])
        self.assertEqual(page.context["total"], 1)
        self.assertContains(self.client.get(self.detail), "Outside the pattern")
        page = self.client.get(
            self.url, {"queue": "other", "keyword": "OnlyFans", "q": "alert"}
        )
        self.assertEqual(page.context["total"], 1)
        self.assertNotContains(page, "<script>alert(1)")
        detail = self.client.get(
            reverse("moderation_leaks_inspect", args=[self.other.pk])
        )
        self.assertContains(detail, "&lt;script&gt;")
        self.assertNotContains(detail, "<script>alert(1)")

    def test_bulk_selection_is_bound_to_exact_page_and_reviewer(self):
        page = self.client.get(self.url, {"q": "gallery-0"})
        data = {"ticket": page.context["ticket"], "ids": self.owners[1].pk}
        self.assertEqual(self.client.post(self.prepare, data).status_code, 400)
        data["ids"] = self.owners[0].pk
        self.assertEqual(
            self.client.post(self.prepare, {**data, "ticket": "bad"}).status_code, 400
        )
        reviewer = models.User.objects.create(username="another", is_superuser=True)
        self.client.force_login(reviewer)
        self.assertEqual(self.client.post(self.prepare, data).status_code, 400)
        self.assertFalse(models.ModerationDeletionSelection.objects.exists())

    def test_thousand_row_page_submits_as_one_batch(self):
        # Generate saved findings in bulk so this also exercises the ticket
        # and Django's default request field limit without running 1,000 scans.
        users = models.User.objects.bulk_create(
            [models.User(username=f"bulk-gallery-{i}") for i in range(1000)]
        )
        owners = list(
            promotional_spam.owner_queryset().filter(pk__in=[u.pk for u in users])
        )
        stats = promotional_spam.metadata(owners)
        sample = models.PromotionalSpamFinding.objects.get(owner=self.owners[0])
        findings = models.PromotionalSpamFinding.objects.bulk_create(
            [
                models.PromotionalSpamFinding(
                    owner=owner,
                    scanned_at=sample.scanned_at,
                    rule_version=sample.rule_version,
                    evidence=sample.evidence,
                    campaign_key=sample.campaign_key,
                    campaign_strong=True,
                    source_signature=promotional_spam.source_signature(owner, stats),
                )
                for owner in owners
            ]
        )
        models.PromotionalSpamGroup.objects.bulk_create(
            [
                models.PromotionalSpamGroup(finding=f, kind="leaks", key="strong")
                for f in findings
            ]
        )
        with CaptureQueriesContext(connection) as queries:
            page = self.client.get(self.url, {"size": 1000, "q": "bulk-gallery"})
        self.assertLess(len(queries), 15)
        self.assertEqual(page.context["eligible"], 1000)
        response = self.client.post(
            self.prepare,
            {
                "ticket": page.context["ticket"],
                "ids": ",".join(str(u.pk) for u in users),
            },
        )
        self.assertEqual(response.json()["totals"]["blogs"], 1000)
        self.assertIsNone(models.ModerationDeletionSelection.objects.get().confirmed_at)

    def test_stale_review_and_change_before_execution(self):
        ticket = self.client.get(self.url).context["ticket"]
        models.Post.objects.create(
            owner=self.owners[0], title="Personal essay", slug="personal"
        )
        self.owners[1].is_staff = True
        self.owners[1].save()
        models.Post.objects.filter(owner=self.owners[2]).update(title="different")
        scan()
        data = {"ticket": ticket, "ids": ",".join(str(u.pk) for u in self.owners)}
        response = self.client.post(self.prepare, data).json()
        self.assertEqual(response["totals"]["blogs"], 2)
        self.assertEqual(response["totals"]["excluded_changed"], 3)
        self.assertEqual(response["totals"]["posts"], 4)
        self.assertEqual(
            self.client.post(response["action"], {"action": "process"}).status_code, 400
        )
        self.owners[3].is_premium = True
        self.owners[3].save()
        self.client.post(
            response["action"], {"action": "confirm", "acknowledge": "yes"}
        )
        for _ in range(2):
            result = self.client.post(response["action"], {"action": "process"}).json()
        self.assertTrue(result["finished"])
        self.assertEqual(result["skipped"], 1)
        self.assertEqual(result["deleted"], 1)
        self.assertFalse(models.User.objects.filter(pk=self.owners[4].pk).exists())

    @patch("main.views.moderation_review.PAGE_SIZES", (3, 500))
    def test_next_batch_survives_deletion_and_keeps_unchecked_blog(self):
        page = self.client.get(self.url, {"size": 3, "sort": "posts", "q": "gallery"})
        rows = page.context["rows"]
        self.assertEqual(len(rows), 3)
        next_url = self.url + page.context["following"]
        self.assertEqual(len(self.client.get(next_url).context["rows"]), 2)
        data = {
            "ticket": page.context["ticket"],
            "ids": ",".join(str(row.owner_id) for row in rows[:2]),
        }
        url = self.client.post(self.prepare, data).json()["action"]
        self.client.post(url, {"action": "confirm", "acknowledge": "yes"})
        for _ in range(2):
            self.client.post(url, {"action": "process"})
        following = self.client.get(next_url)
        self.assertEqual(
            [r.owner_id for r in following.context["rows"]],
            [u.pk for u in self.owners[1::-1]],
        )
        previous = self.client.get(self.url + following.context["previous"])
        self.assertEqual(
            [r.owner_id for r in previous.context["rows"]], [rows[2].owner_id]
        )

    def test_dismissed_rows_cannot_be_selected(self):
        page = self.client.get(self.url)
        row = page.context["rows"][0]
        url = reverse("moderation_spam_dismiss", args=[row.owner_id])
        data = {"queue": "leaks", "revision": row.source_signature}
        self.assertTrue(self.client.post(url, data).json()["dismissed"])
        self.assertEqual(
            self.client.post(
                self.prepare, {"ticket": page.context["ticket"], "ids": row.owner_id}
            ).status_code,
            409,
        )
        dismissed = self.client.get(self.url, {"queue": "dismissed"})
        self.assertEqual(dismissed.context["eligible"], 0)
        self.assertFalse(
            self.client.post(url, {**data, "action": "restore"}).json()["dismissed"]
        )
