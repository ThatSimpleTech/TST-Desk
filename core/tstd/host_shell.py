"""The shell that runs the agent's commands on this computer (TD-5579).

Models write bash. ``/bin/sh`` is dash on Debian and Ubuntu, where ``[[ ]]``,
``source``, arrays and ``set -o pipefail`` are errors, so a command runs in
bash where bash is installed. It is started with ``-c`` and is no login
shell, so it reads no profile. What decides whether a command asks reads the
line as either shell would (:mod:`tstd.policy_shell`).

The container of an unattended run has its image's ``/bin/sh``, and Windows
has ``cmd /c``: neither comes from here.
"""

from __future__ import annotations

import shutil
from functools import cache

SH = "/bin/sh"


@cache
def host_shell() -> str:
    """bash when it is installed, else ``/bin/sh``. Looked up once."""
    return shutil.which("/bin/bash") or shutil.which("bash") or SH
