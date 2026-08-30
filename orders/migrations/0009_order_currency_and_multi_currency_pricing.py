from decimal import Decimal

from django.core.validators import MinValueValidator
from django.db import migrations, models


def set_multi_currency_rates(apps, schema_editor):
    """Apply the requested rates only to future-order configuration records."""

    PricingConfiguration = apps.get_model("orders", "PricingConfiguration")
    PricingConfiguration.objects.update(
        gbp_price_per_page=Decimal("12.00"),
        eur_price_per_page=Decimal("14.00"),
        usd_price_per_page=Decimal("16.00"),
    )


class Migration(migrations.Migration):

    dependencies = [
        ("orders", "0008_ordersubmission_delivered_at"),
    ]

    operations = [
        migrations.RenameField(
            model_name="pricingconfiguration",
            old_name="price_per_page",
            new_name="gbp_price_per_page",
        ),
        migrations.AlterField(
            model_name="pricingconfiguration",
            name="gbp_price_per_page",
            field=models.DecimalField(
                decimal_places=2,
                default=Decimal("12.00"),
                max_digits=8,
                validators=[MinValueValidator(Decimal("0.01"))],
            ),
        ),
        migrations.AddField(
            model_name="pricingconfiguration",
            name="eur_price_per_page",
            field=models.DecimalField(
                decimal_places=2,
                default=Decimal("14.00"),
                max_digits=8,
                validators=[MinValueValidator(Decimal("0.01"))],
            ),
        ),
        migrations.AddField(
            model_name="pricingconfiguration",
            name="usd_price_per_page",
            field=models.DecimalField(
                decimal_places=2,
                default=Decimal("16.00"),
                max_digits=8,
                validators=[MinValueValidator(Decimal("0.01"))],
            ),
        ),
        migrations.AddField(
            model_name="order",
            name="currency",
            field=models.CharField(
                choices=[
                    ("GBP", "British pound (GBP)"),
                    ("EUR", "Euro (EUR)"),
                    ("USD", "US dollar (USD $)"),
                ],
                default="GBP",
                editable=False,
                max_length=3,
            ),
        ),
        migrations.AlterField(
            model_name="order",
            name="price_per_page_snapshot",
            field=models.DecimalField(decimal_places=2, default=Decimal("12.00"), editable=False, max_digits=8),
        ),
        migrations.RunPython(set_multi_currency_rates, migrations.RunPython.noop),
    ]
