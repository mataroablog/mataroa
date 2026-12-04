import io
import json
import urllib.error
from unittest import mock

from django.test import TestCase, override_settings
from django.urls import reverse

from main import models

CONNECT_URL = "https://app.dodomain.io/connect/dd_sess_abc"


def fake_response(body):
    return io.BytesIO(json.dumps(body).encode())


def http_error(code):
    return urllib.error.HTTPError(
        "https://app.dodomain.io/api/v1/sessions", code, "error", {}, io.BytesIO(b"{}")
    )


@override_settings(CUSTOM_DOMAIN_IP="203.0.113.7", DODOMAIN_SECRET_KEY=None)
class DodomainDisabledTestCase(TestCase):
    def setUp(self):
        self.user = models.User.objects.create(
            username="alice", custom_domain="blog.example.com"
        )
        self.client.force_login(self.user)

    def test_no_button_without_key(self):
        response = self.client.get(reverse("user_update"))
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "doDomain")

    def test_connect_not_found_without_key(self):
        with mock.patch("main.dodomain.urllib.request.urlopen") as urlopen:
            response = self.client.post(reverse("custom_domain_connect"))
        self.assertEqual(response.status_code, 404)
        urlopen.assert_not_called()


@override_settings(CUSTOM_DOMAIN_IP=None, DODOMAIN_SECRET_KEY="dd_sk_test")
class DodomainNoIpTestCase(TestCase):
    def test_connect_not_found_without_ip(self):
        user = models.User.objects.create(
            username="alice", custom_domain="blog.example.com"
        )
        self.client.force_login(user)
        response = self.client.post(reverse("custom_domain_connect"))
        self.assertEqual(response.status_code, 404)


@override_settings(CUSTOM_DOMAIN_IP="203.0.113.7", DODOMAIN_SECRET_KEY="dd_sk_test")
class DodomainTestCase(TestCase):
    def setUp(self):
        self.user = models.User.objects.create(
            username="alice", custom_domain="blog.example.com"
        )
        self.client.force_login(self.user)

    def test_button_shown(self):
        response = self.client.get(reverse("user_update"))
        self.assertContains(response, reverse("custom_domain_connect"))
        self.assertContains(response, "Check DNS with doDomain")

    def test_button_hidden_without_saved_domain(self):
        self.user.custom_domain = None
        self.user.save()
        response = self.client.get(reverse("user_update"))
        self.assertNotContains(response, "doDomain")

    def test_connect_requires_login(self):
        self.client.logout()
        response = self.client.post(reverse("custom_domain_connect"))
        self.assertEqual(response.status_code, 302)
        self.assertIn("login", response.url)

    def test_connect_requires_post(self):
        response = self.client.get(reverse("custom_domain_connect"))
        self.assertEqual(response.status_code, 405)

    def test_connect_without_saved_domain(self):
        self.user.custom_domain = None
        self.user.save()
        response = self.client.post(reverse("custom_domain_connect"))
        self.assertEqual(response.status_code, 404)

    @mock.patch("main.dodomain.urllib.request.urlopen")
    def test_connect_redirects(self, urlopen):
        urlopen.return_value = fake_response({"connectUrl": CONNECT_URL})
        response = self.client.post(reverse("custom_domain_connect"))
        self.assertRedirects(response, CONNECT_URL, fetch_redirect_response=False)

        request = urlopen.call_args.args[0]
        self.assertEqual(request.full_url, "https://app.dodomain.io/api/v1/sessions")
        self.assertEqual(request.get_header("Authorization"), "Bearer dd_sk_test")
        body = json.loads(request.data)
        self.assertEqual(body["domain"], "blog.example.com")
        self.assertEqual(
            body["records"], [{"type": "A", "host": "@", "value": "203.0.113.7"}]
        )
        self.assertTrue(body["returnUrl"].endswith(reverse("user_update")))
        self.assertEqual(set(body), {"domain", "records", "returnUrl"})

    @mock.patch("main.dodomain.urllib.request.urlopen")
    def test_connect_quota_error(self, urlopen):
        urlopen.side_effect = http_error(402)
        response = self.client.post(reverse("custom_domain_connect"), follow=True)
        self.assertRedirects(response, reverse("user_update"))
        self.assertContains(response, "connection limit")
        self.assertNotContains(response, "dd_sk_test")

    @mock.patch("main.dodomain.urllib.request.urlopen")
    def test_connect_rate_limit_error(self, urlopen):
        urlopen.side_effect = http_error(429)
        response = self.client.post(reverse("custom_domain_connect"), follow=True)
        self.assertContains(response, "try again in a minute")

    @mock.patch("main.dodomain.urllib.request.urlopen")
    def test_connect_rejected_domain(self, urlopen):
        urlopen.side_effect = http_error(400)
        response = self.client.post(reverse("custom_domain_connect"), follow=True)
        self.assertContains(response, "did not accept this domain")

    @mock.patch("main.dodomain.urllib.request.urlopen")
    def test_connect_network_error(self, urlopen):
        urlopen.side_effect = urllib.error.URLError("unreachable")
        response = self.client.post(reverse("custom_domain_connect"), follow=True)
        self.assertContains(response, "Could not reach doDomain")

    @mock.patch("main.dodomain.urllib.request.urlopen")
    def test_connect_unexpected_response(self, urlopen):
        urlopen.return_value = fake_response({"connectUrl": "http://evil.example"})
        response = self.client.post(reverse("custom_domain_connect"), follow=True)
        self.assertContains(response, "unexpected response")
