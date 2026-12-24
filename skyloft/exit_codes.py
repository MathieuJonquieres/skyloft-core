"""Exit codes of the ``skyloft`` command. Stable from 1.0; documented in docs/guides/cli.md.

``skyloft doctor`` is the one exception: it exits with the worst check level
(0 clean, 1 warnings, 2 errors) so a script can gate on it.
"""

from __future__ import annotations

from enum import IntEnum


class ExitCode(IntEnum):
    OK = 0  # done
    FAILED = 1  # the command ran and refused or failed: verification, drift, a declined prompt
    USAGE = 2  # wrong arguments: a bad option value, an unknown snapshot, an empty secret
    CORE_RUNNING = 3  # the command needs the core stopped (restore, secret rotate-key)
