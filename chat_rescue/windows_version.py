"""Version admission shared by Windows inspection and capture receipts."""
import re


def is_windows_file_version(value):
    """The four 16-bit components of VS_FIXEDFILEINFO are metadata, not a version allowlist."""
    return (isinstance(value, str)
            and re.fullmatch(r'[0-9]{1,5}(?:\.[0-9]{1,5}){3}', value) is not None
            and all(int(part) <= 65535 for part in value.split('.')))


def is_windows_42_version(value):
    """Accept complete 4.2.x.x file versions; this does not prove compatibility."""
    return isinstance(value, str) and re.fullmatch(r'4\.2\.[0-9]+\.[0-9]+', value) is not None
