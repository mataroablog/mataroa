from django.test import TestCase

from main import gallery_campaigns, models, promotional_spam
from main.tests.test_gallery_campaigns import KNOWN
from main.tests.test_moderation_campaigns import GALLERY, posts
from main.tests.test_promotional_spam import scan


class LeakSignalsTest(TestCase):
    def setUp(self):
        self.owner = models.User.objects.create(username="sample")

    def review(self):
        scan()
        finding = models.PromotionalSpamFinding.objects.get(owner=self.owner)
        return finding.evidence.get("leaks")

    def test_platform_guides_nudity_and_unrelated_leaks(self):
        posts(
            self.owner,
            [
                "[Find free OnlyFans profiles](https://onlyfans.com/example)",
                "My nude photography portfolio",
                "A report on leaked databases",
                "A research study about OnlyFans leaks",
            ],
        )
        self.assertIsNone(self.review())

    def test_existing_dismissals_survive_the_new_scoring_rule(self):
        baseline = promotional_spam.baseline(0, {})
        changed = {**baseline, "leak_score": 30}
        self.assertTrue(promotional_spam.substantial_change(baseline, changed))
        del baseline["leak_score"]
        self.assertFalse(promotional_spam.substantial_change(baseline, changed))

    def test_obfuscated_terms_repeated_layout_names_and_burst(self):
        for i in range(20):
            models.Post.objects.create(
                owner=self.owner,
                title=f"Creator{i} Ｏnly-Fans leaked photos",
                slug=f"post-{i}",
                body=GALLERY,
            )
        review = self.review()
        self.assertEqual(review["queue"], "other")
        self.assertIn("OnlyFans", review["terms"])
        self.assertEqual(len(review["examples"]), 5)
        self.assertEqual(review["score"], sum(r["points"] for r in review["reasons"]))
        self.assertTrue(any("leading names" in r["reason"] for r in review["reasons"]))
        self.assertTrue(any("one day" in r["reason"] for r in review["reasons"]))

    def test_filename_slug_profile_and_alt_text(self):
        image = models.Image.objects.create(
            owner=self.owner,
            name="0nlyfans_leaks.jpg",
            slug="upload",
            data=b"x",
        )
        self.assertEqual(self.review()["filenames"], [image.name])
        image.delete()
        self.owner.blog_title = "Fansly stolen pics"
        self.owner.save()
        self.assertIn("Other platforms", self.review()["terms"])
        self.owner.blog_title = ""
        self.owner.save()
        post = posts(self.owner, ["![leaked sex pics](https://img.example/p)"])[0]
        self.assertIn("Sex pics / videos", self.review()["terms"])
        post.slug, post.body = "leaked-nudes", ""
        post.save()
        self.assertIn("Nudes", self.review()["terms"])

    def test_rotated_gallery_requires_known_thumbnail_paths(self):
        rotated = KNOWN.replace(
            "https://go.cbrop.com/prse", "https://images.example/file", 1
        )
        self.assertIsNotNone(gallery_campaigns.match(rotated))
        self.assertIsNone(
            gallery_campaigns.match(rotated.replace("/prse", "/other", 1))
        )
        posts(self.owner, [KNOWN, rotated])
        self.assertEqual(self.review()["queue"], "strong")
        posts_other = models.Page.objects.create(
            owner=self.owner, title="Other", slug="other", body=GALLERY, is_hidden=True
        )
        self.assertEqual(self.review()["queue"], "weak")
        campaign = models.PromotionalSpamFinding.objects.get(owner=self.owner).evidence[
            "campaign"
        ]
        self.assertEqual(campaign["exceptions"], {"Gallery link to offers.example": 1})
        self.assertEqual(campaign["counterexample"]["id"], posts_other.pk)
