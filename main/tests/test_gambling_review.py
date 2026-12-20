from django.test import TestCase

from main import models
from main.tests.test_moderation_campaigns import GAMBLING, posts
from main.tests.test_promotional_spam import scan


class GamblingReviewTest(TestCase):
    def setUp(self):
        self.owner = models.User.objects.create(username="promoter")

    def finding(self):
        scan()
        return models.PromotionalSpamFinding.objects.get(owner=self.owner)

    def test_scored_evidence_and_brand(self):
        body = GAMBLING.replace(
            "casino.example/offer", "mostbet-es.example/?ref=private-id"
        )
        posts(self.owner, [body, body + "Казино бонус"])
        finding = self.finding()
        review = finding.evidence["gambling"]
        self.assertEqual(review["score"], 45 + 30 + 20 + 20 + 15 + 10)
        self.assertIn("казино", review["terms"])
        self.assertNotIn("private-id", str(review))
        self.assertEqual(
            review["destinations"],
            [{"domain": "mostbet-es.example", "brand": "mostbet"}],
        )
        self.assertTrue(finding.campaign_strong)
        self.assertEqual(finding.evidence["campaign"]["checked"], 2)

    def test_unsampled_draft_blocks_strong_match(self):
        rows = posts(self.owner, [GAMBLING] * 30)
        models.Post.objects.filter(pk=rows[13].pk).update(
            body="Personal essay", published_at=None
        )
        finding = self.finding()
        campaign = finding.evidence["campaign"]
        self.assertLess(finding.evidence["sampled"], 30)
        self.assertFalse(finding.campaign_strong)
        self.assertEqual(campaign["checked"], 30)
        self.assertEqual(campaign["matched"], 29)
        self.assertEqual(campaign["counterexample"]["id"], rows[13].pk)
        self.assertEqual(campaign["exceptions"], {"No gambling promotion": 1})
        self.assertTrue(finding.groups.filter(kind="gambling", key="weak").exists())

    def test_all_destinations_layouts_and_hidden_pages_checked(self):
        posts(
            self.owner,
            [GAMBLING] * 5
            + [
                GAMBLING.replace("casino.example", "other.example"),
                GAMBLING.replace("## Games", "### Games"),
            ],
        )
        models.Page.objects.create(
            owner=self.owner,
            title="About",
            slug="about",
            is_hidden=True,
            body="Author bio",
        )
        finding = self.finding()
        self.assertFalse(finding.campaign_strong)
        self.assertEqual(
            finding.evidence["campaign"]["exceptions"],
            {
                "Different destination": 1,
                "Different article layout": 1,
                "No gambling promotion": 1,
            },
        )

    def test_shared_hosts_and_mentions(self):
        posts(self.owner, [GAMBLING.replace("casino.example", "t.me")])
        finding = self.finding()
        self.assertTrue(finding.groups.filter(kind="gambling", key="other").exists())
        self.assertEqual(finding.evidence["gambling"]["destinations"], [])
        models.Post.objects.filter(owner=self.owner).update(body="A history of casinos")
        self.assertNotIn("gambling", self.finding().evidence)
