from datetime import timedelta
from unittest.mock import patch

from django.conf import settings
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from main import brand_review, models
from main.tests.test_promotional_spam import scan


class BrandReviewTest(TestCase):
    def setUp(self):
        self.admin = models.User.objects.create(username="reviewer", is_superuser=True)
        self.owner = models.User.objects.create(username="publisher")
        self.other = models.User.objects.create(username="second")
        self.brand, _ = models.ModerationBrand.objects.get_or_create(
            name="QuickBooks", defaults={"official_domains": "intuit.com"}
        )
        self.index = reverse("moderation_brands")
        self.url = reverse("moderation_brand", args=[self.brand.pk])
        self.action = reverse("moderation_brand_action", args=[self.brand.pk])
        self.edit = reverse("moderation_brand_edit", args=[self.brand.pk])
        self.add = reverse("moderation_brand_add")
        self.client.force_login(self.admin)
        self.today = timezone.now().date()

    def post(
        self, owner, title="QuickBooks help", body="Call 1-888-555-0123", slug="help"
    ):
        return models.Post.objects.create(
            owner=owner, title=title, body=body, slug=slug, published_at=self.today
        )

    def select(self, queue="pending", **filters):
        response = self.client.get(self.url, {"queue": queue, **filters})
        return {
            "ticket": response.context["ticket"],
            "selected": [m.pk for m in response.context["page_obj"]],
        }

    def test_superuser_only(self):
        for url in [self.index, self.url, self.add, self.edit]:
            self.assertEqual(self.client.get(url).status_code, 200)
        self.client.force_login(self.owner)
        for url in [self.index, self.url, self.add, self.edit]:
            self.assertEqual(self.client.get(url).status_code, 404)
        for url in [self.add, self.edit, self.action]:
            self.assertEqual(self.client.post(url).status_code, 404)
        self.client.logout()
        self.assertEqual(self.client.get(self.index).status_code, 404)

    def test_watchlist(self):
        self.assertContains(self.client.get(reverse("moderation_index")), self.index)
        form = {
            "name": "Example",
            "keywords": " E-BOOKS , e-books,  eBooks ",
            "official_domains": "www.Example.org, docs.example.com",
            "enabled": "on",
        }
        self.assertRedirects(self.client.post(self.add, form), self.index)
        brand = models.ModerationBrand.objects.get(name="Example")
        self.assertEqual(brand.terms, ["Example", "e-books", "ebooks"])
        self.assertEqual(brand.official_domains, "example.org, docs.example.com")
        self.assertEqual(
            self.client.post(self.add, {**form, "name": "example"}).status_code, 200
        )
        self.assertEqual(
            self.client.post(
                self.add,
                {**form, "name": "bad", "official_domains": "https://example.org/fake"},
            ).status_code,
            200,
        )
        self.assertFalse(models.ModerationBrand.objects.filter(name="bad").exists())
        self.post(self.owner, title="E-books", body="See https://kb.example.org")
        scan()
        match = brand.matches.get()
        self.assertEqual(match.priority, brand_review.OTHER)
        self.assertFalse(match.destinations.exists())
        form.pop("enabled")
        self.assertRedirects(
            self.client.post(reverse("moderation_brand_edit", args=[brand.pk]), form),
            self.index,
        )
        scan()
        self.assertFalse(brand.matches.exists())

    def test_full_published_archive_pages_profiles_and_safe_excerpts(self):
        for i in range(14):
            self.post(self.owner, "Diary", "News", slug=str(i))
        self.post(
            self.owner,
            "Notes",
            "words " * 3000 + "QuickBooks <script>bad()</script>" + " today" * 3000,
        )
        self.post(self.other, slug="draft")
        models.Post.objects.filter(owner=self.other).update(published_at=None)
        future = self.post(self.other)
        future.published_at = self.today + timedelta(days=1)
        future.save()
        models.Page.objects.create(
            owner=self.other,
            title="About",
            body="QuickBooks",
            slug="about",
            is_hidden=True,
        )
        self.other.blog_byline = "Using QuickBooks"
        self.other.save()
        scan()
        response = self.client.get(self.url)
        self.assertContains(response, "1/15")
        self.assertNotContains(response, "<script>bad()")
        self.assertContains(response, "1 page")
        self.assertContains(response, "Profile")
        self.assertEqual(response.context["counts"]["other"], 2)
        self.assertEqual(self.brand.matches.get(finding__owner=self.other).published, 0)
        self.assertFalse(models.BrandDestination.objects.exists())
        self.assertEqual(
            self.client.get(self.index).context["brands"].get(pk=self.brand.pk).posts, 1
        )

    def test_groups_count_posts_and_link_to_exact_blogs(self):
        links = " [one](https://www.vendor.example/a) https://vendor.example/two https://quickbooks.intuit.com/help https://intuit.com.evil.example"
        self.post(self.owner, body="Contact +1 (888) 555-0123" + links)
        self.post(
            self.owner, body="Contact +1-**888**-**555**-**0123**" + links, slug="more"
        )
        self.post(self.other, body="Call 888.555.0123" + links)
        scan()
        self.assertEqual(self.client.get(self.url).context["counts"]["priority"], 2)
        for group, value in [("phone", "+18885550123"), ("domain", "vendor.example")]:
            response = self.client.get(self.url, {"group": group})
            self.assertNotContains(response, 'id="review-bar"')
            self.assertIn(
                {"value": value, "blogs": 2, "posts": 3},
                list(response.context["page_obj"]),
            )
            self.assertEqual(len(self.select(value=value)["selected"]), 2)
        self.assertFalse(
            models.BrandDestination.objects.filter(
                value="quickbooks.intuit.com"
            ).exists()
        )
        self.assertTrue(
            models.BrandDestination.objects.filter(
                value="intuit.com.evil.example"
            ).exists()
        )
        self.assertEqual(len(self.select(q="888-555-0123")["selected"]), 2)
        self.assertEqual(len(self.select(q="vendor.example")["selected"]), 2)
        url = (
            "publisher[.]"
            + settings.CANONICAL_HOST.split(":")[0].replace(".", "[.]")
            + "/blog/help"
        )
        self.assertEqual(len(self.select(q=url)["selected"]), 1)

    def test_priority_and_warning_and_official_links(self):
        self.post(self.owner, title="QuickBooks scam warning")
        self.post(self.other, body="https://vendor.example")
        scan()
        self.assertEqual(len(self.select("other")["selected"]), 1)
        self.assertEqual(len(self.select("suspicious")["selected"]), 1)

    def test_dismissal_is_per_brand_and_survives_unchanged_rescan(self):
        second = models.ModerationBrand.objects.create(name="Another")
        post = self.post(self.owner, title="QuickBooks or Another")
        scan()
        data = self.select()
        self.assertRedirects(
            self.client.post(self.action, {**data, "action": "dismiss"}), self.url
        )
        self.post(self.owner, title="Unrelated", body="News", slug="news")
        scan()
        self.assertEqual(self.select()["selected"], [])
        dismissed = self.client.get(self.url, {"queue": "dismissed"})
        self.assertContains(dismissed, "Restore selected")
        self.assertNotContains(dismissed, 'id="review-bar"')
        self.assertIsNone(second.matches.get().dismissed_at)
        self.assertIsNone(second.matches.get().finding.dismissed_at)
        self.assertEqual(
            self.client.post(self.action, {**data, "action": "delete"}).status_code, 409
        )
        self.assertRedirects(
            self.client.post(
                self.action, {**self.select("dismissed"), "action": "restore"}
            ),
            self.url,
        )
        self.client.post(self.action, {**self.select(), "action": "dismiss"})
        post.body = "Another phone 888-555-0100"
        post.save()
        scan()
        self.assertIsNone(self.brand.matches.get().dismissed_at)
        post.delete()
        scan()
        self.assertFalse(self.brand.matches.exists())

    def test_scope_and_protection_and_stale_content(self):
        post = self.post(self.owner)
        self.post(self.other)
        scan()
        data = self.select(q="publisher")
        forged = {
            **data,
            "selected": self.select(q="second")["selected"],
            "action": "delist",
        }
        self.assertEqual(self.client.post(self.action, forged).status_code, 400)
        self.owner.is_approved = True
        self.owner.save()
        for command in ["delete", "delist"]:
            self.assertEqual(
                self.client.post(self.action, {**data, "action": command}).status_code,
                409,
            )
        self.owner.is_approved = False
        self.owner.save()
        post.body = "Changed"
        post.save()
        for command in ["delete", "delist"]:
            self.assertEqual(
                self.client.post(self.action, {**data, "action": command}).status_code,
                409,
            )
        self.assertFalse(models.ModerationDeletionSelection.objects.exists())
        scan()
        self.assertRedirects(
            self.client.post(
                self.action, {**self.select(q="second"), "action": "delist"}
            ),
            self.url,
        )
        self.assertEqual(
            list(models.User.objects.filter(is_delisted=True)), [self.other]
        )

    def test_select_all_previews_entire_blogs_and_excludes_protected_owners(self):
        self.post(self.owner)
        unrelated = self.post(self.owner, "Diary", "News", slug="news")
        models.Comment.objects.create(post=unrelated, body="Hello")
        self.post(self.other)
        protected = models.User.objects.create(username="protected", is_approved=True)
        self.post(protected)
        scan()
        page = self.client.get(self.url, {"queue": "priority", "group": "blog"})
        self.assertContains(page, 'id="review-all"')
        self.assertContains(page, "Select all on page")
        self.assertContains(page, 'class="review-select"', count=2)
        self.assertContains(page, 'aria-label="Dismiss protected"')
        self.assertContains(page, 'data-posts="2"')
        self.assertContains(page, 'data-comments="1"')
        self.assertContains(
            page, f'data-next="{self.url}?queue=priority&amp;group=blog"'
        )
        matches = self.brand.matches.exclude(finding__owner=protected)
        ids = ",".join(str(row.pk) for row in matches)
        data = {"ticket": page.context["ticket"], "action": "delete", "ids": ids}
        preview = self.client.post(self.action, data).json()
        self.assertEqual(preview["totals"]["blogs"], 2)
        self.assertEqual(preview["totals"]["posts"], 3)
        self.assertEqual(preview["totals"]["comments"], 1)
        url = preview["action"]
        self.assertEqual(self.client.post(url, {"action": "process"}).status_code, 400)
        self.assertEqual(self.brand.matches.count(), 3)
        self.client.post(url, {"action": "confirm", "acknowledge": "yes"})
        self.assertEqual(
            self.client.post(url, {"action": "process"}).json()["deleted"], 2
        )
        self.assertEqual(self.brand.matches.get().finding.owner, protected)
        self.assertNotContains(self.client.get(self.url), 'id="review-bar"')

    @patch("main.views.moderation_brands.PAGE_SIZE", 1)
    def test_inline_delete_rejects_off_page_and_newly_protected_blogs(self):
        self.post(self.owner)
        self.post(self.other)
        scan()
        page = self.select(page=1)
        first = page["selected"][0]
        second = self.select(page=2)["selected"][0]
        data = {"ticket": page["ticket"], "action": "delete"}
        for ids in ["", f"{first},{second}"]:
            response = self.client.post(self.action, {**data, "ids": ids})
            self.assertEqual(response.status_code, 400)
        owner = self.brand.matches.get(pk=first).finding.owner
        owner.is_approved = True
        owner.save()
        response = self.client.post(self.action, {**data, "ids": str(first)})
        self.assertEqual(response.status_code, 409)
        self.assertFalse(models.ModerationDeletionSelection.objects.exists())

    def test_delete_preview_confirmation_and_dismissal_recheck(self):
        self.post(self.owner)
        self.post(self.other)
        scan()
        response = self.client.post(
            self.action, {**self.select(), "action": "delete"}, follow=True
        )
        self.assertContains(response, "QuickBooks help")
        self.assertContains(response, "+18885550123")
        selection = models.ModerationDeletionSelection.objects.get()
        self.assertEqual(selection.totals["blogs"], 2)
        url = reverse("moderation_campaign_action", args=[selection.pk])
        self.assertEqual(self.client.post(url, {"action": "process"}).status_code, 400)
        self.client.post(self.action, {**self.select(q="second"), "action": "dismiss"})
        self.client.post(url, {"action": "confirm", "acknowledge": "yes"})
        result = self.client.post(url, {"action": "process"}).json()
        self.assertEqual((result["deleted"], result["skipped"]), (1, 1))
        self.assertFalse(models.User.objects.filter(pk=self.owner.pk).exists())
        self.assertTrue(models.User.objects.filter(pk=self.other.pk).exists())

    def test_edit_invalidates_old_evidence_and_pending_deletion(self):
        self.post(self.owner)
        scan()
        data = self.select()
        self.client.post(self.action, {**data, "action": "delete"})
        selection = models.ModerationDeletionSelection.objects.get()
        self.assertRedirects(
            self.client.post(
                self.edit,
                {
                    "name": "QuickBooks",
                    "keywords": "bookkeeping",
                    "enabled": "on",
                },
            ),
            self.index,
        )
        self.assertFalse(self.brand.matches.exists())
        scan()
        self.assertEqual(
            self.client.post(self.action, {**data, "action": "delist"}).status_code, 409
        )
        url = reverse("moderation_campaign_action", args=[selection.pk])
        self.client.post(url, {"action": "confirm", "acknowledge": "yes"})
        self.assertEqual(
            self.client.post(url, {"action": "process"}).json()["skipped"], 1
        )
        self.assertTrue(models.User.objects.filter(pk=self.owner.pk).exists())

    def test_another_reviewer_cannot_replay_a_selection(self):
        self.post(self.owner)
        scan()
        data = self.select()
        other_admin = models.User.objects.create(
            username="another-reviewer", is_superuser=True
        )
        self.client.force_login(other_admin)
        response = self.client.post(self.action, {**data, "action": "dismiss"})
        self.assertEqual(response.status_code, 400)
        self.assertIsNone(self.brand.matches.get().dismissed_at)

    def test_disabled_watchlist_does_not_read_archives(self):
        models.ModerationBrand.objects.update(enabled=False)
        with self.assertNumQueries(1):
            self.assertFalse(brand_review.scan([self.owner]))
