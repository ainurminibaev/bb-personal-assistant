"""Shared permissions policy for vallis-tg's credential files."""
from __future__ import annotations

import os
from pathlib import Path


def has_safe_credential_permissions(resolved_path: Path) -> bool:
    """Check a strictly resolved file path, allowing only systemd's group-read bit."""
    other_access = resolved_path.stat().st_mode & 0o077
    if not other_access:
        return True
    if other_access != 0o040:
        return False

    # LoadCredential may deliver a 0440 copy. Only relax the policy for a file
    # actually inside the private credentials directory, not a symlink out of it.
    directory = Path(os.environ.get("CREDENTIALS_DIRECTORY", ""))
    if not directory.is_absolute():
        return False
    try:
        return directory.resolve(strict=True) in resolved_path.parents
    except (OSError, RuntimeError):
        return False
