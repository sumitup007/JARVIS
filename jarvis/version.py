"""Single source of truth for the running JARVIS version.

Every release gets a number AND a codename; the full history with per-version
"New features" / "Bug fixes" sections lives in docs/RELEASE_NOTES.md (and as
git tags). The dashboard's notifications center shows this version and opens
the release notes from its "What's new" entry.
"""

__version__ = "0.2.0"
VERSION_NAME = "Hands, Clock & Memory"
VERSION_DATE = "2026-07-12"


def version_string() -> str:
    return f"v{__version__} — “{VERSION_NAME}”"
