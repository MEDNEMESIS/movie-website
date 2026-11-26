from math import ceil

from django import forms
from django.conf import settings
from django.contrib import admin, messages
from django.contrib.admin.widgets import AutocompleteSelect
from django.contrib.auth.models import User
from django.db.models import Count
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect
from django.template.response import TemplateResponse
from django.urls import path
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.utils.html import format_html
from django.views.decorators.http import require_GET, require_POST

from . import billing, bunny, pesapal
from .models import (
    CastMember,
    EmailVerification,
    Episode,
    LoginGuard,
    Movie,
    MovieDownload,
    Payment,
    Plan,
    Referral,
    ReferralProfile,
    Subscription,
    UserDevice,
    VJ,
)


class CastMemberInline(admin.TabularInline):
    model = CastMember
    extra = 2
    fields = ("name", "role", "photo", "sort_order")


class EpisodeInline(admin.TabularInline):
    model = Episode
    extra = 1
    fields = ("season", "number", "title", "runtime", "bunny_video_id", "stream_status", "encode_progress")
    readonly_fields = ("stream_status", "encode_progress")


class MovieDownloadInline(admin.TabularInline):
    model = MovieDownload
    fields = ("movie", "created_at")
    readonly_fields = ("movie", "created_at")
    extra = 0
    verbose_name_plural = "Downloads this term (delete a row to free a slot)"


class MovieAdminForm(forms.ModelForm):
    class Meta:
        model = Movie
        fields = "__all__"
        widgets = {
            "genres": forms.Textarea(attrs={"rows": 2}),
            "description": forms.Textarea(attrs={"rows": 4}),
        }


@admin.register(Movie)
class MovieAdmin(admin.ModelAdmin):
    form = MovieAdminForm
    inlines = [CastMemberInline, EpisodeInline]
    list_display = ("title", "year", "kind", "vj", "is_published", "stream_status", "encode_progress", "featured")
    list_filter = ("kind", "vj", "is_published", "stream_status", "featured", "tag_new", "tag_popular", "tag_trends")
    search_fields = ("title", "slug", "description", "bunny_video_id")
    autocomplete_fields = ("vj",)
    prepopulated_fields = {"slug": ("title",)}
    readonly_fields = ("player_preview", "encode_progress", "stream_status")
    actions = ["refresh_bunny_status"]
    fieldsets = (
        (
            "Title details",
            {
                "fields": (
                    "title",
                    "slug",
                    "year",
                    "rating",
                    "runtime",
                    "age",
                    "kind",
                    "vj",
                    "genres",
                    "description",
                    "poster",
                    "poster_file",
                    "backdrop",
                    "backdrop_file",
                    "featured",
                    "tag_new",
                    "tag_popular",
                    "tag_trends",
                    "is_published",
                )
            },
        ),
        (
            "Bunny Stream",
            {
                "fields": (
                    "bunny_video_id",
                    "bunny_library_id",
                    "stream_status",
                    "encode_progress",
                    "player_preview",
                ),
                "description": "Use the upload button below to send the video file straight from this browser to Bunny Stream. Leave bunny video id blank unless the video already exists in Bunny.",
            },
        ),
    )

    class Media:
        css = {"all": ("admin/bunny-upload.css",)}
        js = ("admin/tus.min.js", "admin/bunny-upload.js")

    def player_preview(self, obj):
        if not obj.embed_url:
            return "No Bunny video yet."
        if not obj.stream_ready:
            return f"Encoding… {obj.encode_progress}% ({obj.get_stream_status_display()})"
        return format_html(
            '<iframe src="{}" loading="lazy" style="width:100%;max-width:640px;aspect-ratio:16/9;border:0" allowfullscreen></iframe>',
            obj.embed_url,
        )

    player_preview.short_description = "Player"

    def save_model(self, request, obj, form, change):
        super().save_model(request, obj, form, change)
        if obj.bunny_video_id:
            try:
                bunny.refresh_movie(obj)
            except bunny.BunnyError as exc:
                messages.warning(request, str(exc))

    @admin.action(description="Refresh Bunny encode status")
    def refresh_bunny_status(self, request, queryset):
        updated = 0
        for movie in queryset:
            targets = [movie] if movie.bunny_video_id else []
            targets += list(movie.episodes.exclude(bunny_video_id=""))
            for target in targets:
                try:
                    bunny.refresh_movie(target)
                    updated += 1
                except bunny.BunnyError as exc:
                    messages.error(request, f"{target}: {exc}")
        messages.success(request, f"Updated {updated} title(s)/episode(s) from Bunny Stream.")

    def get_urls(self):
        urls = super().get_urls()
        custom = [
            path(
                "bunny/create-video/",
                self.admin_site.admin_view(self.bunny_create_video),
                name="catalog_movie_bunny_create_video",
            ),
            path(
                "bunny/attach/",
                self.admin_site.admin_view(self.bunny_attach),
                name="catalog_movie_bunny_attach",
            ),
            path(
                "bunny/status/",
                self.admin_site.admin_view(self.bunny_status),
                name="catalog_movie_bunny_status",
            ),
        ]
        return custom + urls

    def _bunny_payload(self, obj):
        return {
            "video_id": obj.bunny_video_id,
            "stream_status": obj.stream_status,
            "status_label": obj.get_stream_status_display(),
            "encode_progress": obj.encode_progress,
        }

    @method_decorator(require_POST)
    def bunny_create_video(self, request):
        title = (request.POST.get("title") or "").strip() or "Untitled video"
        try:
            created = bunny.create_video(title)
        except bunny.BunnyError as exc:
            return JsonResponse({"error": str(exc)}, status=502)
        video_id = created.get("guid")
        if not video_id:
            return JsonResponse({"error": "Bunny did not return a video id."}, status=502)
        try:
            credentials = bunny.upload_credentials(video_id)
        except bunny.BunnyError as exc:
            return JsonResponse({"error": str(exc)}, status=500)
        return JsonResponse(credentials)

    @method_decorator(require_POST)
    def bunny_attach(self, request):
        model = Episode if request.POST.get("type") == "episode" else Movie
        obj = get_object_or_404(model, pk=request.POST.get("pk"))
        video_id = (request.POST.get("video_id") or "").strip()
        if not video_id:
            return JsonResponse({"error": "Missing video id."}, status=400)
        obj.bunny_video_id = video_id
        obj.bunny_library_id = obj.bunny_library_id or settings.BUNNY_LIBRARY_ID
        obj.stream_status = obj.StreamStatus.UPLOADED
        obj.save(update_fields=["bunny_video_id", "bunny_library_id", "stream_status", "updated_at"])
        try:
            bunny.refresh_movie(obj)
        except bunny.BunnyError:
            pass
        return JsonResponse(self._bunny_payload(obj))

    @method_decorator(require_GET)
    def bunny_status(self, request):
        model = Episode if request.GET.get("type") == "episode" else Movie
        obj = get_object_or_404(model, pk=request.GET.get("pk"))
        if not obj.bunny_video_id:
            return JsonResponse({"error": "No Bunny video linked."}, status=404)
        try:
            bunny.refresh_movie(obj)
        except bunny.BunnyError as exc:
            return JsonResponse({"error": str(exc)}, status=502)
        return JsonResponse(self._bunny_payload(obj))


@admin.register(VJ)
class VJAdmin(admin.ModelAdmin):
    list_display = ("name", "location", "status", "is_featured", "movie_total", "user")
    list_editable = ("status", "is_featured")
    list_filter = ("status", "is_featured")
    search_fields = ("name", "slug", "location", "bio", "user__email", "user__username")
    prepopulated_fields = {"slug": ("name",)}
    readonly_fields = ("photo_preview", "created_at", "updated_at")
    actions = ["approve_vjs", "reject_vjs"]
    fieldsets = (
        (
            "VJ profile",
            {
                "fields": (
                    "user",
                    "name",
                    "slug",
                    "location",
                    "languages",
                    "bio",
                    "photo",
                    "photo_file",
                    "photo_preview",
                    "status",
                    "is_featured",
                )
            },
        ),
        ("Timestamps", {"fields": ("created_at", "updated_at")}),
    )

    def photo_preview(self, obj):
        if not obj.photo_url:
            return "No photo yet."
        return format_html(
            '<img src="{}" alt="" style="width:120px;height:120px;border-radius:50%;object-fit:cover">',
            obj.photo_url,
        )

    photo_preview.short_description = "Preview"

    def movie_total(self, obj):
        return obj.movies.filter(is_published=True).count()

    movie_total.short_description = "Titles"

    @admin.action(description="Approve selected VJs")
    def approve_vjs(self, request, queryset):
        updated = queryset.update(status=VJ.Status.APPROVED)
        messages.success(request, f"Approved {updated} VJ profile(s).")

    @admin.action(description="Reject selected VJs")
    def reject_vjs(self, request, queryset):
        updated = queryset.update(status=VJ.Status.REJECTED)
        messages.success(request, f"Rejected {updated} VJ profile(s).")


@admin.register(Plan)
class PlanAdmin(admin.ModelAdmin):
    list_display = (
        "name", "code", "cycle", "price_usd", "duration_days",
        "downloads_enabled", "download_limit", "is_active", "sort_order",
    )
    list_editable = (
        "price_usd", "duration_days", "downloads_enabled", "download_limit", "is_active", "sort_order",
    )
    list_filter = ("cycle", "downloads_enabled", "is_active")
    prepopulated_fields = {"code": ("name",)}
    ordering = ("sort_order", "duration_days")


GRANT_UNIT_DAYS = {"days": 1, "weeks": 7, "months": 30}


class SubscriptionGrantForm(forms.Form):
    user = forms.ModelChoiceField(
        queryset=User.objects.order_by("username"),
        label="Account",
        widget=AutocompleteSelect(Subscription._meta.get_field("user"), admin.site),
    )
    duration = forms.IntegerField(min_value=1, max_value=730, initial=30, label="Give access for")
    unit = forms.ChoiceField(
        choices=[("days", "Days"), ("weeks", "Weeks"), ("months", "Months")],
        initial="days",
        label="Unit",
    )
    plan = forms.ModelChoiceField(
        queryset=Plan.objects.none(),
        required=False,
        label="Plan (optional)",
        help_text="Shown in the subscriber's navbar; leave blank for a manual grant.",
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["plan"].queryset = Plan.objects.filter(is_active=True)

    @property
    def days(self):
        data = self.cleaned_data
        return data["duration"] * GRANT_UNIT_DAYS[data["unit"]]


@admin.register(Subscription)
class SubscriptionAdmin(admin.ModelAdmin):
    change_list_template = "admin/catalog/subscription/change_list.html"
    list_display = ("user", "plan", "status", "started_at", "expires_at", "days_left", "downloads_used", "is_current")
    list_filter = ("status", "plan")
    search_fields = ("user__email", "user__username")
    date_hierarchy = "expires_at"
    readonly_fields = ("is_current",)
    inlines = [MovieDownloadInline]

    def get_queryset(self, request):
        return super().get_queryset(request).select_related("plan").annotate(download_count=Count("downloads"))

    def get_urls(self):
        custom = [
            path(
                "grant/",
                self.admin_site.admin_view(self.grant_access_view),
                name="catalog_subscription_grant",
            ),
        ]
        return custom + super().get_urls()

    def grant_access_view(self, request):
        form = SubscriptionGrantForm(request.POST or None)
        if request.method == "POST" and form.is_valid():
            sub = Subscription.grant(
                form.cleaned_data["user"],
                form.days,
                plan=form.cleaned_data["plan"],
            )
            messages.success(
                request,
                f"Gave {sub.user.username} {form.days} day(s) of access until {sub.expires_at:%d %b %Y}.",
            )
            return redirect("..")
        context = {
            **self.admin_site.each_context(request),
            "title": "Grant viewing access",
            "form": form,
            "opts": self.model._meta,
        }
        return TemplateResponse(request, "admin/catalog/subscription/grant_access.html", context)

    def get_changeform_initial_data(self, request):
        # Most terms are created by hand, so start from a sane active month.
        return {
            "status": Subscription.Status.ACTIVE,
            "started_at": timezone.now(),
            "expires_at": timezone.now() + timezone.timedelta(days=30),
        }

    def days_left(self, obj):
        if not obj.is_current:
            return "—"
        return max(0, ceil((obj.expires_at - timezone.now()).total_seconds() / 86400))

    days_left.short_description = "Days left"

    @admin.display(description="Downloads")
    def downloads_used(self, obj):
        plan = obj.plan
        if not (plan and plan.downloads_enabled):
            return "—"
        return f"{obj.download_count} / {plan.download_limit or '∞'}"

    def is_current(self, obj):
        return obj.is_current

    is_current.boolean = True
    is_current.short_description = "Grants access now"


@admin.register(MovieDownload)
class MovieDownloadAdmin(admin.ModelAdmin):
    list_display = ("movie", "subscriber", "plan", "created_at")
    list_filter = ("subscription__plan", "created_at")
    search_fields = ("movie__title", "movie__slug", "subscription__user__email", "subscription__user__username")
    date_hierarchy = "created_at"
    readonly_fields = ("subscription", "movie", "created_at")

    def get_queryset(self, request):
        return (
            super()
            .get_queryset(request)
            .select_related("movie", "subscription__user", "subscription__plan")
        )

    def has_add_permission(self, request):
        return False

    @admin.display(description="Subscriber", ordering="subscription__user__email")
    def subscriber(self, obj):
        return obj.subscription.user

    @admin.display(description="Plan", ordering="subscription__plan__name")
    def plan(self, obj):
        return obj.subscription.plan or "—"


@admin.register(Payment)
class PaymentAdmin(admin.ModelAdmin):
    list_display = (
        "merchant_reference", "user", "plan", "amount", "discount_amount", "currency", "status", "created_at",
    )
    list_filter = ("status", "currency", "plan")
    search_fields = ("merchant_reference", "order_tracking_id", "user__email", "user__username")
    date_hierarchy = "created_at"
    readonly_fields = ("merchant_reference", "order_tracking_id", "raw", "subscription", "created_at", "updated_at")
    actions = ["recheck_pesapal"]

    @admin.action(description="Re-check status with Pesapal")
    def recheck_pesapal(self, request, queryset):
        updated = 0
        for payment in queryset:
            if not payment.order_tracking_id:
                messages.error(request, f"{payment}: never submitted to Pesapal.")
                continue
            try:
                payload = pesapal.transaction_status(payment.order_tracking_id)
            except pesapal.PesapalError as exc:
                messages.error(request, f"{payment}: {exc}")
                continue
            billing.apply_status(payment, payload)
            updated += 1
        messages.success(request, f"Re-checked {updated} payment(s) with Pesapal.")


@admin.register(ReferralProfile)
class ReferralProfileAdmin(admin.ModelAdmin):
    list_display = ("code", "user", "created_at")
    search_fields = ("code", "user__email", "user__username")
    readonly_fields = ("code", "created_at")


@admin.register(Referral)
class ReferralAdmin(admin.ModelAdmin):
    list_display = ("inviter", "invitee", "subscribed_at", "rewarded_at", "created_at")
    list_filter = ("rewarded_at",)
    search_fields = ("inviter__email", "inviter__username", "invitee__email", "invitee__username")
    date_hierarchy = "created_at"
    readonly_fields = ("created_at",)


@admin.register(LoginGuard)
class LoginGuardAdmin(admin.ModelAdmin):
    list_display = ("scope", "user", "failures", "locked_until", "updated_at")
    list_filter = ("scope",)
    search_fields = ("user__email", "user__username")
    readonly_fields = ("scope", "key", "user", "failures", "locked_until", "updated_at")
    actions = ["unlock_selected"]
    list_select_related = ("user",)

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    @admin.action(description="Unlock selected login guards")
    def unlock_selected(self, request, queryset):
        updated = queryset.update(failures=0, locked_until=None, updated_at=timezone.now())
        messages.success(request, f"Unlocked {updated} login guard(s).")


@admin.register(UserDevice)
class UserDeviceAdmin(admin.ModelAdmin):
    list_display = ("user", "name", "kind", "last_seen", "created_at")
    list_filter = ("kind",)
    search_fields = ("user__email", "user__username", "name", "session_key")
    readonly_fields = ("session_key", "user_agent", "ip_address", "created_at", "last_seen")


@admin.register(EmailVerification)
class EmailVerificationAdmin(admin.ModelAdmin):
    list_display = ("email", "state", "created_at", "expires_at", "attempts", "referral_code")
    list_filter = ("verified_at",)
    search_fields = ("user__email", "user__username")
    exclude = ("code_hash",)
    readonly_fields = ("user", "referral_code", "created_at", "expires_at", "attempts", "verified_at")

    @admin.display(description="Email", ordering="user__email")
    def email(self, obj):
        return obj.user.email

    @admin.display(description="Status")
    def state(self, obj):
        return "Verified" if obj.verified_at else "Pending"

    def has_add_permission(self, request):
        return False
