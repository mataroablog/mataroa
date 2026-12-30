from unittest.mock import patch
from xml.etree import ElementTree

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse

from main import models


class ImageCreateTestCase(TestCase):
    def setUp(self):
        self.user = models.User.objects.create(username="alice")
        self.client.force_login(self.user)

    def test_image_upload(self):
        with open("main/tests/testdata/vulf.jpeg", "rb") as fp:
            self.client.post(reverse("image_list"), {"file": fp})
            self.assertTrue(models.Image.objects.filter(name="vulf").exists())
            self.assertEqual(models.Image.objects.get(name="vulf").extension, "jpeg")
            self.assertIsNotNone(models.Image.objects.get(name="vulf").slug)

    def test_svg_upload_strips_scripts_and_preserves_drawing(self):
        svg = SimpleUploadedFile(
            "drawing.SVG",
            b'<svg xmlns="http://www.w3.org/2000/svg" onload="example()" viewBox="0 0 10 10">'
            b"<g><script>example()</script><foreignObject><div/></foreignObject>"
            b'<circle r="5" onclick="example()"/></g></svg>',
        )
        response = self.client.post(reverse("image_list"), {"file": svg})
        self.assertEqual(response.status_code, 302)
        image = self.user.image_set.get()
        self.assertEqual(image.extension, "svg")
        root = ElementTree.fromstring(image.data)
        ns = "{http://www.w3.org/2000/svg}"
        self.assertEqual(
            [e.tag for e in root.iter()], [ns + "svg", ns + "g", ns + "circle"]
        )
        self.assertEqual(root.attrib, {"viewBox": "0 0 10 10"})
        self.assertEqual(root[0][0].attrib, {"r": "5"})

    def test_svg_upload_strips_javascript_links(self):
        svg = SimpleUploadedFile(
            "links.svg",
            b'<svg xmlns:xlink="http://www.w3.org/1999/xlink">'
            b'<a href="JavaScript:example()"/><a xlink:href="java&#10;script:example()"/>'
            b'<use xlink:href="#drawing"/></svg>',
        )
        response = self.client.post(reverse("image_list"), {"file": svg})
        self.assertEqual(response.status_code, 302)
        root = ElementTree.fromstring(self.user.image_set.get().data)
        self.assertEqual(root[0].attrib, {})
        self.assertEqual(root[1].attrib, {})
        self.assertEqual(root[2].get("{http://www.w3.org/1999/xlink}href"), "#drawing")

    def test_invalid_svg_rejects_entire_upload(self):
        for data in (b"<svg", b"<html/>", b"<!DOCTYPE svg><svg/>"):
            with self.subTest(data=data):
                files = [
                    SimpleUploadedFile("first.png", b"existing"),
                    SimpleUploadedFile("invalid.svg", data),
                ]
                response = self.client.post(reverse("image_list"), {"file": files})
                self.assertContains(response, "Invalid SVG file.")
                self.assertFalse(self.user.image_set.exists())


class ImageStorageQuotaTestCase(TestCase):
    def setUp(self):
        self.user = models.User.objects.create(username="alice")
        self.client.force_login(self.user)
        self.url = reverse("image_list")

    def test_plan_limits(self):
        for premium, grandfathered, limit_mb in [
            (False, False, 100),
            (True, False, 1000),
            (False, True, 1000),
        ]:
            with self.subTest(premium=premium, grandfathered=grandfathered):
                self.user.is_premium = premium
                self.user.is_grandfathered = grandfathered
                self.user.save()
                self.assertContains(self.client.get(self.url), f"out of {limit_mb}MB")
                with patch.object(
                    models.User,
                    "image_storage_used_bytes",
                    return_value=limit_mb * 1_000_000 - 1,
                ):
                    response = self.client.post(
                        self.url, {"file": SimpleUploadedFile("fits.png", b"x")}
                    )
                    self.assertEqual(response.status_code, 302)
                    response = self.client.post(
                        self.url,
                        {
                            "file": [
                                SimpleUploadedFile(name, b"x")
                                for name in ("a.png", "b.png")
                            ]
                        },
                    )
                    self.assertContains(response, f"Limit is {limit_mb}MB.")
                    self.assertFalse(
                        self.user.image_set.filter(name__in=["a", "b"]).exists()
                    )

    def test_over_limit_images_still_served(self):
        self.client.post(
            self.url, {"file": SimpleUploadedFile("existing.png", b"existing")}
        )
        image = self.user.image_set.get()
        self.assertEqual(self.user.image_storage_used_bytes(), len(b"existing"))
        with patch.object(
            models.User, "image_storage_used_bytes", return_value=110_000_000
        ):
            response = self.client.post(
                self.url + "?raw=true", {"file": SimpleUploadedFile("new.png", b"new")}
            )
            self.assertContains(response, "Limit is 100MB.", status_code=400)
            self.assertEqual(self.user.image_set.count(), 1)
            response = self.client.get(
                reverse("image_raw", args=(image.slug, image.extension))
            )
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.content, b"existing")


class ImageCreateAnonTestCase(TestCase):
    def test_image_upload_anon(self):
        with open("main/tests/testdata/vulf.jpeg", "rb") as fp:
            response = self.client.post(reverse("image_list"), {"file": fp})
            self.assertEqual(response.status_code, 302)
            self.assertTrue(reverse("login") in response.url)


class ImageDetailTestCase(TestCase):
    def setUp(self):
        self.user = models.User.objects.create(username="alice")
        self.client.force_login(self.user)
        with open("main/tests/testdata/vulf.jpeg", "rb") as fp:
            self.client.post(reverse("image_list"), {"file": fp})
        self.image = models.Image.objects.get(name="vulf")

    def test_image_detail(self):
        response = self.client.get(
            reverse("image_detail", args=(self.image.slug,)),
        )
        self.assertEqual(response.status_code, 200)
        self.assertInHTML("<h1>vulf</h1>", response.content.decode("utf-8"))
        self.assertContains(response, "Uploaded on")


class ImageDetailNotOwnTestCase(TestCase):
    """Tests user cannot open image detail page of another user's image."""

    def setUp(self):
        self.victim = models.User.objects.create(username="bob")
        self.client.force_login(self.victim)
        with open("main/tests/testdata/vulf.jpeg", "rb") as fp:
            self.client.post(reverse("image_list"), {"file": fp})
        self.image = models.Image.objects.get(name="vulf")
        self.client.logout()

        self.attacker = models.User.objects.create(username="alice")
        self.client.force_login(self.attacker)

    def test_image_detail_not_own(self):
        response = self.client.get(reverse("image_detail", args=(self.image.slug,)))
        self.assertEqual(response.status_code, 403)


class ImageDetailUsedByTestCase(TestCase):
    """Tests used by posts feature works."""

    def setUp(self):
        self.user = models.User.objects.create(username="alice")
        self.client.force_login(self.user)
        with open("main/tests/testdata/vulf.jpeg", "rb") as fp:
            self.client.post(reverse("image_list"), {"file": fp})
        self.image = models.Image.objects.get(name="vulf")

        self.data = {
            "title": "New post",
            "slug": "new-post",
            "body": f'This is Vulfpeck\n<img src="/images/{self.image.filename}">',
        }
        self.post = models.Post.objects.create(owner=self.user, **self.data)

    def test_image_detail(self):
        response = self.client.get(
            reverse("image_detail", args=(self.image.slug,)),
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Used by posts:")
        self.assertContains(response, "New post")


class ImageRawTestCase(TestCase):
    def setUp(self):
        self.user = models.User.objects.create(username="alice")
        self.client.force_login(self.user)
        with open("main/tests/testdata/vulf.jpeg", "rb") as fp:
            self.client.post(reverse("image_list"), {"file": fp})
        self.image = models.Image.objects.get(name="vulf")

    def test_image_raw(self):
        response = self.client.get(
            reverse("image_raw", args=(self.image.slug, self.image.extension)),
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.image.data, response.content)
        self.assertEqual(response["Content-Security-Policy"], "sandbox")

    def test_existing_svg_is_sandboxed(self):
        image = self.user.image_set.create(
            name="drawing",
            slug="drawing",
            extension="svg",
            data=b'<svg xmlns="http://www.w3.org/2000/svg"><script/></svg>',
        )
        self.client.logout()
        response = self.client.get(reverse("image_raw", args=(image.slug, "svg")))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Security-Policy"], "sandbox")
        self.assertEqual(response["Content-Type"], "image/svg+xml")


class ImageRawWrongExtTestCase(TestCase):
    def setUp(self):
        self.user = models.User.objects.create(username="alice")
        self.client.force_login(self.user)
        with open("main/tests/testdata/vulf.jpeg", "rb") as fp:
            self.client.post(reverse("image_list"), {"file": fp})
        self.image = models.Image.objects.get(name="vulf")

    def test_image_raw(self):
        response = self.client.get(
            reverse("image_raw", args=(self.image.slug, "png")),
        )
        self.assertEqual(response.status_code, 404)


class ImageRawNotFoundTestCase(TestCase):
    def setUp(self):
        self.slug = "nonexistent-slug"
        self.extension = "jpeg"

    def test_image_raw(self):
        response = self.client.get(
            reverse("image_raw", args=(self.slug, self.extension)),
        )
        self.assertEqual(response.status_code, 404)


class ImageUpdateTestCase(TestCase):
    def setUp(self):
        self.user = models.User.objects.create(username="alice")
        self.client.force_login(self.user)
        with open("main/tests/testdata/vulf.jpeg", "rb") as fp:
            self.client.post(reverse("image_list"), {"file": fp})
        self.image = models.Image.objects.get(name="vulf")

    def test_image_update(self):
        new_data = {
            "name": "new vulf",
        }
        self.client.post(reverse("image_update", args=(self.image.slug,)), new_data)
        updated_image = models.Image.objects.get(id=self.image.id)
        self.assertEqual(updated_image.name, new_data["name"])


class ImageUpdateAnonTestCase(TestCase):
    """Tests non logged in user cannot update image."""

    def setUp(self):
        self.user = models.User.objects.create(username="alice")
        self.client.force_login(self.user)
        with open("main/tests/testdata/vulf.jpeg", "rb") as fp:
            self.client.post(reverse("image_list"), {"file": fp})
        self.image = models.Image.objects.get(name="vulf")
        self.client.logout()

    def test_image_update(self):
        new_data = {
            "name": "new vulf",
        }
        self.client.post(reverse("image_update", args=(self.image.slug,)), new_data)
        image_now = models.Image.objects.get(id=self.image.id)
        self.assertEqual(image_now.name, "vulf")


class ImageUpdateNotOwnTestCase(TestCase):
    """Tests user cannot update other user's image name."""

    def setUp(self):
        self.victim = models.User.objects.create(username="bob")
        self.client.force_login(self.victim)
        with open("main/tests/testdata/vulf.jpeg", "rb") as fp:
            self.client.post(reverse("image_list"), {"file": fp})
        self.image = models.Image.objects.get(name="vulf")
        self.client.logout()

        self.attacker = models.User.objects.create(username="alice")
        self.client.force_login(self.attacker)

    def test_image_update_not_own(self):
        new_data = {
            "name": "bad vulf",
        }
        self.client.post(reverse("image_update", args=(self.image.slug,)), new_data)
        image_now = models.Image.objects.get(id=self.image.id)
        self.assertEqual(image_now.name, "vulf")


class ImageDeleteTestCase(TestCase):
    def setUp(self):
        self.user = models.User.objects.create(username="alice")
        self.client.force_login(self.user)
        with open("main/tests/testdata/vulf.jpeg", "rb") as fp:
            self.client.post(reverse("image_list"), {"file": fp})
        self.image = models.Image.objects.get(name="vulf")

    def test_image_delete(self):
        self.client.post(reverse("image_delete", args=(self.image.slug,)))
        self.assertFalse(
            models.Image.objects.filter(name="vulf", owner=self.user).exists()
        )


class ImageDeleteAnonTestCase(TestCase):
    """Tests non logged in user cannot delete image."""

    def setUp(self):
        self.user = models.User.objects.create(username="alice")
        self.client.force_login(self.user)
        with open("main/tests/testdata/vulf.jpeg", "rb") as fp:
            self.client.post(reverse("image_list"), {"file": fp})
        self.image = models.Image.objects.get(name="vulf")
        self.client.logout()

    def test_image_delete_anon(self):
        self.client.post(reverse("image_delete", args=(self.image.slug,)))
        self.assertTrue(
            models.Image.objects.filter(name="vulf", owner=self.user).exists()
        )


class ImageDeleteNotOwnTestCase(TestCase):
    """Tests user cannot delete other's image."""

    def setUp(self):
        self.victim = models.User.objects.create(username="bob")
        self.client.force_login(self.victim)
        with open("main/tests/testdata/vulf.jpeg", "rb") as fp:
            self.client.post(reverse("image_list"), {"file": fp})
        self.image = models.Image.objects.get(name="vulf")
        self.client.logout()

        self.attacker = models.User.objects.create(username="alice")
        self.client.force_login(self.attacker)

    def test_image_delete_not_own(self):
        self.client.post(reverse("image_delete", args=(self.image.slug,)))
        self.assertTrue(
            models.Image.objects.filter(name="vulf", owner=self.victim).exists()
        )
