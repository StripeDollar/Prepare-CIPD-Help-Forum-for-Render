from django.conf import settings
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError

from accounts.models import User, UserRole


class Command(BaseCommand):
    help = "Create or update the configured administrator without storing credentials in source control."

    def handle(self, *args, **options):
        email = settings.ADMIN_EMAIL.strip()
        password = settings.ADMIN_INITIAL_PASSWORD
        if not email or not password:
            raise CommandError("Set ADMIN_EMAIL and ADMIN_INITIAL_PASSWORD before running bootstrap_admin.")

        user, created = User.objects.get_or_create(
            email=User.objects.normalize_email(email),
            defaults={
                "first_name": "System",
                "last_name": "Administrator",
                "phone_number": "+10000000000",
                "country": "GB",
                "role": UserRole.ADMIN,
                "is_staff": True,
                "is_superuser": True,
                "is_email_verified": True,
            },
        )
        user.role = UserRole.ADMIN
        user.is_staff = True
        user.is_superuser = True
        user.is_active = True
        user.is_email_verified = True
        try:
            validate_password(password, user)
        except ValidationError as exc:
            raise CommandError("; ".join(exc.messages)) from exc
        user.set_password(password)
        user.save()
        action = "Created" if created else "Updated"
        self.stdout.write(self.style.SUCCESS(f"{action} administrator {user.email}."))
