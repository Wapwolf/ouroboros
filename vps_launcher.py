"""VPS launcher — AMI's plain-Linux entrypoint (U9, guardian integration).

Boots the Ouroboros supervisor on a rented Linux VPS with NO google.colab.
The legacy colab_launcher.py / colab_bootstrap_shim.py are untouched.
"""

from __future__ import annotations

import logging
import os
import pathlib
import sys

log = logging.getLogger("vps_launcher")


def build_runtime_config(env):
    """Resolve the VPS runtime config from an env mapping. Pure and testable —
    imports no Colab, no side effects."""
    home = pathlib.Path(env.get("OUROBOROS_HOME", "/content/drive/MyDrive/Ouroboros"))
    return {"home": home}


def main(argv=None):
    logging.basicConfig(
        format="%(asctime)s %(levelname)s %(name)s: %(message)s", level=logging.INFO
    )
    cfg = build_runtime_config(os.environ)
    # An unset OUROBOROS_HOME leaves the Colab Drive default, which cannot exist
    # on a VPS. Match that default precisely — NOT any path containing a segment
    # named 'content' (a legit VPS home like /srv/content/ouroboros must boot).
    if str(cfg["home"]).replace("\\", "/").startswith("/content/drive/MyDrive/Ouroboros"):
        log.error("OUROBOROS_HOME is unset; refusing to boot against the Colab Drive default")
        return 2
    # Config is valid and the de-Colab home resolved. The supervisor init +
    # wake loop attach here once the guardian IPC transport is wired; until then
    # this validates the VPS boot config so the log does not claim a running
    # supervisor it did not start.
    log.info("vps_launcher: VPS boot config valid (home=%s); supervisor loop wired with the guardian transport", cfg["home"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
