import secrets
import string
import uuid
from datetime import timedelta
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

from django.conf import settings
from django.db import models, transaction
from django.utils import timezone
from django.utils.text import slugify


def profile_picture_upload_path(instance, filename):
    suffix = Path(filename).suffix.lower()
    return f"profile-pictures/{uuid.uuid4().hex}{suffix}"


def _image_url(file_field, fallback):
    """Prefer the uploaded file only if it exists on disk.

    Serverless hosts (Vercel) have no writable media directory, so a database
    row can point at a file that was uploaded elsewhere; the external URL is
    the only image that will actually load there.
    """
    if file_field:
        try:
            if Path(file_field.path).exists():
                return file_field.url
        except (ValueError, NotImplementedError, OSError):
            return file_field.url
    return fallback


def _hls_url(video_id, ready):
    """Direct Bunny Stream HLS playlist, served from the library's pull zone.

    The website's custom player needs the raw stream rather than the embed
    iframe so phones can enter a true fullscreen. Without BUNNY_CDN_HOSTNAME
    the player falls back to Bunny's iframe.
    """
    host = settings.BUNNY_CDN_HOSTNAME
    if not (ready and video_id and host):
        return ""
    return f"https://{host.split('//')[-1].strip('/')}/{video_id}/playlist.m3u8"


def _mp4_url(video_id, ready, height=720):
    """Bunny Stream's MP4 fallback, used only for plan-approved downloads."""
    host = settings.BUNNY_CDN_HOSTNAME
    if not (ready and video_id and host):
        return ""
    return f"https://{host.split('//')[-1].strip('/')}/{video_id}/play_{height}p.mp4"


class VJ(models.Model):
    """A translator/narrator who voices titles. Applications are reviewed before going public."""

    class Status(models.TextChoices):
        PENDING = "pending", "Pending review"
        APPROVED = "approved", "Approved"
        REJECTED = "rejected", "Rejected"

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="vj_profile",
        help_text="Account that applied to be a VJ, if any.",
    )
    name = models.CharField(max_length=120)
    slug = models.SlugField(unique=True, help_text="Used in the VJ profile URL.")
    bio = models.TextField(blank=True)
    location = models.CharField(max_length=120, blank=True)
    languages = models.JSONField(default=list, help_text='JSON list, e.g. ["Luganda", "English"]')
    photo = models.URLField(blank=True, help_text="External photo URL. Used when no uploaded photo exists (required on Vercel).")
    photo_file = models.ImageField("Photo", upload_to="vjs/", blank=True)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.PENDING)
    is_featured = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-is_featured", "name"]
        verbose_name = "VJ"
        verbose_name_plural = "VJs"

    def __str__(self):
        return self.name

    def save(self, *args, **kwargs):
        if not self.slug:
            base = slugify(self.name) or "vj"
            slug = base
            number = 2
            while VJ.objects.exclude(pk=self.pk).filter(slug=slug).exists():
                slug = f"{base}-{number}"
                number += 1
            self.slug = slug
        super().save(*args, **kwargs)

    @property
    def photo_url(self):
        return _image_url(self.photo_file, self.photo)

    @property
    def is_public(self):
        return self.status == self.Status.APPROVED

    def summary(self):
        """Compact shape embedded in movie payloads."""
        return {"id": self.slug, "name": self.name, "photo": self.photo_url}

    def to_api(self, movie_count=None):
        if movie_count is None:
            movie_count = self.movies.filter(is_published=True).count()
        return {
            "id": self.slug,
            "name": self.name,
            "bio": self.bio,
            "location": self.location,
            "languages": self.languages or [],
            "photo": self.photo_url,
            "featured": self.is_featured,
            "status": self.status,
            "movie_count": movie_count,
        }


class AccountProfile(models.Model):
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="account_profile",
    )
    picture = models.ImageField(upload_to=profile_picture_upload_path)

    @property
    def picture_url(self):
        return _image_url(self.picture, "")


class Movie(models.Model):
    class Kind(models.TextChoices):
        MOVIE = "movie", "Movie"
        SERIES = "series", "Series"

    class StreamStatus(models.IntegerChoices):
        CREATED = 0, "Created"
        UPLOADED = 1, "Uploaded"
        PROCESSING = 2, "Processing"
        TRANSCODING = 3, "Transcoding"
        READY = 4, "Ready"
        ERROR = 5, "Error"
        UPLOAD_FAILED = 6, "Upload failed"
        NOT_UPLOADED = 9, "Not uploaded"

    slug = models.SlugField(unique=True, help_text="Used as the title id in the website URLs.")
    title = models.CharField(max_length=200)
    year = models.PositiveIntegerField()
    rating = models.DecimalField(max_digits=3, decimal_places=1, default=0)
    runtime = models.CharField(max_length=40, help_text='Example: 2h 6m or "1 season".')
    age = models.CharField(max_length=16, default="PG-13")
    kind = models.CharField(max_length=16, choices=Kind.choices, default=Kind.MOVIE)
    vj = models.ForeignKey(
        VJ,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="movies",
        help_text="The VJ who translated or narrated this title.",
    )
    genres = models.JSONField(default=list, help_text='JSON list, e.g. ["Action", "Drama"]')
    description = models.TextField()
    poster = models.URLField(blank=True, help_text="External poster URL. Used when no uploaded poster exists (required on Vercel).")
    backdrop = models.URLField(blank=True, help_text="External backdrop URL. Used when no uploaded backdrop exists (required on Vercel).")
    poster_file = models.ImageField("Poster image", upload_to="posters/", blank=True)
    backdrop_file = models.ImageField("Backdrop image", upload_to="backdrops/", blank=True)
    featured = models.BooleanField(default=False)
    tag_new = models.BooleanField("Show in New", default=False)
    tag_popular = models.BooleanField("Show in Popular", default=False)
    tag_trends = models.BooleanField("Show in Trends", default=False)
    is_published = models.BooleanField(default=True)

    bunny_video_id = models.CharField(max_length=64, blank=True)
    bunny_library_id = models.CharField(max_length=32, blank=True)
    stream_status = models.IntegerField(choices=StreamStatus.choices, default=StreamStatus.NOT_UPLOADED)
    encode_progress = models.PositiveSmallIntegerField(default=0)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-featured", "-year", "title"]

    def __str__(self):
        return self.title

    def save(self, *args, **kwargs):
        if not self.slug:
            self.slug = slugify(self.title)
        if not self.bunny_library_id and settings.BUNNY_LIBRARY_ID:
            self.bunny_library_id = settings.BUNNY_LIBRARY_ID
        super().save(*args, **kwargs)

    @property
    def poster_url(self):
        return _image_url(self.poster_file, self.poster)

    @property
    def backdrop_url(self):
        return _image_url(self.backdrop_file, self.backdrop)

    @property
    def tags(self):
        tags = []
        if self.tag_new:
            tags.append("new")
        if self.tag_popular:
            tags.append("popular")
        if self.tag_trends:
            tags.append("trends")
        return tags

    @property
    def stream_ready(self):
        return self.stream_status == self.StreamStatus.READY and bool(self.bunny_video_id)

    @property
    def library_id(self):
        return self.bunny_library_id or settings.BUNNY_LIBRARY_ID

    @property
    def embed_url(self):
        if not self.bunny_video_id or not self.library_id:
            return ""
        return f"https://player.mediadelivery.net/embed/{self.library_id}/{self.bunny_video_id}"

    @property
    def hls_url(self):
        return _hls_url(self.bunny_video_id, self.stream_ready)

    @property
    def download_url(self):
        if self.kind != self.Kind.MOVIE:
            return ""
        return _mp4_url(self.bunny_video_id, self.stream_ready)

    def to_api(self, include_cast=True):
        payload = {
            "id": self.slug,
            "title": self.title,
            "year": self.year,
            "rating": float(self.rating),
            "runtime": self.runtime,
            "age": self.age,
            "type": self.kind,
            "genre": self.genres or [],
            "desc": self.description,
            "poster": self.poster_url,
            "backdrop": self.backdrop_url,
            "featured": self.featured,
            "tags": self.tags,
            "vj": self.vj.summary() if self.vj and self.vj.is_public else None,
            "embed_url": self.embed_url,
            "hls_url": self.hls_url,
            "stream_ready": self.stream_ready,
            "encode_progress": self.encode_progress,
            "stream_status": self.get_stream_status_display(),
        }
        if include_cast:
            payload["cast"] = [member.to_api() for member in self.cast.all()]
        return payload


class CastMember(models.Model):
    movie = models.ForeignKey(Movie, on_delete=models.CASCADE, related_name="cast")
    name = models.CharField(max_length=120)
    role = models.CharField(max_length=120, blank=True, help_text="Character name or job, e.g. Lead actor.")
    photo = models.URLField(blank=True, help_text="Optional headshot URL.")
    sort_order = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["sort_order", "id"]

    def __str__(self):
        return f"{self.name} in {self.movie.title}"

    def to_api(self):
        return {"name": self.name, "role": self.role, "photo": self.photo}


class WatchlistItem(models.Model):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="watchlist_items")
    movie = models.ForeignKey(Movie, on_delete=models.CASCADE, related_name="watchlist_items")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["user", "movie"], name="unique_watchlist_item")]
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.user} -> {self.movie}"


class Episode(models.Model):
    StreamStatus = Movie.StreamStatus

    series = models.ForeignKey(Movie, on_delete=models.CASCADE, related_name="episodes", limit_choices_to={"kind": Movie.Kind.SERIES})
    season = models.PositiveIntegerField(default=1)
    number = models.PositiveIntegerField(default=1)
    title = models.CharField(max_length=200)
    description = models.TextField(blank=True)
    runtime = models.CharField(max_length=40, blank=True)

    bunny_video_id = models.CharField(max_length=64, blank=True)
    bunny_library_id = models.CharField(max_length=32, blank=True)
    stream_status = models.IntegerField(choices=StreamStatus.choices, default=StreamStatus.NOT_UPLOADED)
    encode_progress = models.PositiveSmallIntegerField(default=0)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["series", "season", "number"], name="unique_episode")]
        ordering = ["season", "number"]

    def __str__(self):
        return f"S{self.season:02d}E{self.number:02d} {self.title}"

    def save(self, *args, **kwargs):
        if not self.bunny_library_id and settings.BUNNY_LIBRARY_ID:
            self.bunny_library_id = settings.BUNNY_LIBRARY_ID
        super().save(*args, **kwargs)

    @property
    def stream_ready(self):
        return self.stream_status == self.StreamStatus.READY and bool(self.bunny_video_id)

    @property
    def library_id(self):
        return self.bunny_library_id or settings.BUNNY_LIBRARY_ID

    @property
    def embed_url(self):
        if not self.bunny_video_id or not self.library_id:
            return ""
        return f"https://player.mediadelivery.net/embed/{self.library_id}/{self.bunny_video_id}"

    @property
    def hls_url(self):
        return _hls_url(self.bunny_video_id, self.stream_ready)

    def to_api(self):
        return {
            "id": self.pk,
            "season": self.season,
            "number": self.number,
            "title": self.title,
            "desc": self.description,
            "runtime": self.runtime,
            "embed_url": self.embed_url,
            "hls_url": self.hls_url,
            "stream_ready": self.stream_ready,
            "encode_progress": self.encode_progress,
            "stream_status": self.get_stream_status_display(),
        }


class Plan(models.Model):
    class Cycle(models.TextChoices):
        WEEKLY = "weekly", "Weekly"
        MONTHLY = "monthly", "Monthly"
        HALF_YEARLY = "half_yearly", "6 months"
        YEARLY = "yearly", "Yearly"

    name = models.CharField(max_length=64)
    code = models.SlugField(unique=True, help_text="Stable id the checkout API uses, e.g. monthly.")
    cycle = models.CharField(max_length=16, choices=Cycle.choices, default=Cycle.MONTHLY)
    duration_days = models.PositiveIntegerField(help_text="Days of access this plan grants.")
    price_usd = models.DecimalField(max_digits=8, decimal_places=2)
    tagline = models.CharField(max_length=200, blank=True)
    perks = models.JSONField(default=list, blank=True, help_text='JSON list for the plans page, e.g. ["HD streaming"].')
    downloads_enabled = models.BooleanField(
        "Allow downloads",
        default=False,
        help_text="Let subscribers save titles as MP4. Requires MP4 Fallback on the Bunny Stream library.",
    )
    download_limit = models.PositiveIntegerField(
        "Download limit per term",
        default=0,
        help_text="Maximum titles a subscriber can download in one term. 0 means unlimited.",
    )
    is_active = models.BooleanField(default=True)
    sort_order = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["sort_order", "duration_days"]

    def __str__(self):
        return f"{self.name} (${self.price_usd} / {self.duration_days}d)"

    def to_api(self):
        return {
            "id": self.code,
            "name": self.name,
            "cycle": self.cycle,
            "duration_days": self.duration_days,
            "price_usd": float(self.price_usd),
            "tagline": self.tagline,
            "perks": self.perks or [],
        }


class Subscription(models.Model):
    """One row per granted term (trial or purchase). Access = latest row still in the future."""

    class Status(models.TextChoices):
        TRIALING = "trialing", "Trialing"
        ACTIVE = "active", "Active"
        EXPIRED = "expired", "Expired"

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="subscriptions")
    plan = models.ForeignKey(Plan, on_delete=models.SET_NULL, null=True, blank=True, related_name="subscriptions")
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.TRIALING)
    started_at = models.DateTimeField(default=timezone.now)
    expires_at = models.DateTimeField()

    class Meta:
        ordering = ["-expires_at"]

    def __str__(self):
        return f"{self.user} {self.get_status_display()} until {self.expires_at:%Y-%m-%d}"

    @property
    def is_current(self):
         return self.expires_at is not None and self.expires_at > timezone.now()

    @classmethod
    def grant(cls, user, days, plan=None):
        """Add a term of access, stacking on any time the user still has left."""
        latest = user.subscriptions.filter(expires_at__gt=timezone.now()).order_by("-expires_at").first()
        starts = latest.expires_at if latest else timezone.now()
        return cls.objects.create(
            user=user,
            plan=plan,
            status=cls.Status.ACTIVE,
            started_at=starts,
            expires_at=starts + timedelta(days=int(days)),
        )


class MovieDownload(models.Model):
    """One row per title saved during a subscription term, so the plan limit is per term."""

    subscription = models.ForeignKey(Subscription, on_delete=models.CASCADE, related_name="downloads")
    movie = models.ForeignKey(Movie, on_delete=models.CASCADE, related_name="downloads")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["subscription", "movie"], name="unique_movie_download")]
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.movie} for {self.subscription.user}"


class ReferralProfile(models.Model):
    """A user's permanent invite code and reward counter."""

    REQUIRED_INVITES = 5
    REWARD_DAYS = 30
    MAX_INVITES = 20
    INVITEE_DISCOUNT_PERCENT = 20

    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="referral_profile")
    code = models.CharField(max_length=12, unique=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"{self.user} ({self.code})"

    def save(self, *args, **kwargs):
        if not self.code:
            alphabet = string.ascii_uppercase + string.digits
            while True:
                code = "".join(secrets.choice(alphabet) for _ in range(8))
                if not ReferralProfile.objects.exclude(pk=self.pk).filter(code=code).exists():
                    self.code = code
                    break
        super().save(*args, **kwargs)

    @classmethod
    def for_user(cls, user):
        profile, _ = cls.objects.get_or_create(user=user)
        return profile

    @classmethod
    def invites_remaining(cls, user):
        return max(0, cls.MAX_INVITES - user.referrals_made.count())

    def to_api(self):
        referrals = self.user.referrals_made
        subscribed = referrals.filter(subscribed_at__isnull=False).count()
        rewarded = referrals.filter(rewarded_at__isnull=False).count()
        pending = max(0, subscribed - rewarded)
        remaining = max(0, self.MAX_INVITES - referrals.count())
        return {
            "code": self.code,
            "invited": referrals.count(),
            "subscribed": subscribed,
            "rewards_earned": rewarded // self.REQUIRED_INVITES,
            "progress": min(pending, self.REQUIRED_INVITES),
            "required": self.REQUIRED_INVITES,
            "reward_days": self.REWARD_DAYS,
            "max_invites": self.MAX_INVITES,
            "remaining": remaining,
            "limit_reached": remaining == 0,
            "discount_percent": self.INVITEE_DISCOUNT_PERCENT,
        }


class Referral(models.Model):
    """One invite. It counts only once the invitee makes a paid subscription."""

    inviter = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="referrals_made")
    invitee = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="referral_signup")
    created_at = models.DateTimeField(auto_now_add=True)
    subscribed_at = models.DateTimeField(null=True, blank=True)
    rewarded_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.inviter} invited {self.invitee}"

    @classmethod
    def discount_for(cls, user, plan):
        """20% off the monthly plan, once, for someone who signed up with an invite."""
        if plan is None or plan.cycle != Plan.Cycle.MONTHLY:
            return Decimal("0.00")
        if not cls.objects.filter(invitee=user).exists():
            return Decimal("0.00")
        if user.payments.filter(status=Payment.Status.COMPLETE).exists():
            return Decimal("0.00")
        if user.subscriptions.filter(plan__isnull=False).exists():
            return Decimal("0.00")
        percent = Decimal(ReferralProfile.INVITEE_DISCOUNT_PERCENT)
        return (plan.price_usd * percent / Decimal("100")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

    @classmethod
    def invite_offer(cls, user):
        if not user.is_authenticated:
            return None
        plan = Plan.objects.filter(cycle=Plan.Cycle.MONTHLY, is_active=True).order_by("sort_order").first()
        if plan is None:
            return None
        discount = cls.discount_for(user, plan)
        if discount <= 0:
            return None
        return {
            "percent": ReferralProfile.INVITEE_DISCOUNT_PERCENT,
            "plan": plan.code,
            "plan_name": plan.name,
            "price": float(plan.price_usd - discount),
            "discount": float(discount),
        }

    @classmethod
    def credit_subscriber(cls, user):
        referral = cls.objects.select_related("inviter").filter(invitee=user).first()
        if referral is None or referral.subscribed_at:
            return None
        referral.subscribed_at = timezone.now()
        referral.save(update_fields=["subscribed_at"])
        return cls.grant_rewards(referral.inviter)

    @classmethod
    def grant_rewards(cls, inviter):
        now = timezone.now()
        with transaction.atomic():
            pending = list(
                cls.objects.select_for_update()
                .filter(inviter=inviter, subscribed_at__isnull=False, rewarded_at__isnull=True)
                .order_by("subscribed_at")[: ReferralProfile.REQUIRED_INVITES]
            )
            if len(pending) < ReferralProfile.REQUIRED_INVITES:
                return None
            latest = inviter.subscriptions.order_by("-expires_at").first()
            starts = max(now, latest.expires_at) if latest else now
            subscription = Subscription.objects.create(
                user=inviter,
                plan=None,
                status=Subscription.Status.ACTIVE,
                started_at=starts,
                expires_at=starts + timedelta(days=ReferralProfile.REWARD_DAYS),
            )
            cls.objects.filter(pk__in=[referral.pk for referral in pending]).update(rewarded_at=now)
            return subscription


class UserDevice(models.Model):
    """A browser or phone session currently signed in to an account."""

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="devices")
    session_key = models.CharField(max_length=64, unique=True)
    name = models.CharField(max_length=80, blank=True)
    kind = models.CharField(max_length=16, default="desktop")
    user_agent = models.CharField(max_length=255, blank=True)
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    last_seen = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-last_seen"]

    def __str__(self):
        return f"{self.user} on {self.name or 'unknown device'}"

    def to_api(self, current_key=None):
        return {
            "id": self.pk,
            "name": self.name or "Unknown device",
            "kind": self.kind,
            "last_seen": self.last_seen.isoformat(),
            "created_at": self.created_at.isoformat(),
            "is_current": self.session_key == current_key,
        }


class LoginGuard(models.Model):
    """Server-side failed-login counter for one account or network."""

    class Scope(models.TextChoices):
        ACCOUNT = "account", "Account"
        IP = "ip", "IP address"

    scope = models.CharField(max_length=8, choices=Scope.choices)
    key = models.CharField(max_length=64)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="login_guards",
    )
    failures = models.PositiveIntegerField(default=0)
    locked_until = models.DateTimeField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["scope", "key"], name="unique_login_guard_scope_key")
        ]
        indexes = [models.Index(fields=["locked_until"])]

    def __str__(self):
        return f"{self.get_scope_display()} login guard ({self.failures} failures)"


class RememberToken(models.Model):
    """Selector/validator credential behind the rotating "remember me" cookie.

    Only a SHA-256 digest of the validator is stored, so a database leak cannot
    be replayed. The selector stays stable while the validator rotates on every
    session restore; a stale validator means the cookie was copied.
    """

    class Scope(models.TextChoices):
        SITE = "site", "Website"
        ADMIN = "admin", "Admin"

    selector = models.CharField(max_length=32, unique=True)
    validator_hash = models.CharField(max_length=64)
    previous_hash = models.CharField(max_length=64, blank=True)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="remember_tokens"
    )
    scope = models.CharField(max_length=8, choices=Scope.choices, default=Scope.SITE)
    session_key = models.CharField(max_length=64, blank=True, db_index=True)
    user_agent = models.CharField(max_length=255, blank=True)
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    last_used_at = models.DateTimeField(default=timezone.now)
    expires_at = models.DateTimeField(db_index=True)

    class Meta:
        ordering = ["-last_used_at"]
        indexes = [models.Index(fields=["user", "scope"])]

    def __str__(self):
        return f"{self.user} ({self.scope}) since {self.created_at:%Y-%m-%d}"


class Payment(models.Model):
    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        COMPLETE = "complete", "Complete"
        FAILED = "failed", "Failed"
        REVERSED = "reversed", "Reversed"

    # Pesapal payment_status_code -> our status. 200 (processing) stays pending.
    STATUS_BY_CODE = {0: Status.FAILED, 1: Status.COMPLETE, 2: Status.FAILED, 3: Status.REVERSED}

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="payments")
    plan = models.ForeignKey(Plan, on_delete=models.PROTECT, related_name="payments")
    subscription = models.ForeignKey(
        Subscription, on_delete=models.SET_NULL, null=True, blank=True, related_name="payments"
    )
    amount = models.DecimalField(max_digits=10, decimal_places=2)
    discount_amount = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    currency = models.CharField(max_length=3, default="USD")
    # Set once Pesapal accepts the order; merchant_reference is our own id sent with it.
    order_tracking_id = models.CharField(max_length=64, unique=True, null=True, blank=True)
    merchant_reference = models.CharField(max_length=64, unique=True)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.PENDING)
    raw = models.JSONField(default=dict, blank=True, help_text="Last status response from Pesapal.")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.order_tracking_id or self.merchant_reference} {self.get_status_display()} ${self.amount}"

    def grant_access(self):
        """Create the subscription term this payment buys, stacking on any time still owed."""
        if self.subscription_id or self.status != self.Status.COMPLETE:
            return self.subscription
        self.subscription = Subscription.grant(self.user, self.plan.duration_days, plan=self.plan)
        self.save(update_fields=["subscription", "updated_at"])
        Referral.credit_subscriber(self.user)
        return self.subscription


class ReleaseNotificationState(models.Model):
    """When this account last opened the New Releases inbox."""

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="release_notifications"
    )
    seen_at = models.DateTimeField(default=timezone.now)

    def __str__(self):
        return f"{self.user} since {self.seen_at:%Y-%m-%d %H:%M}"


class EmailVerification(models.Model):
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="email_verification"
    )
    code_hash = models.CharField(max_length=128)
    referral_code = models.CharField(max_length=16, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField()
    attempts = models.PositiveSmallIntegerField(default=0)
    verified_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]

    @property
    def is_pending(self):
        return self.verified_at is None

    def __str__(self):
        state = "verified" if self.verified_at else "pending"
        return f"{self.user.email} ({state})"


class SignupChallenge(models.Model):
    email_key = models.CharField(max_length=64, unique=True)
    code_hash = models.CharField(max_length=128)
    sent_at = models.DateTimeField()
    expires_at = models.DateTimeField()
    attempts = models.PositiveSmallIntegerField(default=0)
    resend_count = models.PositiveSmallIntegerField(default=0)
