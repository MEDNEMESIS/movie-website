import hashlib

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.utils import timezone


class AgreementType(models.Model):
    code = models.SlugField(unique=True)
    name = models.CharField(max_length=120)
    description = models.CharField(max_length=255, blank=True)
    registration_required = models.BooleanField(default=False)
    checkout_required = models.BooleanField(default=False)
    is_active = models.BooleanField(default=True)
    sort_order = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["sort_order", "name"]

    def __str__(self):
        return self.name


class LegalDocument(models.Model):
    document_type = models.ForeignKey(AgreementType, on_delete=models.PROTECT, related_name="documents")
    version = models.CharField(max_length=32)
    title = models.CharField(max_length=200)
    summary = models.CharField(max_length=300, blank=True)
    content = models.TextField(help_text="Plain text with Markdown-style headings and bullet lists.")
    is_published = models.BooleanField(default=False)
    published_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["document_type__sort_order", "-published_at", "-pk"]
        constraints = [
            models.UniqueConstraint(fields=["document_type", "version"], name="unique_legal_document_version")
        ]

    def __str__(self):
        return f"{self.title} v{self.version}"

    @property
    def content_hash(self):
        return hashlib.sha256(self.content.encode("utf-8")).hexdigest()

    def clean(self):
        super().clean()
        if self.is_published and not self.published_at:
            raise ValidationError({"published_at": "Set a publication date before publishing."})
        if self.is_published and not self.content.strip():
            raise ValidationError({"content": "A published agreement must have content."})

    def save(self, *args, **kwargs):
        if not self._state.adding and self.is_published:
            previous = (
                type(self)
                .objects.filter(pk=self.pk)
                .values("document_type_id", "version", "title", "summary", "content", "is_published", "published_at")
                .first()
            )
            if previous and previous["is_published"] and any(
                previous[field] != value
                for field, value in {
                    "document_type_id": self.document_type_id,
                    "version": self.version,
                    "title": self.title,
                    "summary": self.summary,
                    "content": self.content,
                    "published_at": self.published_at,
                }.items()
            ):
                raise ValidationError("Published agreements are immutable. Use Save as new to create a revised version.")
        super().save(*args, **kwargs)


class AgreementAcceptance(models.Model):
    class Status(models.TextChoices):
        ACCEPTED = "accepted", "Accepted"
        REVOKED = "revoked", "Revoked"

    class Source(models.TextChoices):
        REGISTRATION = "registration", "Registration"
        LOGIN = "login", "Updated agreements"
        CHECKOUT = "checkout", "Premium checkout"
        PROFILE = "profile", "Profile"
        ADMIN = "admin", "Administrator"

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="legal_acceptances")
    document = models.ForeignKey(LegalDocument, on_delete=models.PROTECT, related_name="acceptances")
    accepted_version = models.CharField(max_length=32)
    accepted_title = models.CharField(max_length=200)
    content_hash = models.CharField(max_length=64)
    accepted_at = models.DateTimeField(default=timezone.now)
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.ACCEPTED)
    source = models.CharField(max_length=20, choices=Source.choices, default=Source.REGISTRATION)
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    user_agent = models.CharField(max_length=255, blank=True)
    revoked_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-accepted_at"]
        constraints = [
            models.UniqueConstraint(fields=["user", "document"], name="unique_user_agreement_acceptance")
        ]
        indexes = [models.Index(fields=["user", "status"])]

    def __str__(self):
        return f"{self.user} accepted {self.accepted_title} v{self.accepted_version}"


class UserLegalPreference(models.Model):
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="legal_preferences")
    analytics_cookies = models.BooleanField(default=False)
    marketing_cookies = models.BooleanField(default=False)
    marketing_emails = models.BooleanField(default=False)
    cookie_policy_version = models.CharField(max_length=32, blank=True)
    cookie_choice_recorded_at = models.DateTimeField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"Legal preferences for {self.user}"


class CopyrightComplaint(models.Model):
    class Status(models.TextChoices):
        NEW = "new", "New"
        IN_REVIEW = "in_review", "Under review"
        ACTIONED = "actioned", "Content actioned"
        REJECTED = "rejected", "Not upheld"
        RESOLVED = "resolved", "Resolved"

    class Role(models.TextChoices):
        OWNER = "owner", "Rights owner"
        AGENT = "agent", "Authorized agent"

    movie = models.ForeignKey("catalog.Movie", on_delete=models.SET_NULL, null=True, blank=True, related_name="copyright_complaints")
    complainant_name = models.CharField(max_length=150)
    complainant_email = models.EmailField()
    role = models.CharField(max_length=12, choices=Role.choices, default=Role.OWNER)
    affected_work = models.CharField(max_length=255)
    content_url = models.URLField()
    original_work_url = models.URLField(blank=True)
    rights_details = models.TextField()
    good_faith = models.BooleanField(default=False)
    accurate = models.BooleanField(default=False)
    authorized = models.BooleanField(default=False)
    signature = models.CharField(max_length=150)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.NEW)
    resolution_notes = models.TextField(blank=True)
    submitted_at = models.DateTimeField(auto_now_add=True)
    reviewed_at = models.DateTimeField(null=True, blank=True)
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    user_agent = models.CharField(max_length=255, blank=True)

    class Meta:
        ordering = ["-submitted_at"]
        verbose_name = "copyright complaint"

    def __str__(self):
        return f"Copyright complaint: {self.affected_work}"


class RightsRequest(models.Model):
    class Kind(models.TextChoices):
        ACCESS = "access", "Data access"
        CORRECTION = "correction", "Data correction"
        DELETION = "deletion", "Data deletion"
        OBJECTION = "objection", "Objection or restriction"
        REFUND = "refund", "Refund review"
        OTHER = "other", "Other privacy or payment request"

    class Status(models.TextChoices):
        NEW = "new", "New"
        IN_REVIEW = "in_review", "Under review"
        COMPLETED = "completed", "Completed"
        REJECTED = "rejected", "Not upheld"

    user = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="rights_requests")
    name = models.CharField(max_length=150)
    email = models.EmailField()
    kind = models.CharField(max_length=16, choices=Kind.choices, default=Kind.ACCESS)
    payment_reference = models.CharField(max_length=64, blank=True)
    details = models.TextField()
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.NEW)
    resolution_notes = models.TextField(blank=True)
    submitted_at = models.DateTimeField(auto_now_add=True)
    reviewed_at = models.DateTimeField(null=True, blank=True)
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    user_agent = models.CharField(max_length=255, blank=True)

    class Meta:
        ordering = ["-submitted_at"]
        verbose_name = "rights or refund request"

    def __str__(self):
        return f"{self.get_kind_display()} request from {self.email}"


class AccountDeletionConfirmation(models.Model):
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="deletion_confirmation")
    confirmed_at = models.DateTimeField(default=timezone.now)
    completed_at = models.DateTimeField(default=timezone.now)
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    user_agent = models.CharField(max_length=255, blank=True)

    def __str__(self):
        return f"Account deletion confirmed by {self.user}"
