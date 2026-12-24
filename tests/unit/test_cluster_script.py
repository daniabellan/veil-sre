"""scripts/cluster.sh agent-access, with a fake kubectl on PATH. No cluster needed."""

from __future__ import annotations

import os
import stat
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "cluster.sh"

FAKE_KUBECTL = """#!/usr/bin/env bash
case "$*" in
  *"config view"*"cluster.server"*) echo https://127.0.0.1:6443 ;;
  *"config view"*"certificate-authority-data"*) echo Q0EK ;;
  *"create token"*) [[ -n "${FAKE_TOKEN:-}" ]] || exit 1; echo "${FAKE_TOKEN}" ;;
  *) ;;
esac
"""


def run_agent_access(tmp_path: Path, token: str | None) -> subprocess.CompletedProcess[str]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    kubectl = bin_dir / "kubectl"
    kubectl.write_text(FAKE_KUBECTL)
    kubectl.chmod(0o755)
    env = {
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "VEIL_AGENT_KUBECONFIG": str(tmp_path / "agent.kubeconfig"),
    }
    if token is not None:
        env["FAKE_TOKEN"] = token
    return subprocess.run(
        ["bash", str(SCRIPT), "agent-access"], capture_output=True, text=True, env=env, check=False
    )


@pytest.fixture
def old_kubeconfig(tmp_path: Path) -> Path:
    path = tmp_path / "agent.kubeconfig"
    path.write_text("previous working kubeconfig\n")
    path.chmod(0o644)
    return path


def test_a_failed_token_request_leaves_the_old_kubeconfig_alone(
    tmp_path: Path, old_kubeconfig: Path
) -> None:
    result = run_agent_access(tmp_path, token=None)
    assert result.returncode != 0
    assert "written" not in result.stderr
    assert old_kubeconfig.read_text() == "previous working kubeconfig\n"
    assert [p.name for p in tmp_path.iterdir() if p.name.startswith("agent.kubeconfig.")] == []


def test_a_new_kubeconfig_replaces_the_old_one_with_mode_600(
    tmp_path: Path, old_kubeconfig: Path
) -> None:
    result = run_agent_access(tmp_path, token="fake-token")
    assert result.returncode == 0, result.stderr
    assert "token: fake-token" in old_kubeconfig.read_text()
    assert stat.S_IMODE(old_kubeconfig.stat().st_mode) == 0o600
    assert "fake-token" not in result.stdout + result.stderr
