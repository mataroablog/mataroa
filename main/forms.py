from django import forms
from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.forms import PasswordResetForm as DjPasswordResetForm
from django.contrib.auth.forms import UserCreationForm as DjUserCreationForm
from django.core import validators as dj_validators
from django.core.files.base import ContentFile

from main import models, text_processing


class OnboardForm(forms.ModelForm):
    class Meta:
        model = models.Onboard
        fields = []


class UserCreationForm(DjUserCreationForm):
    class Meta:
        model = get_user_model()
        fields = ["username", "email"]


class PasswordResetForm(DjPasswordResetForm):
    def save(self, **kwargs):
        # Do not derive reset-link hosts from a blog or a supplied Host header.
        kwargs["domain_override"] = settings.CANONICAL_HOST
        return super().save(**kwargs)


class NotificationForm(forms.ModelForm):
    class Meta:
        model = models.Notification
        fields = ["email"]


class MultipleFileInput(forms.ClearableFileInput):
    allow_multiple_selected = True


class MultipleFileField(forms.FileField):
    def __init__(self, *args, **kwargs):
        kwargs.setdefault("widget", MultipleFileInput())
        super().__init__(*args, **kwargs)

    def clean(self, data, initial=None):
        single_file_clean = super().clean
        if isinstance(data, list | tuple):
            result = [single_file_clean(d, initial) for d in data]
        else:
            result = single_file_clean(data, initial)
        return result


class UploadTextFilesForm(forms.Form):
    file = MultipleFileField()


class UploadImagesForm(forms.Form):
    max_file_size = 1_100_000

    file = MultipleFileField(
        validators=[
            dj_validators.FileExtensionValidator(
                [
                    "jpeg",
                    "jpg",
                    "png",
                    "svg",
                    "gif",
                    "webp",
                    "tiff",
                    "tif",
                    "bmp",
                    "jxl",
                ]
            )
        ],
    )

    def clean_file(self):
        files = self.cleaned_data["file"]
        for i, upload in enumerate(files):
            if upload.size > self.max_file_size:
                raise forms.ValidationError("File too big. Limit is 1MB.")
            if upload.name.casefold().endswith(".svg"):
                try:
                    data = text_processing.strip_svg_scripts(upload.read())
                except ValueError as exc:
                    raise forms.ValidationError("Invalid SVG file.") from exc
                if len(data) > self.max_file_size:
                    raise forms.ValidationError("File too big. Limit is 1MB.")
                files[i] = ContentFile(data, name=upload.name)
        return files


class ResetAPIKeyForm(forms.Form):
    """Reset user's api_key field."""


class APIDateField(forms.DateField):
    """Validate JSON date values before Django parses them."""

    def to_python(self, value):
        if value is not None and not isinstance(value, str):
            raise forms.ValidationError(self.error_messages["invalid"], code="invalid")
        return super().to_python(value)


class APIPost(forms.Form):
    """Form for Post resource when accessed from the API."""

    title = forms.CharField(max_length=300, required=False)
    slug = forms.SlugField(max_length=300, required=False)
    body = forms.CharField(widget=forms.Textarea, required=False)
    published_at = APIDateField(required=False)


class APIPage(forms.Form):
    """Form for Page resource when accessed from the API."""

    title = forms.CharField(max_length=300, required=False)
    slug = forms.SlugField(max_length=300, required=False)
    body = forms.CharField(widget=forms.Textarea, required=False)
    is_hidden = forms.BooleanField(required=False)


class ModerationPostFilterForm(forms.Form):
    q = forms.CharField(label="Search posts", max_length=200, required=False)
    start = forms.DateField(
        label="Created from",
        required=False,
        widget=forms.DateInput(attrs={"type": "date"}),
    )
    end = forms.DateField(
        label="Created through",
        required=False,
        widget=forms.DateInput(attrs={"type": "date"}),
    )
    status = forms.ChoiceField(
        required=False,
        choices=[
            ("", "All posts"),
            ("published", "Published"),
            ("draft", "Drafts"),
            ("scheduled", "Scheduled"),
        ],
    )
    view = forms.ChoiceField(
        required=False,
        choices=[
            ("sample", "12 samples across history"),
            ("newest", "Browse newest first"),
            ("oldest", "Browse oldest first"),
            ("edited", "Browse recently edited"),
        ],
    )

    def clean(self):
        cleaned = super().clean()
        if (
            cleaned.get("start")
            and cleaned.get("end")
            and cleaned["start"] > cleaned["end"]
        ):
            raise forms.ValidationError(
                "The start date must be on or before the end date."
            )
        return cleaned


class ModerationBrandForm(forms.ModelForm):
    class Meta:
        model = models.ModerationBrand
        fields = ["name", "keywords", "official_domains", "enabled"]
        labels = {"keywords": "Additional keywords"}
        help_texts = {
            "name": "The name is always included in searches.",
            "keywords": "Comma-separated literal phrases. Letter case is ignored.",
            "official_domains": "Comma-separated hosts to exclude from link evidence, including their subdomains.",
        }

    def clean_name(self):
        name = self.cleaned_data["name"]
        if (
            models.ModerationBrand.objects.exclude(pk=self.instance.pk)
            .filter(name__iexact=name)
            .exists()
        ):
            raise forms.ValidationError("This brand is already on the watchlist.")
        return name

    def clean_keywords(self):
        return ", ".join(
            dict.fromkeys(
                s.strip().lower()
                for s in self.cleaned_data["keywords"].split(",")
                if s.strip()
            )
        )

    def clean_official_domains(self):
        domains = []
        for item in self.cleaned_data["official_domains"].split(","):
            if item.strip():
                host = item.strip().lower().rstrip(".").removeprefix("www.")
                dj_validators.validate_domain_name(host)
                domains.append(host)
        return ", ".join(dict.fromkeys(domains))
