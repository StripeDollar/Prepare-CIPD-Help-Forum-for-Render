"""Course providers (learning centres) for CIPD, CMI and CIPS qualifications.

Each awarding body is kept separate: a centre listed under CIPD is only shown on
the CIPD tab, and so on. Every entry names the source it was taken from so the
list can be re-checked against the official finder before it is relied on.

Last checked: December 2026. Approvals change, so the page always links to the
awarding body's own finder and tells learners to confirm status there.

Logos: a centre logo is shown only when an approved file exists at
``static/images/centres/<slug>.svg`` (or .png/.webp). Awarding body logos work
the same way from ``static/images/brand/<body>-logo.svg``. Add a logo only with
the owner's written permission.
"""

from functools import lru_cache

from django.contrib.staticfiles import finders
from django.templatetags.static import static

LAST_CHECKED = "December 2026"

COUNTRY_NAMES = {
    "gb": "United Kingdom",
    "ae": "United Arab Emirates",
    "sa": "Saudi Arabia",
    "qa": "Qatar",
    "bh": "Bahrain",
    "om": "Oman",
    "kw": "Kuwait",
}

SOURCE_CIPD_FINDER = "CIPD Centre Finder"
SOURCE_CIPD_NEWS = "CIPD news release"
SOURCE_CMI_LIST = "CMI international centres list"
SOURCE_PROVIDER = "Provider's own published statement"
SOURCE_CIPS_FINDER = "CIPS Study and Exam Centre Finder"

AWARDING_BODIES = {
    "cipd": {
        "code": "CIPD",
        "name": "Chartered Institute of Personnel and Development",
        "field": "People practice, HR and learning and development",
        "levels": "Levels 3, 5 and 7",
        "summary": (
            "CIPD qualifications are delivered by approved study centres. Each centre is listed on "
            "CIPD's Centre Finder, where you can filter by level, study mode and location."
        ),
        "image": "images/home/cipd-people-practice",
        "image_alt": "Professionals discussing a people-practice project around a laptop",
        "finder_name": "CIPD Centre Finder",
        "finder_url": "https://findacentre.cipd.org/",
        "support_url_name": "cipd_assignment_support",
        "status_note": (
            "Every study centre on the CIPD Centre Finder is CIPD approved. Platinum is the highest "
            "tier of CIPD's study centre recognition."
        ),
    },
    "cmi": {
        "code": "CMI",
        "name": "Chartered Management Institute",
        "field": "Management and leadership",
        "levels": "Levels 2 to 8",
        "summary": (
            "CMI qualifications are delivered through CMI centres. CMI uses different centre types, "
            "and only Fully Approved and Registered centres may offer regulated CMI qualifications."
        ),
        "image": "images/home/cmi-leadership",
        "image_alt": "Management professionals collaborating around a meeting table",
        "finder_name": "CMI centres list",
        "finder_url": "https://www.managers.org.uk/community/cmi-internationally/centres/",
        "support_url_name": "cmi_assignment_support",
        "status_note": (
            "A listing alone does not show a centre's type. Ask the centre, or CMI, whether it is "
            "Fully Approved or Registered for the qualification you want."
        ),
    },
    "cips": {
        "code": "CIPS",
        "name": "Chartered Institute of Procurement & Supply",
        "field": "Procurement and supply",
        "levels": "Levels 2 to 6",
        "summary": (
            "CIPS qualifications are taught by accredited study centres and assessed at CIPS exam "
            "centres. CIPS rates study centres as Approved, Centre of Merit or Centre of Excellence."
        ),
        "image": "images/home/cips-procurement",
        "image_alt": "Learner taking notes during a professional procurement-focused session",
        "finder_name": "CIPS Study and Exam Centre Finder",
        "finder_url": "https://study.cips.org/search/",
        "support_url_name": "cips_assignment_support",
        "status_note": (
            "Exam-only centres run assessments but do not teach. The finder shows which centres "
            "offer study, exams or both."
        ),
    },
}

# country code -> the awarding body's own finder, filtered to that country where
# the finder supports it.
FINDER_BY_COUNTRY = {
    "cipd": {
        "gb": "https://findacentre.cipd.org/search?qualificationType=cipd&country=United+Kingdom",
        "ae": "https://findacentre.cipd.org/search?qualificationType=cipd&country=United+Arab+Emirates",
        "sa": "https://findacentre.cipd.org/search?qualificationType=cipd&country=Saudi+Arabia",
        "qa": "https://findacentre.cipd.org/search?qualificationType=cipd&country=Qatar",
    },
    "cmi": {},
    "cips": {
        "gb": "https://study.cips.org/search/?location=united-kingdom",
        "ae": "https://study.cips.org/search/?location=uae",
        "sa": "https://study.cips.org/search/?location=saudi-arabia",
    },
}

CENTRES = {
    "cipd": [
        {"slug": "ics-learn", "name": "ICS Learn", "country": "gb", "city": "Online", "status": "Approved study centre", "source": SOURCE_CIPD_FINDER, "url": "https://findacentre.cipd.org/centres/ics-learn"},
        {"slug": "dpg", "name": "DPG", "country": "gb", "city": "Online", "status": "Approved study centre", "source": SOURCE_CIPD_FINDER, "url": "https://findacentre.cipd.org/centres/dpg"},
        {"slug": "learndirect", "name": "Learndirect Ltd", "country": "gb", "city": "Bournemouth and online", "status": "Approved study centre", "source": SOURCE_CIPD_FINDER, "url": "https://findacentre.cipd.org/centres/learndirect-ltd"},
        {"slug": "ealing-hammersmith-west-london-college", "name": "Ealing, Hammersmith & West London College", "country": "gb", "city": "London", "status": "Approved study centre", "source": SOURCE_CIPD_FINDER, "url": "https://findacentre.cipd.org/centres/ealing-hammersmith-west-london-college"},
        {"slug": "city-of-bristol-college", "name": "City of Bristol College", "country": "gb", "city": "Bristol", "status": "Approved study centre", "source": SOURCE_CIPD_FINDER, "url": "https://findacentre.cipd.org/centres/city-of-bristol-college"},
        {"slug": "edinburgh-college", "name": "Edinburgh College", "country": "gb", "city": "Edinburgh", "status": "Approved study centre", "source": SOURCE_CIPD_FINDER, "url": "https://findacentre.cipd.org/centres/edinburgh-college"},
        {"slug": "ics-learn-dubai", "name": "ICS Learn (Dubai)", "country": "ae", "city": "Dubai Knowledge Park", "status": "Approved study centre", "source": SOURCE_CIPD_FINDER, "url": "https://findacentre.cipd.org/centres/ics-learn-dubai"},
        {"slug": "kaplan-mena-dubai", "name": "Kaplan Middle East & North Africa (Dubai)", "country": "ae", "city": "Dubai", "status": "Approved study centre", "source": SOURCE_CIPD_FINDER, "url": "https://findacentre.cipd.org/centres/kaplan-middle-east-north-africa-dubai"},
        {"slug": "oakwood-international-dubai", "name": "Oakwood International Ltd (Dubai)", "country": "ae", "city": "Dubai", "status": "Approved study centre", "source": SOURCE_CIPD_FINDER, "url": "https://findacentre.cipd.org/centres/oakwood-international-ltd-dubai-1"},
        {"slug": "ics-learn-riyadh", "name": "ICS Learn (Riyadh)", "country": "sa", "city": "Riyadh", "status": "Approved study centre", "source": SOURCE_CIPD_FINDER, "url": "https://findacentre.cipd.org/centres/ics-learn-riyadh"},
        {"slug": "kaplan-mena-riyadh", "name": "Kaplan Middle East & North Africa (Riyadh)", "country": "sa", "city": "Riyadh", "status": "Approved study centre", "source": SOURCE_CIPD_FINDER, "url": "https://findacentre.cipd.org/centres/kaplan-middle-east-north-africa-riyadh"},
        {"slug": "fbs-mena", "name": "FBS MENA", "country": "sa", "city": "Saudi Arabia", "status": "Platinum study centre", "source": SOURCE_CIPD_NEWS, "url": "https://www.cipd.org/uk/about/news/cipd-platinum-study-centre-network-saudi-arabia/"},
        {"slug": "prime-learning-development", "name": "Prime Learning & Development", "country": "sa", "city": "Riyadh", "status": "Approved study centre", "source": SOURCE_CIPD_FINDER, "url": "https://findacentre.cipd.org/search?qualificationType=cipd&country=Saudi+Arabia"},
        {"slug": "the-od-consultancy-doha", "name": "The OD Consultancy (Doha)", "country": "qa", "city": "Doha", "status": "Approved study centre", "source": SOURCE_CIPD_FINDER, "url": "https://findacentre.cipd.org/centres/the-od-consultancy-doha"},
        {"slug": "bradfield-learning-development", "name": "Bradfield Learning and Development", "country": "qa", "city": "Doha", "status": "Organisational delivery partner", "source": SOURCE_CIPD_FINDER, "url": "https://findacentre.cipd.org/search?qualificationType=cipd&country=Qatar"},
    ],
    "cmi": [
        {"slug": "ics-learn", "name": "ICS Learn", "country": "gb", "city": "Online", "status": "States it is a CMI approved provider", "source": SOURCE_PROVIDER, "url": "https://www.icslearn.co.uk/courses/leadership-and-management/cmi/"},
        {"slug": "brighton-school-of-business-and-management", "name": "Brighton School of Business and Management", "country": "gb", "city": "Online", "status": "States it is a CMI approved centre", "source": SOURCE_PROVIDER, "url": "https://www.brightonsbm.com/courses/management-leadership/"},
        {"slug": "lift-college", "name": "Lift College", "country": "gb", "city": "Online", "status": "States it is a CMI approved centre", "source": SOURCE_PROVIDER, "url": "https://liftcollege.co.uk/press/cmi-approved-centre"},
        {"slug": "middlesex-university-dubai", "name": "Middlesex University Dubai", "country": "ae", "city": "Dubai", "status": "Fully Approved Centre", "source": SOURCE_PROVIDER, "url": "https://www.mdx.ac.ae/cmi"},
        {"slug": "university-of-dubai", "name": "University of Dubai", "country": "ae", "city": "Dubai", "status": "Listed CMI centre", "source": SOURCE_CMI_LIST, "url": "https://www.managers.org.uk/community/cmi-internationally/centres/"},
        {"slug": "achievers-international-campus", "name": "Achievers International Campus", "country": "ae", "city": "United Arab Emirates", "status": "Listed CMI centre", "source": SOURCE_CMI_LIST, "url": "https://www.managers.org.uk/community/cmi-internationally/centres/"},
        {"slug": "success-point-college", "name": "Success Point College", "country": "ae", "city": "United Arab Emirates", "status": "Listed CMI centre", "source": SOURCE_CMI_LIST, "url": "https://www.managers.org.uk/community/cmi-internationally/centres/"},
        {"slug": "acacia-saudi-business-services", "name": "Acacia Saudi Business Services (part of ICS Learn)", "country": "sa", "city": "Saudi Arabia", "status": "Listed CMI centre", "source": SOURCE_CMI_LIST, "url": "https://www.managers.org.uk/community/cmi-internationally/centres/"},
        {"slug": "saudi-water-academy", "name": "Saudi Water Academy (in partnership with ASAS)", "country": "sa", "city": "Saudi Arabia", "status": "Listed CMI centre", "source": SOURCE_CMI_LIST, "url": "https://www.managers.org.uk/community/cmi-internationally/centres/"},
        {"slug": "qatar-skills-training-centre", "name": "Qatar Skills Training Centre", "country": "qa", "city": "Doha", "status": "Listed CMI centre", "source": SOURCE_CMI_LIST, "url": "https://qatarskills.com.qa/course-category/chartered-management-institute-cmi/"},
        {"slug": "qatar-university", "name": "Qatar University", "country": "qa", "city": "Doha", "status": "Listed CMI centre", "source": SOURCE_CMI_LIST, "url": "https://www.managers.org.uk/community/cmi-internationally/centres/"},
        {"slug": "management-training-and-consultancy", "name": "Management Training and Consultancy Ltd", "country": "qa", "city": "Qatar", "status": "Listed CMI centre", "source": SOURCE_CMI_LIST, "url": "https://www.managers.org.uk/community/cmi-internationally/centres/"},
        {"slug": "euro-university-of-bahrain", "name": "Euro University of Bahrain", "country": "bh", "city": "Bahrain", "status": "Listed CMI centre", "source": SOURCE_CMI_LIST, "url": "https://www.managers.org.uk/community/cmi-internationally/centres/"},
        {"slug": "asas-vocational-training-centre", "name": "Asas Vocational Training Centre", "country": "bh", "city": "Bahrain", "status": "Listed CMI centre", "source": SOURCE_CMI_LIST, "url": "https://www.managers.org.uk/community/cmi-internationally/centres/"},
    ],
    "cips": [
        {"slug": "cips-business-study-centre", "name": "CIPS Business Study Centre", "country": "gb", "city": "Peterborough", "status": "Centre of Excellence", "source": SOURCE_CIPS_FINDER, "url": "https://study.cips.org/countries/united-kingdom/cambridgeshire/cips-corporate-academy/"},
        {"slug": "cordie", "name": "Cordie", "country": "gb", "city": "Bristol and New Forest", "status": "Centre of Excellence", "source": SOURCE_CIPS_FINDER, "url": "https://study.cips.org/countries/united-kingdom/bristol/cordie-bristol/"},
        {"slug": "oxford-college-of-procurement-supply", "name": "Oxford College of Procurement & Supply", "country": "gb", "city": "Oxford", "status": "Centre of Excellence", "source": SOURCE_CIPS_FINDER, "url": "https://study.cips.org/countries/united-kingdom/oxfordshire/oxford-college-of-procurement-supply/"},
        {"slug": "essex-and-suffolk-school-of-purchasing", "name": "Essex and Suffolk School of Purchasing", "country": "gb", "city": "Ipswich and Bury St Edmunds", "status": "Centre of Merit", "source": SOURCE_CIPS_FINDER, "url": "https://study.cips.org/countries/united-kingdom/east-of-england/academy-at-essex-and-suffolk-school-of-purchasing/"},
        {"slug": "the-procurement-academy", "name": "The Procurement Academy", "country": "gb", "city": "Doncaster and Leeds", "status": "Approved centre", "source": SOURCE_CIPS_FINDER, "url": "https://study.cips.org/countries/united-kingdom/south-yorkshire/the-procurement-academy/"},
        {"slug": "zabeel-institute", "name": "Zabeel Institute of Management & Technology", "country": "ae", "city": "Dubai", "status": "Study centre", "source": SOURCE_CIPS_FINDER, "url": "https://study.cips.org/search/?location=uae"},
        {"slug": "learners-point-academy", "name": "Learners Point Academy", "country": "ae", "city": "Dubai", "status": "Study centre", "source": SOURCE_CIPS_FINDER, "url": "https://study.cips.org/search/?location=uae"},
        {"slug": "pwc-academy-dubai", "name": "PwC Academy LLC (Dubai)", "country": "ae", "city": "Dubai", "status": "Study centre", "source": SOURCE_CIPS_FINDER, "url": "https://study.cips.org/search/?location=uae"},
        {"slug": "blue-ocean-management-training", "name": "Blue Ocean Management Training & Consultancies", "country": "ae", "city": "Dubai", "status": "Study centre", "source": SOURCE_CIPS_FINDER, "url": "https://study.cips.org/search/?location=uae"},
        {"slug": "university-of-dubai-business-school", "name": "University of Dubai Business School", "country": "ae", "city": "Dubai", "status": "Accredited programme provider", "source": SOURCE_CIPS_FINDER, "url": "https://study.cips.org/search/?location=uae"},
        {"slug": "alfaisal-international-academy", "name": "Alfaisal International Academy", "country": "sa", "city": "Saudi Arabia", "status": "Study centre", "source": SOURCE_CIPS_FINDER, "url": "https://study.cips.org/search/?location=saudi-arabia"},
        {"slug": "elite-training-services-center", "name": "Elite Training Services Center", "country": "sa", "city": "Riyadh and Jeddah", "status": "Study centre", "source": SOURCE_CIPS_FINDER, "url": "https://study.cips.org/search/?location=saudi-arabia"},
        {"slug": "middle-east-logistics-institute", "name": "Middle East Logistics Institute for Training", "country": "sa", "city": "Saudi Arabia", "status": "Study centre", "source": SOURCE_CIPS_FINDER, "url": "https://study.cips.org/search/?location=saudi-arabia"},
        {"slug": "saudi-logistics-academy", "name": "Saudi Logistics Academy", "country": "sa", "city": "Saudi Arabia", "status": "Study centre", "source": SOURCE_CIPS_FINDER, "url": "https://study.cips.org/search/?location=saudi-arabia"},
        {"slug": "leaders-training-centre", "name": "Leaders Training Centre", "country": "qa", "city": "Doha", "status": "Study and exam centre", "source": SOURCE_CIPS_FINDER, "url": "https://study.cips.org/countries/qatar/cips-doha-cbe-centre/"},
        {"slug": "green-international", "name": "Green International", "country": "qa", "city": "Doha", "status": "Study and exam centre", "source": SOURCE_CIPS_FINDER, "url": "https://study.cips.org/search/"},
        {"slug": "bahrain-institute-of-banking-and-finance", "name": "Bahrain Institute of Banking & Finance (BIBF)", "country": "bh", "city": "Bahrain", "status": "Study centre", "source": SOURCE_CIPS_FINDER, "url": "https://study.cips.org/search/"},
        {"slug": "tylos-human-development", "name": "Tylos Human Development", "country": "bh", "city": "Bahrain", "status": "Study and exam centre", "source": SOURCE_CIPS_FINDER, "url": "https://study.cips.org/search/"},
        {"slug": "london-training-centre", "name": "London Training Centre", "country": "bh", "city": "Bahrain", "status": "Study and exam centre", "source": SOURCE_CIPS_FINDER, "url": "https://study.cips.org/search/"},
        {"slug": "pwc-academy-oman", "name": "PwC Academy LLC (Oman)", "country": "om", "city": "Oman", "status": "Study and exam centre", "source": SOURCE_CIPS_FINDER, "url": "https://study.cips.org/search/"},
        {"slug": "ajyal-hr-solutions", "name": "Ajyal HR Solutions & Services", "country": "om", "city": "Oman", "status": "Distance learning study centre", "source": SOURCE_CIPS_FINDER, "url": "https://study.cips.org/search/"},
    ],
}

COUNTRY_ORDER = ["gb", "ae", "sa", "qa", "bh", "om", "kw"]
LOGO_EXTENSIONS = ("svg", "png", "webp")


@lru_cache(maxsize=None)
def _static_logo(folder, slug):
    for extension in LOGO_EXTENSIONS:
        path = f"images/{folder}/{slug}.{extension}"
        if finders.find(path):
            return static(path)
    return None


def awarding_body_logo(body):
    """URL of an approved awarding-body logo file, or None when not supplied."""

    return _static_logo("brand", f"{body}-logo")


def _initials(name):
    words = [word for word in name.replace("&", " ").replace("(", " ").split() if word[:1].isalpha()]
    return "".join(word[0] for word in words[:2]).upper()


def provider_directory():
    """Awarding bodies in a fixed order, each with its own centres grouped by country."""

    directory = []
    for key in ("cipd", "cmi", "cips"):
        body = dict(AWARDING_BODIES[key], key=key, logo_url=awarding_body_logo(key))
        groups = []
        centres = CENTRES[key]
        for country in COUNTRY_ORDER:
            country_centres = [
                dict(centre, logo_url=_static_logo("centres", centre["slug"]), initials=_initials(centre["name"]))
                for centre in centres
                if centre["country"] == country
            ]
            if country_centres:
                groups.append(
                    {
                        "code": country,
                        "name": COUNTRY_NAMES[country],
                        "finder_url": FINDER_BY_COUNTRY[key].get(country, body["finder_url"]),
                        "centres": country_centres,
                    }
                )
        body["country_groups"] = groups
        body["centre_count"] = len(centres)
        body["country_count"] = len(groups)
        directory.append(body)
    return directory
