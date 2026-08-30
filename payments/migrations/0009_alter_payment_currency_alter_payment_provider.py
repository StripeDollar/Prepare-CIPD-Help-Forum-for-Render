from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("payments", "0008_alter_payment_provider"),
    ]

    operations = [
        migrations.AlterField(
            model_name="payment",
            name="currency",
            field=models.CharField(
                choices=[("GBP", "GBP"), ("EUR", "EUR"), ("USD", "USD")],
                default="GBP",
                max_length=3,
            ),
        ),
        migrations.AlterField(
            model_name="payment",
            name="provider",
            field=models.CharField(
                choices=[("stripe", "Stripe"), ("paystack", "Paystack"), ("manual", "Manual")],
                max_length=16,
            ),
        ),
        migrations.AddConstraint(
            model_name="payment",
            constraint=models.CheckConstraint(
                condition=~models.Q(provider="paystack") | models.Q(currency="USD"),
                name="paystack_payment_currency_usd",
            ),
        ),
    ]
