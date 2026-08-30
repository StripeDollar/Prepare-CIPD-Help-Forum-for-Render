from django.conf import settings
from django.core.exceptions import ValidationError


from pathlib import Path


# Assignment briefs may arrive in many document, media, data, or specialist
# application formats. Keep that flexibility while refusing file types that
# can execute code or act as web content when opened outside this application.
BLOCKED_UPLOAD_EXTENSIONS = {
    ".asp",
    ".aspx",
    ".bat",
    ".cgi",
    ".cmd",
    ".com",
    ".cpl",
    ".dll",
    ".exe",
    ".hta",
    ".htm",
    ".html",
    ".jar",
    ".js",
    ".jse",
    ".jsp",
    ".lnk",
    ".msi",
    ".msp",
    ".php",
    ".phar",
    ".phtml",
    ".pl",
    ".ps1",
    ".ps1xml",
    ".ps2",
    ".ps2xml",
    ".psc1",
    ".psc2",
    ".py",
    ".rb",
    ".reg",
    ".scr",
    ".sct",
    ".sh",
    ".svg",
    ".svgz",
    ".vbe",
    ".vbs",
    ".ws",
    ".wsc",
    ".wsf",
    ".wsh",
    ".xhtml",
}


def validate_uploaded_file(upload):
    if upload.size > settings.MAX_UPLOAD_SIZE:
        raise ValidationError("This file is too large.")
    extension = Path(upload.name).suffix.lower()
    if extension in BLOCKED_UPLOAD_EXTENSIONS:
        raise ValidationError("Executable and web-code files cannot be uploaded.")
    return upload
