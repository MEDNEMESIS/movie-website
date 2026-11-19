from django.core.management.base import BaseCommand

from catalog.models import Plan

SEED = [
    {
        "code": "weekly",
        "name": "Weekly",
        "cycle": Plan.Cycle.WEEKLY,
        "duration_days": 7,
        "price_usd": "1.99",
        "tagline": "Try the full library for a week.",
        "perks": ["All movies & series", "HD streaming", "Watch on any device", "Cancel anytime"],
        "sort_order": 1,
    },
    {
        "code": "monthly",
        "name": "Monthly",
        "cycle": Plan.Cycle.MONTHLY,
        "duration_days": 30,
        "price_usd": "4.99",
        "tagline": "Best for regular watching.",
        "perks": ["All movies & series", "Full HD streaming", "Watchlist & profiles", "Cancel anytime"],
        "sort_order": 2,
    },
    {
        "code": "half-yearly",
        "name": "6 Months",
        "cycle": Plan.Cycle.HALF_YEARLY,
        "duration_days": 180,
        "price_usd": "24.99",
        "tagline": "Half a year, one payment.",
        "perks": ["All movies & series", "Full HD streaming", "Early access to new titles", "Cancel anytime"],
        "sort_order": 3,
    },
    {
        "code": "yearly",
        "name": "Yearly",
        "cycle": Plan.Cycle.YEARLY,
        "duration_days": 365,
        "price_usd": "44.99",
        "tagline": "Lowest cost per month.",
        "perks": ["All movies & series", "Full HD streaming", "Early access to new titles", "2 months free"],
        "sort_order": 4,
    },
]


class Command(BaseCommand):
    help = "Create the default subscription plans. Existing plans keep their admin-edited prices."

    def handle(self, *args, **options):
        created = 0
        for item in SEED:
            code = item.pop("code")
            _, was_created = Plan.objects.get_or_create(code=code, defaults={**item, "code": code})
            if was_created:
                created += 1
        self.stdout.write(
            self.style.SUCCESS(f"Created {created} plan(s). Catalog now has {Plan.objects.count()}.")
        )
