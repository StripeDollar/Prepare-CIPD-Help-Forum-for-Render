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
        ("5CO01", "Organisational Performance and Culture in Practice"),
        ("5CO02", "Evidence-Based Practice"),
        ("5CO03", "Professional Behaviours and Valuing People"),
        ("5HR01", "Employment Relationship Management"),
        ("5HR02", "Talent Management and Workforce Planning"),
        ("5HR03", "Reward for Performance and Contribution"),
        ("5LD01", "Support Informal and Self-Directed Learning"),
        ("5LD02", "Design Learning and Development Programmes to Create Value"),
        ("5LD03", "Facilitate Structured Learning and Development Activities for Groups"),
        ("5OS01", "Specialist Employment Law"),
        ("5OS02", "Advances in Digital Learning and Development"),
        ("5OS03", "Learning and Development Essentials"),
        ("5OS04", "People Management in an International Context"),
        ("5OS05", "Equality, Diversity and Inclusion"),
        ("5OS06", "Leadership and Management Development"),
        ("5OS07", "Wellbeing at Work"),
    ),
    7: (
        ("7CO01", "Work and Working Lives in a Changing Business Environment"),
        ("7CO02", "People Management and Development Strategies for Performance"),
        ("7CO03", "Personal Effectiveness, Ethics and Business Acumen"),
        ("7CO04", "Business Research in People Practice"),
        ("7HR01", "Strategic Employment Relations"),
        ("7HR02", "Resourcing and Talent Management to Sustain Success"),
        ("7HR03", "Strategic Reward Management"),
        ("7LD01", "Organisational Design and Development"),
        ("7LD02", "Leadership and Management Development in Context"),
        ("7LD03", "Designing Learning to Improve Performance"),
        ("7OS01", "Advanced Employment Law in Practice"),
        ("7OS02", "Learning and Development Practice"),
        ("7OS03", "Technology Enhanced Learning"),
        ("7OS04", "Advanced Equality, Diversity and Inclusion"),
        ("7OS05", "Managing People in an International Context"),
        ("7OS06", "Wellbeing at Work"),
    ),
}


def cipd_unit_codes(level: int) -> frozenset[str]:
    """Return the canonical CIPD codes supported for a level."""
    return frozenset(code for code, _ in CIPD_UNITS.get(level, ()))
