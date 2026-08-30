"""Canonical course-unit data used by catalogue seeding and order entry."""


# Keep these codes and labels aligned with the customer-facing CIPD catalogue.
# CMI and CIPS pathways remain free-text because their units vary by programme.
CIPD_UNITS: dict[int, tuple[tuple[str, str], ...]] = {
    3: (
        ("3CO01", "Business, Culture and Change in Context"),
        ("3CO02", "Principles of Analytics"),
        ("3CO03", "Core Behaviours for People Professionals"),
        ("3CO04", "Essentials of People Practice"),
    ),
    5: (
        ("5CO01", "Organisational performance and culture in practice"),
        ("5CO02", "Evidence-based practice"),
        ("5CO03", "Professional behaviours and valuing people"),
        ("5HR01", "Employment Relationship Management"),
        ("5HR02", "Talent Management and Workforce Planning"),
        ("5HR03", "Reward for Performance and Contribution"),
        ("5LD01", "Support informal and self-directed learning"),
        ("5LD02", "Design learning and development programmes to create value"),
        ("5LD03", "Facilitate structured learning and development activities for groups"),
        ("5OS01", "Specialist employment law"),
        ("5OS02", "Advances in digital learning and development"),
        ("5OS04", "People management in an international context"),
        ("5OS05", "Equality, diversity and inclusion"),
        ("5OS06", "Leadership and management development"),
        ("5OS07", "Wellbeing at work"),
    ),
    7: (
        ("7C001", "Work and working lives in a changing business environment"),
        ("7C002", "People management and development strategies for performance"),
        ("7C003", "Personal effectiveness, ethics and business acumen"),
        ("7C004", "Business research in people practice"),
        ("7HR01", "Strategic employment relations"),
        ("7HR02", "Resourcing and talent management to sustain success"),
        ("7HR03", "Strategic reward management"),
        ("7LD01", "Organisational design and development"),
        ("7LD02", "Leadership and management development in context"),
        ("7LD03", "Designing learning to improve performance"),
        ("7OS01", "Advanced employment law in practice"),
        ("7OS02", "Learning and development practice"),
        ("7OS03", "Technology enhanced learning"),
        ("7OS04", "Advanced equality, diversity and inclusion"),
        ("7OS05", "Managing people in an international context"),
        ("7OS06", "Wellbeing at work"),
    ),
}


def cipd_unit_codes(level: int) -> frozenset[str]:
    """Return the canonical CIPD codes supported for a level."""
    return frozenset(code for code, _ in CIPD_UNITS.get(level, ()))
