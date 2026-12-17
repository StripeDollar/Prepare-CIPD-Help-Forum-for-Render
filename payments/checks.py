"""Deployment checks so a misconfigured payment setup is caught at start-up.

Run ``python manage.py check --deploy`` before going live.
"""

from django.conf import settings
from django.core.checks import Tags, Warning, register


@register(Tags.security, deploy=True)
def payment_configuration_check(app_configs, **kwargs):
    issues = []
    stripe_key = getattr(settings, "STRIPE_SECRET_KEY", "")
    if not stripe_key and not getattr(settings, "PAYSTACK_SECRET_KEY", ""):
        issues.append(
            Warning(
                "No online payment provider is configured.",
                hint="Set STRIPE_SECRET_KEY (and/or PAYSTACK_SECRET_KEY). Learners will be asked to contact support to pay.",
                id="payments.W001",
            )
        )
    if stripe_key and not getattr(settings, "STRIPE_WEBHOOK_SECRET", ""):
        issues.append(
            Warning(
                "Stripe is enabled without a webhook signing secret.",
                hint=(
                    "Set STRIPE_WEBHOOK_SECRET and point a Stripe webhook at /payments/webhooks/stripe/ for "
                    "checkout.session.completed, checkout.session.async_payment_succeeded, "
                    "checkout.session.async_payment_failed and checkout.session.expired."
                ),
                id="payments.W002",
            )
        )
    if stripe_key.startswith("sk_test_") and not settings.DEBUG:
        issues.append(
            Warning(
                "Stripe is using a test key in production.",
                hint="Use the live secret key (sk_live_...) so real payments are taken.",
                id="payments.W003",
            )
        )
    return issues
