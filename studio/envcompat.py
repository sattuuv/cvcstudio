"""Backward-compatible environment variables.

ClipVault Studio was renamed from the original open-source project, whose
settings used the PEAKCUT_ prefix. New deployments should use
CLIPVAULT_STUDIO_*; any legacy PEAKCUT_* variable still present is copied
across (only when the new name is not already set) so existing .env files
and Docker setups keep working unchanged.
"""
import os

_LEGACY_PREFIX = "PEAKCUT_"
_NEW_PREFIX = "CLIPVAULT_STUDIO_"


def apply() -> None:
    for key, value in list(os.environ.items()):
        if key.startswith(_LEGACY_PREFIX):
            os.environ.setdefault(_NEW_PREFIX + key[len(_LEGACY_PREFIX):], value)


apply()
