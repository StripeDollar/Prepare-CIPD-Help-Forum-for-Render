from django.core.exceptions import ValidationError


# Consumer providers are intentionally exact.  Other personal or generic
# domains are not permitted unless they meet the business or education rules
# below, so common misspellings such as ``gmail.con`` are rejected.
ALLOWED_CONSUMER_EMAIL_DOMAINS = frozenset(
    {
        "gmail.com",
        "yahoo.com",
        "outlook.com",
        "hotmail.com",
        "live.com",
        "icloud.com",
        "me.com",
    }
)

# These labels cover common international academic addresses where the top
# level domain itself is not ``.edu`` (for example, university.ac.ke).
EDUCATIONAL_DOMAIN_LABELS = frozenset(
    {
        "ac",
        "academy",
        "campus",
        "college",
        "edu",
        "education",
        "institute",
        "polytechnic",
        "school",
        "student",
        "university",
    }
)

APPROVED_EMAIL_FORMAT_MESSAGE = (
    "Use an approved consumer email such as Gmail (@gmail.com), Yahoo (@yahoo.com), "
    "Microsoft (@outlook.com, @hotmail.com, or @live.com), Apple (@icloud.com or @me.com), "
    "a business .com address, or an educational email such as .edu or .ac.xx."
)


def validate_allowed_account_email(value):
    """Allow approved consumer, business, and clearly educational emails.

    The platform accepts established consumer providers, any normal corporate
    domain ending in ``.com``, and academic domains such as ``.edu``,
    ``.edu.<country>``, ``.ac.<country>``, or domains containing a clear
    educational label.  Generic ``.net`` and ``.org`` addresses remain
    disallowed unless the domain is recognisably educational.
    """

    try:
        local_part, domain = value.rsplit("@", 1)
    except ValueError as exc:
        raise ValidationError("Enter a valid email address.", code="invalid_email_domain") from exc

    domain = domain.strip().lower().rstrip(".")
    labels = tuple(label for label in domain.split(".") if label)
    if not local_part or len(labels) < 2:
        raise ValidationError("Enter a valid email address.", code="invalid_email_domain")

    if domain in ALLOWED_CONSUMER_EMAIL_DOMAINS:
        return
    if domain.endswith(".com"):
        return
    if any(label in EDUCATIONAL_DOMAIN_LABELS for label in labels):
        return

    raise ValidationError(
        APPROVED_EMAIL_FORMAT_MESSAGE,
        code="disallowed_email_domain",
    )


class UppercaseAndSymbolPasswordValidator:
    """Require a mixed password in addition to Django's standard validators."""

    def validate(self, password, user=None):
        has_uppercase = any(character.isupper() for character in password)
        has_lowercase = any(character.islower() for character in password)
        has_number = any(character.isdigit() for character in password)
        has_symbol = any(not character.isalnum() for character in password)
        if not all([has_uppercase, has_lowercase, has_number, has_symbol]):
            raise ValidationError(
                "Password must include uppercase, lowercase, number, and symbol characters.",
                code="password_not_mixed",
            )

    def get_help_text(self):
        return "Your password must include uppercase, lowercase, number, and symbol characters."
