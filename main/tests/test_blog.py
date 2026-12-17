import base64
import io
import json
import zipfile

from django.conf import settings
from django.core import mail
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse

from main import models, scheme


class IndexTestCase(TestCase):
    """Test canonical mataroa.blog works."""

    def test_index(self):
        response = self.client.get(reverse("index"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Mataroa")


class BlogIndexTestCase(TestCase):
    """Test blog index works for logged in."""

    def setUp(self):
        self.user = models.User.objects.create(username="alice")
        self.user.blog_title = "Blog of Alice"
        self.user.save()
        self.client.force_login(self.user)
        self.data = {
            "title": "Welcome post",
            "slug": "welcome-post",
            "body": "Content sentence.",
        }
        self.post = models.Post.objects.create(owner=self.user, **self.data)

    def test_blog_index(self):
        response = self.client.get(
            reverse("index"),
            HTTP_HOST=self.user.username + "." + settings.CANONICAL_HOST,
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, self.data["title"])


class BlogIndexAnonTestCase(TestCase):
    """Test blog index works for anon."""

    def setUp(self):
        self.user = models.User.objects.create(username="alice")
        self.user.blog_title = "Blog of Alice"
        self.user.save()
        self.data = {
            "title": "Welcome post",
            "slug": "welcome-post",
            "body": "Content sentence.",
        }
        self.post = models.Post.objects.create(owner=self.user, **self.data)

    def test_blog_index_non(self):
        response = self.client.get(
            reverse("index"),
            HTTP_HOST=self.user.username + "." + settings.CANONICAL_HOST,
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, self.data["title"])


class SearchEngineDelistedBlogTestCase(TestCase):
    def setUp(self):
        self.user = models.User.objects.create(
            username="alice",
            blog_title="Blog of Alice",
            is_delisted=True,
        )
        self.post = models.Post.objects.create(
            owner=self.user,
            title="Welcome post",
            slug="welcome-post",
            body="Content sentence.",
        )
        self.host = self.user.username + "." + settings.CANONICAL_HOST

    def test_blog_index_shows_delisting_banner(self):
        response = self.client.get(reverse("index"), HTTP_HOST=self.host)

        self.assertContains(
            response,
            "This blog has been delisted from Google and other search engines",
        )

    def test_blog_post_shows_delisting_banner(self):
        response = self.client.get(
            reverse("post_detail", args=[self.post.slug]),
            HTTP_HOST=self.host,
        )

        self.assertContains(
            response,
            "This blog has been delisted from Google and other search engines",
        )


class BlogIndexRedirTestCase(TestCase):
    """Test logged in user is redirected from canonical to blog index."""

    def setUp(self):
        self.user = models.User.objects.create(username="alice")
        self.user.blog_title = "Blog of Alice"
        self.user.save()
        self.client.force_login(self.user)
        self.data = {
            "title": "Welcome post",
            "slug": "welcome-post",
            "body": "Content sentence.",
        }
        self.post = models.Post.objects.create(owner=self.user, **self.data)

    def test_blog_index_redir(self):
        response = self.client.get(reverse("blog_index"))
        self.assertEqual(response.status_code, 302)
        self.assertTrue(
            f"{self.user.username}.{settings.CANONICAL_HOST}" in response.url
        )


class BlogRetiredRedirTestCase(TestCase):
    """
    Test anon user is redirected to redirect_domain,
    when redirect_domain exists without protocol prefix.
    """

    def setUp(self):
        self.user = models.User.objects.create(
            username="alice", is_redirect_grandfathered=True
        )
        self.user.blog_title = "Blog of Alice"
        self.user.redirect_domain = "example.com"
        self.user.save()
        self.data = {
            "title": "Welcome post",
            "slug": "welcome-post",
            "body": "Content sentence.",
        }
        self.post = models.Post.objects.create(owner=self.user, **self.data)

    def test_blog_retired_redir(self):
        response = self.client.get(
            reverse("index"),
            HTTP_HOST=self.user.username + "." + settings.CANONICAL_HOST,
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            f"{scheme.get_protocol()}//{self.user.redirect_domain}", response.url
        )


class BlogRetiredRedirProtocolTestCase(TestCase):
    """
    Test anon user is redirected to redirect_domain,
    when redirect_domain exists with protocol prefix http.
    """

    def setUp(self):
        self.user = models.User.objects.create(
            username="alice", is_redirect_grandfathered=True
        )
        self.user.blog_title = "Blog of Alice"
        self.user.redirect_domain = "http://example.com"
        self.user.save()
        self.data = {
            "title": "Welcome post",
            "slug": "welcome-post",
            "body": "Content sentence.",
        }
        self.post = models.Post.objects.create(owner=self.user, **self.data)

    def test_blog_retired_redir(self):
        response = self.client.get(
            reverse("index"),
            HTTP_HOST=self.user.username + "." + settings.CANONICAL_HOST,
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.user.redirect_domain, response.url)


class BlogRetiredCustomDomainRedirectTestCase(TestCase):
    def setUp(self):
        self.user = models.User.objects.create(
            username="alice",
            custom_domain="old.example.com",
            redirect_domain="new.example.com",
            is_redirect_grandfathered=True,
        )

    def test_blog_path_redirect(self):
        response = self.client.get(
            "/blog/welcome-post/",
            HTTP_HOST=self.user.custom_domain,
        )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            f"{scheme.get_protocol()}//{self.user.redirect_domain}/welcome-post/",
            response.url,
        )

    def test_nfkc_path_separators_are_rejected(self):
        paths = (
            "/..／..／var/log/secure",
            "/..／..／var/log/nginx/access.log",
        )

        for path in paths:
            with self.subTest(path=path):
                response = self.client.get(path, HTTP_HOST=self.user.custom_domain)
                self.assertEqual(response.status_code, 400)


class BlogRedirectAccessTestCase(TestCase):
    def setUp(self):
        self.user = models.User.objects.create(
            username="alice",
            custom_domain="old.example.com",
            redirect_domain="new.example.com",
        )
        self.hosts = (
            f"{self.user.username}.{settings.CANONICAL_HOST}",
            self.user.custom_domain,
        )

    def test_free_user_saved_redirect_is_not_served(self):
        response = self.client.get("/", HTTP_HOST=self.hosts[0])
        # The separate custom-domain redirect still works.
        self.assertEqual(response.url, f"{scheme.get_protocol()}//old.example.com/")
        response = self.client.get("/", HTTP_HOST=self.hosts[1])
        self.assertEqual(response.status_code, 200)

        self.user.custom_domain = None
        self.user.save()
        response = self.client.get("/", HTTP_HOST=self.hosts[0])
        self.assertEqual(response.status_code, 200)

    def test_eligible_blog_redirects_on_both_hosts(self):
        for eligibility in (
            "is_premium",
            "is_grandfathered",
            "is_redirect_grandfathered",
        ):
            models.User.objects.filter(pk=self.user.pk).update(
                is_premium=eligibility == "is_premium",
                is_grandfathered=eligibility == "is_grandfathered",
                is_redirect_grandfathered=eligibility == "is_redirect_grandfathered",
            )
            for host in self.hosts:
                with self.subTest(eligibility=eligibility, host=host):
                    response = self.client.get("/blog/welcome-post/", HTTP_HOST=host)
                    self.assertEqual(response.status_code, 302)
                    self.assertEqual(
                        response.url,
                        f"{scheme.get_protocol()}//new.example.com/welcome-post/",
                    )

    def test_redirect_stops_on_downgrade_and_resumes_on_upgrade(self):
        for is_premium in (True, False, True):
            self.user.is_premium = is_premium
            self.user.save()
            with self.subTest(is_premium=is_premium):
                response = self.client.get("/", HTTP_HOST=self.user.custom_domain)
                self.assertEqual(response.status_code, 302 if is_premium else 200)
                if is_premium:
                    self.assertEqual(
                        response.url, f"{scheme.get_protocol()}//new.example.com"
                    )

    def test_visitors_premium_status_does_not_enable_blog_redirect(self):
        visitor = models.User.objects.create(username="bob", is_premium=True)
        self.client.force_login(visitor)

        response = self.client.get("/", HTTP_HOST=self.user.custom_domain)

        self.assertEqual(response.status_code, 200)


class BlogImportTestCase(TestCase):
    def setUp(self):
        self.user = models.User.objects.create(username="alice")
        self.user.blog_title = "Blog of Alice"
        self.user.save()
        self.client.force_login(self.user)

    def test_blog_import(self):
        filename = "main/tests/testdata/lorem.md"
        with open(filename) as fp:
            self.client.post(reverse("blog_import"), {"file": fp})
            self.assertTrue(models.Post.objects.filter(title="lorem.md").exists())
            self.assertTrue(
                "Curabitur pretium tincidunt lacus"
                in models.Post.objects.get(title="lorem.md").body
            )


class BlogExportMarkdownTestCase(TestCase):
    def setUp(self):
        self.user = models.User.objects.create(username="alice")
        self.client.force_login(self.user)
        self.data = {
            "title": "Welcome post",
            "slug": "welcome-post",
            "body": "Content sentence.",
        }
        self.post = models.Post.objects.create(owner=self.user, **self.data)
        self.page = models.Page.objects.create(
            owner=self.user,
            title="About",
            slug="about",
            body="About Alice.",
        )
        self.hidden_page = models.Page.objects.create(
            owner=self.user,
            title="Secret",
            slug="secret",
            body="Hidden page.",
            is_hidden=True,
        )

    def test_blog_export(self):
        response = self.client.post(reverse("export_markdown"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "application/zip")
        self.assertContains(response, b"export-markdown")
        self.assertContains(response, self.data["slug"].encode("utf-8"))

        with zipfile.ZipFile(io.BytesIO(response.content)) as export_archive:
            exported_files = export_archive.namelist()

        self.assertTrue(
            any(name.endswith("/welcome-post.md") for name in exported_files)
        )
        self.assertTrue(
            any(name.endswith("/pages/about.md") for name in exported_files)
        )
        self.assertTrue(
            any(name.endswith("/pages/secret.md") for name in exported_files)
        )


class BlogExportPrintTestCase(TestCase):
    def setUp(self):
        self.user = models.User.objects.create(username="alice")
        self.user.blog_title = "Alice Blog"
        self.user.blog_byline = "a blog about wonderland"
        self.user.save()
        self.client.force_login(self.user)
        self.data = {
            "title": "Welcome post",
            "slug": "welcome-post",
            "body": "Content sentence.",
        }
        self.post = models.Post.objects.create(owner=self.user, **self.data)

    def test_blog_export(self):
        response = self.client.post(reverse("export_print"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, self.user.blog_title)
        self.assertContains(response, self.user.blog_byline)
        self.assertContains(response, self.user.username)
        self.assertContains(response, self.data["title"].encode("utf-8"))


class BlogExportZolaTestCase(TestCase):
    def setUp(self):
        self.user = models.User.objects.create(username="alice")
        self.client.force_login(self.user)
        self.data = {
            "title": "Welcome post",
            "slug": "welcome-post",
            "body": "Content sentence.",
        }
        self.post = models.Post.objects.create(owner=self.user, **self.data)

    def test_blog_export(self):
        response = self.client.post(reverse("export_zola"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "application/zip")
        self.assertContains(response, b"export-zola")
        self.assertContains(response, self.data["slug"].encode("utf-8"))


class BlogExportHugoTestCase(TestCase):
    def setUp(self):
        self.user = models.User.objects.create(username="alice")
        self.client.force_login(self.user)
        self.data = {
            "title": "Welcome post",
            "slug": "welcome-post",
            "body": "Content sentence.",
        }
        self.post = models.Post.objects.create(owner=self.user, **self.data)

    def test_blog_export(self):
        response = self.client.post(reverse("export_hugo"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "application/zip")
        self.assertContains(response, b"export-hugo")
        self.assertContains(response, self.data["slug"].encode("utf-8"))


class BlogExportEpubTestCase(TestCase):
    def setUp(self):
        self.user = models.User.objects.create(username="alice")
        self.client.force_login(self.user)
        self.data = {
            "title": "Welcome post",
            "slug": "welcome-post",
            "body": "Content sentence.",
        }
        self.post = models.Post.objects.create(owner=self.user, **self.data)

    def test_blog_export(self):
        response = self.client.post(reverse("export_epub"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "application/epub")
        self.assertContains(response, b"OEBPS/titlepage.xhtml")
        self.assertContains(response, b"OEBPS/toc.xhtml")


class BlogNotificationListTestCase(TestCase):
    def setUp(self):
        self.user = models.User.objects.create(username="alice")
        self.client.force_login(self.user)
        self.notification = models.Notification.objects.create(
            blog_user=self.user,
            email="s@example.com",
        )

    def test_subscibers_list(self):
        response = self.client.get(reverse("notification_list"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, b"s@example.com")


class BlogNotificationSubscribeTestCase(TestCase):
    def setUp(self):
        self.user = models.User.objects.create(username="alice")
        self.user.notifications_on = True
        self.user.save()

    def test_blog_subscribe(self):
        response = self.client.post(
            reverse("notification_subscribe"),
            HTTP_HOST=self.user.username + "." + settings.CANONICAL_HOST,
            data={"email": "s@example.com"},
        )
        self.assertEqual(response.status_code, 302)
        self.assertTrue(
            models.Notification.objects.filter(
                blog_user=self.user, email="s@example.com", is_active=True
            ).exists()
        )


class BlogNotificationUnsubscribeTestCase(TestCase):
    def setUp(self):
        self.user = models.User.objects.create(username="alice")
        self.notification = models.Notification.objects.create(
            blog_user=self.user,
            email="s@example.com",
        )

    def test_blog_unsubscribe(self):
        response = self.client.post(
            reverse("notification_unsubscribe"),
            HTTP_HOST=self.user.username + "." + settings.CANONICAL_HOST,
            data={"email": "s@example.com"},
        )
        self.assertEqual(response.status_code, 302)
        self.assertFalse(
            models.Notification.objects.get(email="s@example.com").is_active
        )


class BlogNotificationUnsubscribeKeyTestCase(TestCase):
    def setUp(self):
        self.user = models.User.objects.create(username="alice")
        self.notification = models.Notification.objects.create(
            blog_user=self.user,
            email="s@example.com",
        )

    def test_blog_unsubscribe_key(self):
        response = self.client.get(
            reverse(
                "notification_unsubscribe_key",
                args=(self.notification.unsubscribe_key,),
            ),
            HTTP_HOST=self.user.username + "." + settings.CANONICAL_HOST,
        )
        self.assertEqual(response.status_code, 200)
        self.assertFalse(
            models.Notification.objects.filter(
                email="s@example.com", is_active=False
            ).exists()
        )


class BlogNotificationResubscribeTestCase(TestCase):
    """Test one can subscribe after having unsubscribed."""

    def setUp(self):
        self.user = models.User.objects.create(username="alice")
        self.user.notifications_on = True
        self.user.save()

        self.notification = models.Notification.objects.create(
            blog_user=self.user,
            email="s@example.com",
            is_active=False,
        )

    def test_blog_resubscribe(self):
        response = self.client.post(
            reverse("notification_subscribe"),
            HTTP_HOST=self.user.username + "." + settings.CANONICAL_HOST,
            data={"email": "s@example.com"},
        )
        self.assertEqual(response.status_code, 302)
        self.assertTrue(
            models.Notification.objects.filter(
                email="s@example.com", is_active=True
            ).exists()
        )


class BlogNotificationUnsubscriberNotShownTestCase(TestCase):
    """Test someone who unsubscribes does not appear on list."""

    def setUp(self):
        self.user = models.User.objects.create(username="alice")
        self.user.notifications_on = True
        self.user.save()
        self.client.force_login(self.user)

        self.notification_active = models.Notification.objects.create(
            blog_user=self.user,
            email="active@example.com",
            is_active=True,
        )
        self.notification_inactive = models.Notification.objects.create(
            blog_user=self.user,
            email="inactive@example.com",
            is_active=False,
        )

    def test_blog_unsubscribed_not_shown(self):
        response = self.client.get(
            reverse("notification_list"),
            HTTP_HOST=self.user.username + "." + settings.CANONICAL_HOST,
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, self.notification_active.email)
        self.assertNotContains(response, self.notification_inactive.email)


class BlogNotificationRecordListTestCase(TestCase):
    def setUp(self):
        self.user = models.User.objects.create(username="alice")
        self.client.force_login(self.user)
        self.data = {
            "title": "Welcome post",
            "slug": "welcome-post",
            "body": "Content sentence.",
        }
        self.post = models.Post.objects.create(owner=self.user, **self.data)
        self.notification = models.Notification.objects.create(
            blog_user=self.user,
            email="s@example.com",
        )
        self.notificationrecord = models.NotificationRecord.objects.create(
            notification=self.notification,
            post=self.post,
            sent_at="2020-01-01",
        )
        self.second_notification = models.Notification.objects.create(
            blog_user=self.user,
            email="another@example.com",
        )
        models.NotificationRecord.objects.create(
            notification=self.second_notification,
            post=self.post,
            sent_at="2020-01-01",
        )
        pending_notification = models.Notification.objects.create(
            blog_user=self.user,
            email="pending@example.com",
        )
        models.NotificationRecord.objects.create(
            notification=pending_notification,
            post=self.post,
            sent_at=None,
        )
        other_user = models.User.objects.create(username="bob")
        other_notification = models.Notification.objects.create(
            blog_user=other_user,
            email="bob@example.com",
        )
        models.NotificationRecord.objects.create(
            notification=other_notification,
            post=self.post,
            sent_at="2021-01-01",
        )

    def test_notificationrecord_list(self):
        response = self.client.get(reverse("notificationrecord_list"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, self.post.title)
        self.assertContains(response, b"2020-01-01")
        self.assertNotContains(response, b"2021-01-01")
        self.assertContains(response, "2 subscribers")
        self.assertNotContains(response, self.notification.email)
        self.assertNotContains(response, self.second_notification.email)

        newsletter = response.context["newsletter_list"][0]
        self.assertIn("body", newsletter.get_deferred_fields())


@override_settings(
    POSTMARK_WEBHOOK_PASSWORD="webhook-password",
)
class PostmarkWebhookAuthenticationTestCase(SimpleTestCase):
    def setUp(self):
        credentials = base64.b64encode(b"postmark:webhook-password").decode("ascii")
        self.client.defaults["HTTP_AUTHORIZATION"] = f"Basic {credentials}"

    def test_postmark_webhook_requires_authentication(self):
        response = self.client_class().post(
            reverse("postmark_webhook"),
            data="not valid JSON",
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 403)
        self.assertEqual(len(mail.outbox), 0)

    def test_postmark_webhook_rejects_invalid_credentials(self):
        credentials = base64.b64encode(b"postmark:wrong-password").decode("ascii")
        response = self.client.post(
            reverse("postmark_webhook"),
            data="not valid JSON",
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Basic {credentials}",
        )

        self.assertEqual(response.status_code, 403)
        self.assertEqual(len(mail.outbox), 0)

    def test_postmark_webhook_fails_closed_without_configured_credentials(self):
        with self.settings(POSTMARK_WEBHOOK_PASSWORD=""):
            response = self.client.post(
                reverse("postmark_webhook"),
                data="not valid JSON",
                content_type="application/json",
            )

        self.assertEqual(response.status_code, 403)
        self.assertEqual(len(mail.outbox), 0)


@override_settings(
    POSTMARK_WEBHOOK_PASSWORD="webhook-password",
)
class PostmarkWebhookTestCase(TestCase):
    """Test the Postmark webhook endpoint for creating posts via email."""

    def setUp(self):
        self.user = models.User.objects.create(
            username="alice", email="alice@example.com", is_premium=True
        )
        credentials = base64.b64encode(b"postmark:webhook-password").decode("ascii")
        self.client.defaults["HTTP_AUTHORIZATION"] = f"Basic {credentials}"

    @staticmethod
    def spf_pass(address):
        return {
            "Name": "Received-SPF",
            "Value": (
                "Pass (sender SPF authorized) identity=mailfrom; "
                f"envelope-from={address}; receiver=inbound.postmarkapp.com"
            ),
        }

    def test_postmark_webhook_rejects_spoofed_sender(self):
        data = {
            "From": "alice@example.com",
            "To": f"post@{self.user.username}.{settings.CANONICAL_HOST}",
            "Subject": "Spoofed Post",
            "TextBody": "Sent with a forged From header.",
            "Headers": [
                {
                    "Name": "Received-SPF",
                    "Value": (
                        "Pass (sender SPF authorized) identity=mailfrom; "
                        "envelope-from=attacker@attacker.test"
                    ),
                }
            ],
        }

        response = self.client.post(
            reverse("postmark_webhook"),
            data=json.dumps(data),
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 200)
        self.assertFalse(models.Post.objects.exists())
        self.assertEqual(len(mail.outbox), 0)

    def test_postmark_webhook_requires_one_unambiguous_mailfrom_pass(self):
        self.user.is_premium = False
        self.user.save(update_fields=["is_premium"])
        passed = self.spf_pass(self.user.email)["Value"]
        failed = passed.replace("Pass", "Fail")
        for results in (
            [],
            [failed],
            [passed, failed],
            [failed, passed],
            [passed.replace("Pass", "Passing")],
            [passed.replace("identity=mailfrom; ", "")],
            [passed.replace("identity=mailfrom", "identity=helo")],
            [passed + "; identity=helo"],
            [passed.replace("alice@", "Alice@")],
            [passed.replace("alice@example.com", '"alice@example.com')],
        ):
            with self.subTest(results=results):
                response = self.client.post(
                    reverse("postmark_webhook"),
                    data={
                        "From": self.user.email,
                        "To": f"post@{self.user.username}.{settings.CANONICAL_HOST}",
                        "Subject": "Test Post",
                        "TextBody": "Test body",
                        "Headers": [
                            {"Name": "Received-SPF", "Value": value}
                            for value in results
                        ],
                    },
                    content_type="application/json",
                )
                self.assertEqual(response.status_code, 200)
                self.assertEqual(len(mail.outbox), 0)
                self.assertFalse(models.Post.objects.exists())

    def test_postmark_webhook_create_post_success(self):
        data = {
            "From": "alice@example.com",
            "To": f"post@{self.user.username}.{settings.CANONICAL_HOST}",
            "Subject": "My New Post",
            "TextBody": "This is the content of my new post.",
            "Headers": [self.spf_pass(self.user.email)],
        }

        response = self.client.post(
            reverse("postmark_webhook"),
            data=json.dumps(data),
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 200)
        self.assertTrue(models.Post.objects.filter(title="My New Post").exists())

        post = models.Post.objects.get(title="My New Post")
        self.assertEqual(post.owner, self.user)
        self.assertEqual(post.body, "This is the content of my new post.")
        self.assertIsNotNone(post.published_at)

        # check that a reply email was sent
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ["alice@example.com"])
        self.assertIn(post.slug, mail.outbox[0].body)

    def test_postmark_webhook_sanitizes_text(self):
        data = {
            "FromFull": {"Email": "alice\ud835@example.com"},
            "OriginalRecipient": (
                f"post\udc00@{self.user.username}.{settings.CANONICAL_HOST}"
            ),
            "Subject": "My\ud835 New Post",
            "TextBody": "before\x00control\udc00surrogate",
            "Headers": [
                {
                    "Name": "message-id\ud835",
                    "Value": "<message\udc00@example.com>",
                },
                self.spf_pass(self.user.email),
            ],
        }

        response = self.client.post(
            reverse("postmark_webhook"),
            data=json.dumps(data),
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 200)
        post = models.Post.objects.get()
        self.assertEqual(post.title, "My New Post")
        self.assertEqual(post.body, "before controlsurrogate")
        self.assertEqual(
            mail.outbox[0].extra_headers["In-Reply-To"],
            "<message@example.com>",
        )

    def test_postmark_webhook_nonexistent_user(self):
        data = {
            "From": "nonexistent@example.com",
            "To": f"post@{self.user.username}.{settings.CANONICAL_HOST}",
            "Subject": "Test Post",
            "TextBody": "This is the body of the test post.",
            "Headers": [self.spf_pass("nonexistent@example.com")],
        }

        response = self.client.post(
            reverse("postmark_webhook"),
            data=json.dumps(data),
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 200)
        self.assertFalse(models.Post.objects.exists())
        self.assertEqual(len(mail.outbox), 0)

    def test_postmark_webhook_reply_email_contains_post_url(self):
        data = {
            "From": "alice@example.com",
            "To": f"post@{self.user.username}.{settings.CANONICAL_HOST}",
            "Subject": "Test Post",
            "TextBody": "This is the body of the test post.",
            "Headers": [self.spf_pass(self.user.email)],
        }

        response = self.client.post(
            reverse("postmark_webhook"),
            data=json.dumps(data),
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 200)
        post = models.Post.objects.first()

        self.assertEqual(len(mail.outbox), 1)
        expected_url = scheme.get_protocol() + post.get_proper_url()
        self.assertIn(expected_url, mail.outbox[0].body)

    def test_postmark_webhook_create_draft_success(self):
        data = {
            "From": "alice@example.com",
            "To": f"draft@{self.user.username}.{settings.CANONICAL_HOST}",
            "Subject": "My Draft Post",
            "TextBody": "This is the content of my draft post.",
            "Headers": [self.spf_pass(f'"{self.user.email}"')],
        }

        response = self.client.post(
            reverse("postmark_webhook"),
            data=json.dumps(data),
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 200)
        self.assertTrue(models.Post.objects.filter(title="My Draft Post").exists())

        post = models.Post.objects.get(title="My Draft Post")
        self.assertEqual(post.owner, self.user)
        self.assertEqual(post.body, "This is the content of my draft post.")
        self.assertIsNone(post.published_at)

        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ["alice@example.com"])
        self.assertIn(post.slug, mail.outbox[0].body)

    def test_postmark_webhook_uses_structured_sender_and_original_recipient(self):
        original_recipient = f"draft@{self.user.username}.{settings.CANONICAL_HOST}"
        data = {
            "From": "alice@example.com",
            "FromName": "Alice",
            "FromFull": {
                "Email": "alice@example.com",
                "Name": "Alice",
            },
            "To": f'"Mataroa Blog" <{original_recipient}>',
            "ToFull": [
                {
                    "Email": original_recipient,
                    "Name": "Mataroa Blog",
                }
            ],
            "OriginalRecipient": original_recipient,
            "Subject": "Production-shaped Post",
            "TextBody": "Created from a realistic Postmark payload.",
            "Headers": [self.spf_pass(f"<{self.user.email}>")],
        }

        response = self.client.post(
            reverse("postmark_webhook"),
            data=json.dumps(data),
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 200)
        post = models.Post.objects.get(title="Production-shaped Post")
        self.assertEqual(post.owner, self.user)
        self.assertEqual(post.body, "Created from a realistic Postmark payload.")
        self.assertIsNone(post.published_at)
        self.assertEqual(mail.outbox[0].to, ["alice@example.com"])

    def test_postmark_webhook_shared_email_uses_original_recipient(self):
        second_blog = models.User.objects.create(
            username="second", email=self.user.email, is_premium=True
        )
        response = self.client.post(
            reverse("postmark_webhook"),
            data={
                "From": self.user.email,
                "To": f"draft@{self.user.username}.{settings.CANONICAL_HOST}",
                "OriginalRecipient": f"post@{second_blog.username}.{settings.CANONICAL_HOST}",
                "Subject": "Second blog post",
                "TextBody": "For the second blog only.",
                "Headers": [self.spf_pass(self.user.email)],
            },
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 200)
        post = models.Post.objects.get()
        self.assertEqual(post.owner, second_blog)
        self.assertIsNotNone(post.published_at)
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn(post.get_proper_url(), mail.outbox[0].body)

    def test_postmark_webhook_ignores_invalid_recipients_before_premium_reply(self):
        self.user.is_premium = False
        self.user.save(update_fields=["is_premium"])
        for recipient in (
            f"other@alice.{settings.CANONICAL_HOST}",
            f"post@alice.{settings.CANONICAL_HOST}.example.com",
            f"draft@unknown.{settings.CANONICAL_HOST}",
        ):
            with self.subTest(recipient=recipient):
                response = self.client.post(
                    reverse("postmark_webhook"),
                    data={
                        "From": self.user.email,
                        "To": recipient,
                        "Subject": "Wrong recipient",
                        "TextBody": "Ignore this message.",
                        "Headers": [self.spf_pass(self.user.email)],
                    },
                    content_type="application/json",
                )
                self.assertEqual(response.status_code, 200)
                self.assertFalse(models.Post.objects.exists())
                self.assertEqual(len(mail.outbox), 0)

    def test_postmark_webhook_cannot_post_to_another_users_blog(self):
        bob = models.User.objects.create(username="bob", email="bob@example.com")

        data = {
            "From": "alice@example.com",
            "To": f"post@{bob.username}.{settings.CANONICAL_HOST}",
            "Subject": "Trying to Post to Bob's Blog",
            "TextBody": "This should not be allowed.",
            "Headers": [self.spf_pass(self.user.email)],
        }

        response = self.client.post(
            reverse("postmark_webhook"),
            data=json.dumps(data),
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 200)
        # no post created
        self.assertFalse(models.Post.objects.exists())
        # no email sent
        self.assertEqual(len(mail.outbox), 0)

    def test_postmark_webhook_non_premium_user_cannot_post(self):
        """Non-premium users should receive a subscribe email instead of creating a post."""
        non_premium_user = models.User.objects.create(
            username="freemium", email="freemium@example.com", is_premium=False
        )

        data = {
            "From": "freemium@example.com",
            "To": f"post@{non_premium_user.username}.{settings.CANONICAL_HOST}",
            "Subject": "My Post Attempt",
            "TextBody": "This should not create a post.",
            "Headers": [self.spf_pass(non_premium_user.email)],
        }

        response = self.client.post(
            reverse("postmark_webhook"),
            data=json.dumps(data),
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 200)
        # no post created
        self.assertFalse(models.Post.objects.exists())
        # subscribe to premium email sent
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ["freemium@example.com"])
        self.assertIn("premium feature", mail.outbox[0].body.lower())
        self.assertIn("https://mataroa.blog/billing/overview/", mail.outbox[0].body)

    def test_postmark_webhook_non_premium_user_cannot_create_draft(self):
        """Sharing an email with a premium blog does not grant premium features."""
        non_premium_user = models.User.objects.create(
            username="freemium", email=self.user.email, is_premium=False
        )

        data = {
            "From": non_premium_user.email,
            "To": f"draft@{non_premium_user.username}.{settings.CANONICAL_HOST}",
            "Subject": "My Draft Attempt",
            "TextBody": "This should not create a draft.",
            "Headers": [self.spf_pass(non_premium_user.email)],
        }

        response = self.client.post(
            reverse("postmark_webhook"),
            data=json.dumps(data),
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 200)
        # no post created
        self.assertFalse(models.Post.objects.exists())
        # subscribe to premium email sent
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, [non_premium_user.email])
        self.assertIn("premium feature", mail.outbox[0].body.lower())
