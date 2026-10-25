"""Public, source-aware orientation data for course unit and module guides.

The descriptions on the public page are short study-planning prompts. They are
not assessment briefs, provider-owned learning materials, or a substitute for a
learner's current course specification.
"""

import re


_TITLE_CASE_SMALL_WORDS = {
    "a", "an", "and", "at", "but", "by", "for", "in", "nor", "of", "on", "or", "so",
    "the", "to", "up", "yet",
}
_TITLE_CASE_SPECIAL_WORDS = {"esg": "ESG"}
_TITLE_CASE_WORD_PATTERN = re.compile(r"[^\W_]+(?:['’][^\W_]+)*", re.UNICODE)


def _title_case(value):
    """Apply the agreed title-case rules to a course or module name."""

    matches = list(_TITLE_CASE_WORD_PATTERN.finditer(value))
    if not matches:
        return value
    first_word = matches[0].start()
    last_word = matches[-1].start()

    def replace_word(match):
        word = match.group(0)
        lower = word.lower()
        if lower in _TITLE_CASE_SPECIAL_WORDS:
            return _TITLE_CASE_SPECIAL_WORDS[lower]
        if lower in _TITLE_CASE_SMALL_WORDS and match.start() not in {first_word, last_word}:
            return lower
        return lower[0].upper() + lower[1:]

    return _TITLE_CASE_WORD_PATTERN.sub(replace_word, value)


def _entries(*rows):
    """Keep public table data compact and consistent."""

    return tuple(
        {"code": code, "title": _title_case(title), "type": _title_case(item_type)}
        for code, title, item_type in rows
    )


QUALIFICATION_GUIDES = (
    {
        "provider": "CIPD",
        "label": "CIPD Assessment Units",
        "item_label": "Unit",
        "intro": (
            "Browse the Level 3, Level 5 and Level 7 people-practice units. "
            "Pathway and optional-unit labels help you check the right route before starting a request."
        ),
        "note": (
            "Level 5 and Level 7 have distinct People Management and Organisational Learning "
            "and Development pathways. Confirm the exact combination required by your provider."
        ),
        "references": (
            {
                "label": "CIPD qualification information",
                "url": "https://www.cipd.org/en/learning/qualifications/find/",
            },
        ),
        "levels": (
            {
                "level": 3,
                "title": "Foundation Certificate in People Practice",
                "entries": _entries(
                    ("3CO01", "Business, culture and change in context", "Core"),
                    ("3CO02", "Principles of analytics", "Core"),
                    ("3CO03", "Core behaviours for people professionals", "Core"),
                    ("3CO04", "Essentials of people practice", "Core"),
                ),
            },
            {
                "level": 5,
                "title": "Associate Diploma in People Management and Organisational Learning and Development",
                "entries": _entries(
                    ("5CO01", "Organisational performance and culture in practice", "Core"),
                    ("5CO02", "Evidence-based practice", "Core"),
                    ("5CO03", "Professional behaviours and valuing people", "Core"),
                    ("5HR01", "Employment relationship management", "People Management pathway"),
                    ("5HR02", "Talent management and workforce planning", "People Management pathway"),
                    ("5HR03", "Reward for performance and contribution", "People Management pathway"),
                    ("5LD01", "Support informal and self-directed learning", "Organisational L&D pathway"),
                    ("5LD02", "Design learning and development programmes to create value", "Organisational L&D pathway"),
                    ("5LD03", "Facilitate structured learning and development activities for groups", "Organisational L&D pathway"),
                    ("5OS01", "Specialist employment law", "Optional"),
                    ("5OS02", "Advances in digital learning and development", "Optional"),
                    ("5OS03", "Learning and development essentials", "Optional"),
                    ("5OS04", "People management in an international context", "Optional"),
                    ("5OS05", "Equality, diversity and inclusion", "Optional"),
                    ("5OS06", "Leadership and management development", "Optional"),
                    ("5OS07", "Wellbeing at work", "Optional"),
                ),
            },
            {
                "level": 7,
                "title": "Advanced Diploma in Strategic People Management and Strategic Learning and Development",
                "entries": _entries(
                    ("7CO01", "Work and working lives in a changing business environment", "Core"),
                    ("7CO02", "People management and development strategies for performance", "Core"),
                    ("7CO03", "Personal effectiveness, ethics and business acumen", "Core"),
                    ("7CO04", "Business research in people practice", "Core"),
                    ("7HR01", "Strategic employment relations", "Strategic People Management pathway"),
                    ("7HR02", "Resourcing and talent management to sustain success", "Strategic People Management pathway"),
                    ("7HR03", "Strategic reward management", "Strategic People Management pathway"),
                    ("7LD01", "Organisational design and development", "Strategic L&D pathway"),
                    ("7LD02", "Leadership and management development in context", "Strategic L&D pathway"),
                    ("7LD03", "Designing learning to improve performance", "Strategic L&D pathway"),
                    ("7OS01", "Advanced employment law in practice", "Optional"),
                    ("7OS02", "Learning and development practice", "Optional"),
                    ("7OS03", "Technology enhanced learning", "Optional"),
                    ("7OS04", "Advanced equality, diversity and inclusion", "Optional"),
                    ("7OS05", "Managing people in an international context", "Optional"),
                    ("7OS06", "Wellbeing at work", "Optional"),
                ),
            },
        ),
    },
    {
        "provider": "CMI",
        "label": "CMI Assessment Units",
        "item_label": "Unit",
        "intro": (
            "Explore Management and Leadership pathway units commonly used in the Level 3, "
            "Level 5 and Level 7 qualification routes shown in this guide."
        ),
        "note": (
            "CMI offers several qualification suites and periodically updates unit combinations. "
            "Check your centre's current syllabus, qualification code and assessment brief before ordering."
        ),
        "references": (
            {
                "label": "CMI qualification library",
                "url": "https://www.managers.org.uk/education-and-learning/qualifications/qualification-library/",
            },
        ),
        "levels": (
            {
                "level": 3,
                "title": "Principles of Management and Leadership",
                "entries": _entries(
                    ("301", "Principles of Management and Leadership", "Foundations"),
                    ("302", "Managing a Team to Achieve Results", "Managing people"),
                    ("303", "Managing Individuals to be Effective in their Role", "Managing people"),
                    ("304", "Principles of Communication in the Workplace", "Managing people"),
                    ("305", "Building Stakeholder Relationships using Effective Communication", "Managing people"),
                    ("306", "Principles of Equality, Diversity and Inclusive Working Practice", "Managing people"),
                    ("307", "Developing the Knowledge, Skills and Abilities of Individuals and Teams", "Managing people"),
                    ("308", "Managing Volunteers", "Managing people"),
                    ("309", "Responding to Conflict in the Workplace", "Managing people"),
                    ("310", "Supporting Teams and Individuals Through Change", "Managing people"),
                    ("311", "Contributing to the Delivery of a Project", "Delivering results"),
                    ("312", "Managing Daily Activities to Achieve Results", "Delivering results"),
                    ("313", "Developing and Sharing Good Practice", "Delivering results"),
                    ("314", "Managing Budgets and Resources", "Delivering results"),
                    ("315", "Principles of Health and Safety in the Workplace", "Delivering results"),
                    ("316", "Monitoring Quality to Improve Outcomes", "Delivering results"),
                    ("317", "Supporting the Delivery of Customer Service", "Delivering results"),
                    ("318", "Managing Data and Information", "Delivering results"),
                    ("319", "Managing Meetings", "Delivering results"),
                    ("320", "Presenting for Success", "Delivering results"),
                    ("321", "Managing Own Personal and Professional Development", "Managing self"),
                ),
            },
            {
                "level": 5,
                "title": "Management and Leadership",
                "entries": _entries(
                    ("501", "Principles of Management and Leadership in an Organisational Context", "Foundations"),
                    ("502", "Principles of Developing, Managing and Leading Individuals and Teams to Achieve Success", "Managing people"),
                    ("503", "Principles of Managing and Leading Individuals and Teams to Achieve Success", "Managing people"),
                    ("504", "Managing Performance", "Managing people"),
                    ("505", "Forming Successful Teams", "Managing people"),
                    ("506", "Managing Equality, Diversity and Inclusion", "Delivering results"),
                    ("507", "Principles of Delivering Coaching and Mentoring", "Delivering results"),
                    ("508", "Principles of Developing a Skilled and Talented Workforce", "Delivering results"),
                    ("509", "Managing Stakeholder Relationships", "Delivering results"),
                    ("510", "Managing Conflict", "Delivering results"),
                    ("511", "Principles of Recruiting, Selecting and Retaining Talent", "Delivering results"),
                    ("512", "Workforce Planning", "Delivering results"),
                    ("513", "Managing Projects to Achieve Results", "Delivering results"),
                    ("514", "Managing Change", "Delivering results"),
                    ("515", "Creating and Delivering Operational Plans", "Delivering results"),
                    ("516", "Planning, Procuring and Managing Resources", "Delivering results"),
                    ("517", "Principles of Innovation", "Delivering results"),
                    ("518", "Risk Management", "Delivering results"),
                    ("519", "Managing Quality and Continuous Improvement", "Delivering results"),
                    ("520", "Managing Finance", "Delivering results"),
                    ("521", "Using Data and Information for Decision Making", "Delivering results"),
                    ("522", "Managing the Customer Experience", "Delivering results"),
                    ("523", "Principles of Marketing Products and Services", "Delivering results"),
                    ("524", "Conducting a Management Project", "Delivering results"),
                    ("525", "Using Reflective Practice to Inform Personal and Professional Development", "Managing self"),
                    ("526", "Principles of Leadership Practice", "Foundations"),
                    ("608", "Strategic Corporate Social Responsibility and Sustainability", "Diploma and Extended Diploma only"),
                ),
            },
            {
                "level": 7,
                "title": "Strategic Management and Leadership Practice",
                "entries": _entries(
                    ("701", "Strategic Leadership", "Strategic practice"),
                    ("702", "Leading and Developing People to Optimise Performance", "Strategic practice"),
                    ("703", "Collaboration and Partnerships", "Strategic practice"),
                    ("704", "Developing Organisational Strategy", "Strategic practice"),
                    ("705", "Leading Strategic Change", "Strategic practice"),
                    ("706", "Finance for Strategic Leaders", "Strategic practice"),
                    ("707", "Organisational Design and Development", "Strategic practice"),
                    ("708", "Strategic Risk Management", "Strategic practice"),
                    ("709", "Strategic Management of Data and Information", "Strategic practice"),
                    ("710", "Marketing Strategy", "Strategic practice"),
                    ("711", "Entrepreneurial Practice", "Strategic practice"),
                    ("712", "Strategic Management Project", "Strategic practice"),
                    ("713", "Applied Research for Strategic Leaders", "Strategic practice"),
                    ("714", "Personal and Professional Development for Strategic Leaders", "Strategic practice"),
                    ("715", "Strategic Approaches to Equality, Diversity and Inclusion", "Strategic practice"),
                    ("716", "Strategic Approaches to Mental Health and Wellbeing", "Strategic practice"),
                    ("607", "Procurement, Purchasing and Contracting", "Additional pathway unit"),
                    ("608", "Strategic Corporate Social Responsibility and Sustainability", "Additional pathway unit"),
                    ("609", "Leading Quality Management", "Additional pathway unit"),
                    ("610", "Principles and Practices of Policy Development", "Additional pathway unit"),
                    ("612", "Coaching Skills for Leaders", "Additional pathway unit"),
                    ("614", "Principles and Practices of Ethical Decision Making", "Additional pathway unit"),
                ),
            },
        ),
    },
    {
        "provider": "CIPS",
        "label": "CIPS Assignment Modules",
        "item_label": "Module",
        "intro": (
            "Review the procurement and supply modules from Levels 2 to 6, including the core and elective "
            "distinctions that help learners identify their current route."
        ),
        "note": (
            "Elective availability and qualification rules can change by CIPS syllabus and exam series. "
            "Always check your registered qualification and current module handbook."
        ),
        "references": (
            {
                "label": "CIPS qualifications",
                "url": "https://www.cips.org/qualifications",
            },
        ),
        "levels": (
            {
                "level": 2,
                "title": "Certificate in Procurement and Supply Operations",
                "entries": _entries(
                    ("L2M1", "Introducing Procurement and Supply", "Core"),
                    ("L2M2", "Procurement and Supply Operations", "Core"),
                    ("L2M3", "Stakeholder Relationships", "Core"),
                    ("L2M4", "Systems Technology", "Core"),
                    ("L2M5", "Inventory, Logistics and Expediting", "Core"),
                ),
            },
            {
                "level": 3,
                "title": "Advanced Certificate in Procurement and Supply Operations",
                "entries": _entries(
                    ("L3M1", "Procurement and Supply Environments", "Core"),
                    ("L3M2", "Ethical Procurement and Supply", "Core"),
                    ("L3M3", "Contract Administration", "Core"),
                    ("L3M4", "Team Dynamics and Change", "Core"),
                    ("L3M5", "Socially Responsible Procurement", "Elective"),
                    ("L3M6", "Socially Responsible Warehousing and Distribution", "Elective"),
                ),
            },
            {
                "level": 4,
                "title": "Diploma in Procurement and Supply",
                "entries": _entries(
                    ("L4M1", "Scope and Influence of Procurement and Supply", "Core"),
                    ("L4M2", "Defining Business Need", "Core"),
                    ("L4M3", "Commercial Contracting", "Core"),
                    ("L4M4", "Ethical and Responsible Sourcing", "Core"),
                    ("L4M5", "Commercial Negotiation", "Core"),
                    ("L4M6", "Supplier Relationships", "Core"),
                    ("L4M7", "Whole Life Asset Management", "Core"),
                    ("L4M8", "Procurement and Supply in Practice", "Core"),
                ),
            },
            {
                "level": 5,
                "title": "Advanced Diploma in Procurement and Supply",
                "entries": _entries(
                    ("L5M1", "Managing Teams and Individuals", "Core"),
                    ("L5M2", "Managing Supply Chain Risk", "Core"),
                    ("L5M3", "Managing Contractual Risk", "Core"),
                    ("L5M4", "Advanced Contract and Financial Management", "Core"),
                    ("L5M5", "Managing Ethical Procurement and Supply", "Core"),
                    ("L5M6", "Category Management", "Elective"),
                    ("L5M7", "Achieving Competitive Advantage Through the Supply Chain", "Elective"),
                    ("L5M8", "Project and Change Management", "Elective"),
                    ("L5M9", "Operations Management", "Elective"),
                    ("L5M10", "Logistics Management", "Elective"),
                    ("L5M15", "Advanced Negotiation", "Elective"),
                ),
            },
            {
                "level": 6,
                "title": "Professional Diploma in Procurement and Supply",
                "entries": _entries(
                    ("L6M1", "Strategic Ethical Leadership", "Core"),
                    ("L6M2", "Global Commercial Strategy", "Core"),
                    ("L6M3", "Global Strategic Supply Chain Management", "Core"),
                    ("L6M4", "Future Strategic Challenges of the Profession", "Core"),
                    ("L6M5", "Strategic Programme Leadership", "Elective"),
                    ("L6M7", "Commercial Data Management", "Elective"),
                    ("L6M8", "Innovation in Procurement and Supply", "Elective"),
                    ("L6M9", "Supply Network Design", "Elective"),
                    ("L6M10", "Global Logistics Strategy", "Elective"),
                    ("L6M11", "Environmental, Social and Governance (ESG) Principles", "Elective"),
                ),
            },
        ),
    },
)


def study_focus_for(provider, title):
    """Return an original, non-assessment-answer study focus for a public row."""

    subject = title.lower()
    if any(term in subject for term in ("analytics", "data", "information", "technology", "systems")):
        return "Identify reliable evidence, explain how it informs a decision, and present the findings clearly for the stated context."
    if any(term in subject for term in ("equality", "diversity", "inclusion", "ethical", "wellbeing", "social responsibility", "sustainability", "esg")):
        return "Connect responsible practice to the setting in the brief, then support the discussion with current evidence and balanced evaluation."
    if any(term in subject for term in ("employment", "law", "contract", "contractual", "policy")):
        return "Separate the governing requirements from practical action, and check every conclusion against the current brief and reliable sources."
    if any(term in subject for term in ("talent", "recruit", "resourc", "workforce", "employee life cycle")):
        return "Map the people or resourcing issue, compare suitable approaches, and show how the recommendation would be implemented."
    if any(term in subject for term in ("learning", "development", "coaching", "mentoring", "skills")):
        return "Explain the learning need, compare suitable development approaches, and use a realistic evaluation measure."
    if any(term in subject for term in ("culture", "organisational", "organisation", "business environment")):
        return "Analyse how the organisation and its environment shape the issue, then link theory carefully to the scenario."
    if any(term in subject for term in ("change", "innovation", "future strategic")):
        return "Set out the drivers for change, consider stakeholder impact and risk, and develop a measured implementation approach."
    if any(term in subject for term in ("strategy", "strategic", "leadership", "entrepreneurial")):
        return "Use a clear strategic lens, evaluate alternatives, and explain the evidence behind a feasible recommendation."
    if any(term in subject for term in ("team", "individual", "people", "performance", "stakeholder", "communication", "conflict")):
        return "Apply the relevant people and stakeholder concepts to the situation, using evidence to justify the proposed actions."
    if any(term in subject for term in ("finance", "budget", "financial", "reward", "cost")):
        return "Define the financial or reward considerations, compare options and make calculations or assumptions transparent where required."
    if any(term in subject for term in ("project", "programme", "operational plan", "operations", "daily activities")):
        return "Break the task into scope, responsibilities, resources, measures and review points that match the assessment criteria."
    if any(term in subject for term in ("risk", "quality", "customer", "marketing")):
        return "Identify the key measures and risks, assess their impact, and support improvement priorities with credible evidence."
    if provider == "CIPS" or any(term in subject for term in ("procurement", "supply", "supplier", "sourcing", "negotiation", "logistics", "inventory", "asset")):
        return "Relate the procurement or supply decision to the wider value chain, then justify the approach using commercial and ethical considerations."
    return "Use the current learning outcomes to focus your reading, define key terms and organise evidence around the requirements in the brief."
