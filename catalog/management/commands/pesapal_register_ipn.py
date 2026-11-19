from django.core.management.base import BaseCommand, CommandError

from catalog import pesapal


class Command(BaseCommand):
    help = "Register the payment IPN webhook with Pesapal and print the ipn_id for your .env file."

    def add_arguments(self, parser):
        parser.add_argument(
            "url",
            help="Public HTTPS URL of the webhook, e.g. https://fenatulabe.com/api/billing/ipn/",
        )

    def handle(self, *args, **options):
        url = options["url"].strip().rstrip("/") + "/"
        if not url.startswith("https://"):
            raise CommandError("Pesapal only accepts an https:// IPN URL.")
        try:
            data = pesapal.register_ipn(url)
        except pesapal.PesapalError as exc:
            raise CommandError(str(exc))
        self.stdout.write(self.style.SUCCESS(f"Registered {url}"))
        self.stdout.write(f"Add this to your .env file:\n  PESAPAL_IPN_ID={data['ipn_id']}")
