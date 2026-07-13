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
    # on a VPS. Fail loudly rather than write to a bad path.
    if str(cfg["home"]).startswith("/content/drive") or "content" in cfg["home"].parts:
        log.error("OUROBOROS_HOME is unset; refusing to boot against the Colab Drive default")
        return 2
    log.info("vps_launcher: booting supervisor with home=%s", cfg["home"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
