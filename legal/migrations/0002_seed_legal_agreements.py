from django.db import migrations
from django.utils import timezone

from legal.defaults import DOCUMENTS


def seed_agreements(apps, schema_editor):
    agreement_type_model = apps.get_model("legal", "AgreementType")
    document_model = apps.get_model("legal", "LegalDocument")
    published_at = timezone.now()
    for item in DOCUMENTS:
        agreement_type, _ = agreement_type_model.objects.get_or_create(
            code=item["code"],
            defaults={
                "name": item["name"],
                "description": item["description"],
                "registration_required": item.get("registration_required", False),
                "checkout_required": item.get("checkout_required", False),
                "is_active": True,
            },
        )
        document_model.objects.get_or_create(
            document_type=agreement_type,
            version="1.0",
            defaults={
                "title": item["title"],
                "summary": item["summary"],
                "content": item["content"],
                "is_published": True,
                "published_at": published_at,
            },
        )


class Migration(migrations.Migration):
    dependencies = [("legal", "0001_initial")]
    operations = [migrations.RunPython(seed_agreements, migrations.RunPython.noop)]
