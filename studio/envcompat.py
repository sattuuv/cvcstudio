"""Old PEAKCUT_* settings, read under their new CLIPVAULT_STUDIO_* names.

ClipVault Studio grew out of an earlier open-source project whose settings
used the PEAKCUT_ prefix. Rather than orphan every existing .env file and
Docker setup, each legacy variable is mirrored to its new name at import
time. The new name always wins when it is set; the legacy one is only a
fallback, so a half-migrated setup behaves the way its owner expects.

One wrinkle: deployment templates often create the new variable with an
empty value (``CLIPVAULT_STUDIO_X=``) even when nothing was configured.
An empty new variable therefore counts as "not set" and does not block a
real legacy value underneath it.
"""
import os
import warnings

__all__ = ["apply"]

LEGACY_PREFIX = "PEAKCUT_"
NEW_PREFIX = "CLIPVAULT_STUDIO_"
# The original private spellings, kept for anything that already reads them.
_LEGACY_PREFIX = LEGACY_PREFIX
_NEW_PREFIX = NEW_PREFIX

# Names already reported this process, so re-running apply() (config.py does,
# after the import-time run below) does not repeat the same warning.
_warned: set = set()


def _warn_once(legacy: str, new: str) -> None:
    if legacy in _warned:
        return
    _warned.add(legacy)
    # Names only, never values: settings include secrets.
    warnings.warn(
        f"{legacy} is the old name for {new}; it still works, "
        f"but please rename it when you next edit your settings.",
        DeprecationWarning,
        stacklevel=3,
    )


def apply() -> tuple:
    """Mirror every PEAKCUT_* variable to CLIPVAULT_STUDIO_* where needed.

    Returns the new names that were filled in from a legacy variable, which
    is handy for diagnostics and tests. Existing non-empty new variables are
    never overwritten, and calling this again is harmless.
    """
    filled = []
    for legacy, value in list(os.environ.items()):
        if not legacy.startswith(LEGACY_PREFIX):
            continue
        suffix = legacy[len(LEGACY_PREFIX):]
        if not suffix:                      # a bare "PEAKCUT_" names nothing
            continue
        new = NEW_PREFIX + suffix
        if os.environ.get(new):             # set and non-empty: new name wins
            continue
        os.environ[new] = value
        filled.append(new)
        _warn_once(legacy, new)
    return tuple(filled)


apply()
