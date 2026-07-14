"""De-Colab runtime tests (U9, guardian integration).

AMI must boot on a plain Linux VPS with env-based paths and an env override for
the OpenRouter base URL (R1, R3, R14) — no google.colab on the VPS path. These
tests characterize the workspace-root resolution and pin the new env overrides.
The legacy colab_launcher.py / colab_bootstrap_shim.py are untouched.

Run (UTF-8, as on Linux): PYTHONUTF8=1 python -m pytest tests/test_vps_runtime.py
"""

import importlib
import os
import pathlib

import pytest


def _reload(module_name, env):
    """Reload a module under a specific environment so its module-level path
    default is re-evaluated. Restores os.environ after."""
    saved = dict(os.environ)
    os.environ.clear()
    os.environ.update(env)
    try:
        mod = importlib.import_module(module_name)
        return importlib.reload(mod)
    finally:
        os.environ.clear()
        os.environ.update(saved)


def test_supervisor_state_defaults_to_drive_when_no_env():
    """Characterization: with no OUROBOROS_HOME set, the Colab Drive default is
    preserved (so the legacy Colab path is unchanged)."""
    mod = _reload("supervisor.state", {})
    # Compare via the same Path constructor so the check is platform-neutral
    # (Windows renders separators differently; the Path value is what matters).
    assert mod.DRIVE_ROOT == pathlib.Path("/content/drive/MyDrive/Ouroboros")


def test_supervisor_state_uses_ouroboros_home_env_when_set():
    """De-Colab: OUROBOROS_HOME overrides the Drive default so the supervisor
    resolves its state/queue/log paths under the VPS workspace, not Drive."""
    mod = _reload("supervisor.state", {"OUROBOROS_HOME": "/workspace/ouroboros"})
    assert mod.DRIVE_ROOT == pathlib.Path("/workspace/ouroboros")
    # Derived paths follow the new root.
    assert str(mod.STATE_PATH).replace("\\", "/").endswith(
        "workspace/ouroboros/state/state.json"
    )


@pytest.mark.parametrize(
    "module_name",
    ["supervisor.state", "supervisor.queue", "supervisor.git_ops", "supervisor.workers"],
)
def test_all_four_supervisor_modules_honor_ouroboros_home(module_name):
    """All four Drive-defaulting supervisor modules must resolve the env home so
    a VPS boot has no /content/drive path anywhere in the supervisor."""
    mod = _reload(module_name, {"OUROBOROS_HOME": "/vps/home"})
    assert mod.DRIVE_ROOT == pathlib.Path("/vps/home")


def test_llm_base_url_default_preserved_when_env_unset():
    """R14: the OpenRouter base URL default is unchanged when no override is set,
    so the model seam behaves identically to today."""
    from ouroboros.llm import LLMClient

    saved = os.environ.pop("OPENROUTER_BASE_URL", None)
    try:
        client = LLMClient(api_key="x")
        assert client._base_url == "https://openrouter.ai/api/v1"
    finally:
        if saved is not None:
            os.environ["OPENROUTER_BASE_URL"] = saved


def test_llm_base_url_env_override_honored(monkeypatch):
    """R14: OPENROUTER_BASE_URL overrides the constructor default, keeping the
    model backend a swappable seam (no explicit arg needed to repoint it)."""
    from ouroboros.llm import LLMClient

    monkeypatch.setenv("OPENROUTER_BASE_URL", "https://my-proxy.example/v1")
    client = LLMClient(api_key="x")
    assert client._base_url == "https://my-proxy.example/v1"


def test_vps_launcher_imports_without_google_colab():
    """The VPS entrypoint must import cleanly on a host with no google.colab
    installed — that is the whole point of de-Colab (R1). Importing the module
    must not pull in any colab dependency."""
    import ast
    import pathlib as _pl

    src = _pl.Path(__file__).resolve().parent.parent / "vps_launcher.py"
    assert src.exists(), "vps_launcher.py must exist at the fork root"
    tree = ast.parse(src.read_text(encoding="utf-8"))
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module)
    colab = [m for m in imported if "google.colab" in m or m == "google.colab"]
    assert colab == [], f"vps_launcher must not import colab modules: {colab}"


def test_vps_launcher_config_resolves_home_from_env():
    """The VPS launcher resolves its workspace home from OUROBOROS_HOME."""
    import vps_launcher

    cfg = vps_launcher.build_runtime_config({"OUROBOROS_HOME": "/workspace/ouroboros"})
    assert cfg["home"] == pathlib.Path("/workspace/ouroboros")


def test_vps_launcher_main_refuses_the_colab_drive_default(monkeypatch):
    """On a VPS, an unset OUROBOROS_HOME leaves the Colab Drive default, which
    cannot exist here. main() must fail loudly (non-zero) rather than boot
    against a bad path."""
    import vps_launcher

    monkeypatch.delenv("OUROBOROS_HOME", raising=False)
    assert vps_launcher.main() == 2


def test_vps_launcher_accepts_legit_path_with_content_segment(monkeypatch, tmp_path):
    """Finding #3: the home guard must not false-reject a legitimate VPS path
    just because a directory segment happens to be named 'content'
    (e.g. /srv/content-team/ouroboros). Only the actual Colab Drive default is
    refused."""
    import vps_launcher
    from tests.test_guardian_client import FakeGuardian

    # A path with an exact 'content' segment (the over-broad guard's trigger).
    legit = tmp_path / "content" / "ouroboros"
    legit.mkdir(parents=True)
    monkeypatch.setenv("OUROBOROS_HOME", str(legit))
    # main (U16) runs a real wake cycle now, so give it a guardian answering
    # no-pending-session — the clean stray-start exit proves the guard passed.
    guardian = FakeGuardian()
    try:
        monkeypatch.setenv("GUARDIAN_IPC_URL", guardian.url)
        monkeypatch.setenv("GUARDIAN_IPC_TOKEN", guardian.token)
        # A legit path with a 'content' component must NOT be refused (returns 0).
        assert vps_launcher.main() == 0
    finally:
        guardian.close()
