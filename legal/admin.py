from django.contrib import admin
from django.utils import timezone

from .models import (
    AccountDeletionConfirmation,
    AgreementAcceptance,
    AgreementType,
    CopyrightComplaint,
    LegalDocument,
    RightsRequest,
    UserLegalPreference,
)
from .services import publish_document


@admin.register(AgreementType)
class AgreementTypeAdmin(admin.ModelAdmin):
    list_display = ("name", "code", "registration_required", "checkout_required", "is_active", "sort_order")
    list_filter = ("registration_required", "checkout_required", "is_active")
    search_fields = ("name", "code", "description")
    prepopulated_fields = {"code": ("name",)}
    list_editable = ("registration_required", "checkout_required", "is_active", "sort_order")


@admin.register(LegalDocument)
class LegalDocumentAdmin(admin.ModelAdmin):
    list_display = ("title", "document_type", "version", "is_published", "published_at", "updated_at")
    list_filter = ("document_type", "is_published")
    search_fields = ("title", "version", "summary", "content")
    save_as = True
    actions = ["publish_selected"]
    fieldsets = (
        (None, {"fields": ("document_type", "version", "title", "summary")}),
        ("Agreement text", {"fields": ("content",)}),
        ("Publication", {"fields": ("is_published", "published_at")}),
        ("Timestamps", {"fields": ("created_at", "updated_at"), "classes": ("collapse",)}),
    )
    readonly_fields = ("created_at", "updated_at")

    def get_readonly_fields(self, request, obj=None):
        if obj and obj.is_published:
            return (
                "document_type",
                "version",
                "title",
                "summary",
                "content",
                "is_published",
                "published_at",
                "created_at",
                "updated_at",
            )
        return self.readonly_fields

    @admin.action(description="Publish selected draft agreements")
    def publish_selected(self, request, queryset):
        published = 0
        for document in queryset.filter(is_published=False):
            publish_document(document)
            published += 1
        self.message_user(request, f"Published {published} agreement version(s).")

    def save_model(self, request, obj, form, changing):
        if obj.is_published and not obj.published_at:
            obj.published_at = timezone.now()
        obj.full_clean()
        super().save_model(request, obj, form, changing)


@admin.register(AgreementAcceptance)
class AgreementAcceptanceAdmin(admin.ModelAdmin):
    list_display = ("user", "accepted_title", "accepted_version", "status", "source", "accepted_at")
    list_filter = ("status", "source", "document__document_type")
    search_fields = ("user__email", "user__username", "accepted_title", "content_hash")
    date_hierarchy = "accepted_at"
    actions = ["revoke_selected"]
    readonly_fields = (
        "user",
        "document",
        "accepted_version",
        "accepted_title",
        "content_hash",
        "accepted_at",
        "status",
        "source",
        "ip_address",
        "user_agent",
        "revoked_at",
    )

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    @admin.action(description="Revoke selected acceptances")
    def revoke_selected(self, request, queryset):
        updated = queryset.filter(status=AgreementAcceptance.Status.ACCEPTED).update(
            status=AgreementAcceptance.Status.REVOKED, revoked_at=timezone.now()
        )
        self.message_user(request, f"Revoked {updated} acceptance(s).")


@admin.register(UserLegalPreference)
class UserLegalPreferenceAdmin(admin.ModelAdmin):
    list_display = ("user", "analytics_cookies", "marketing_cookies", "marketing_emails", "updated_at")
    search_fields = ("user__email", "user__username")
    readonly_fields = (
        "user",
        "analytics_cookies",
        "marketing_cookies",
        "marketing_emails",
        "cookie_policy_version",
        "cookie_choice_recorded_at",
        "updated_at",
    )

    def has_add_permission(self, request):
        return False


@admin.register(CopyrightComplaint)
class CopyrightComplaintAdmin(admin.ModelAdmin):
    list_display = ("affected_work", "complainant_name", "status", "movie", "submitted_at", "reviewed_at")
    list_filter = ("status", "role")
    search_fields = ("affected_work", "complainant_name", "complainant_email", "content_url")
    list_select_related = ("movie",)
    readonly_fields = (
        "complainant_name",
        "complainant_email",
        "role",
        "affected_work",
        "content_url",
        "original_work_url",
        "rights_details",
        "good_faith",
        "accurate",
        "authorized",
        "signature",
        "submitted_at",
        "ip_address",
        "user_agent",
    )
    actions = ["mark_in_review"]

    def save_model(self, request, obj, form, changing):
        if obj.status != obj.Status.NEW and not obj.reviewed_at:
            obj.reviewed_at = timezone.now()
        super().save_model(request, obj, form, changing)

    @admin.action(description="Mark selected complaints as under review")
    def mark_in_review(self, request, queryset):
        updated = queryset.filter(status=CopyrightComplaint.Status.NEW).update(
            status=CopyrightComplaint.Status.IN_REVIEW, reviewed_at=timezone.now()
        )
        self.message_user(request, f"Marked {updated} complaint(s) as under review.")


@admin.register(RightsRequest)
class RightsRequestAdmin(admin.ModelAdmin):
    list_display = ("kind", "email", "status", "submitted_at", "reviewed_at")
    list_filter = ("kind", "status")
    search_fields = ("name", "email", "payment_reference", "details")
    readonly_fields = (
        "user",
        "name",
        "email",
        "kind",
        "payment_reference",
        "details",
        "submitted_at",
        "ip_address",
        "user_agent",
    )
    actions = ["mark_in_review"]

    def save_model(self, request, obj, form, changing):
        if obj.status != obj.Status.NEW and not obj.reviewed_at:
            obj.reviewed_at = timezone.now()
        super().save_model(request, obj, form, changing)

    @admin.action(description="Mark selected requests as under review")
    def mark_in_review(self, request, queryset):
        updated = queryset.filter(status=RightsRequest.Status.NEW).update(
            status=RightsRequest.Status.IN_REVIEW, reviewed_at=timezone.now()
        )
        self.message_user(request, f"Marked {updated} request(s) as under review.")


@admin.register(AccountDeletionConfirmation)
class AccountDeletionConfirmationAdmin(admin.ModelAdmin):
    list_display = ("user", "confirmed_at", "completed_at")
    search_fields = ("user__username", "user__email")
    readonly_fields = ("user", "confirmed_at", "completed_at", "ip_address", "user_agent")

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
