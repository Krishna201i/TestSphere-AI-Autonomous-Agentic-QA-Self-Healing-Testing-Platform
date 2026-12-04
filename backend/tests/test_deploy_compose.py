"""The production compose file keeps the host safe from what the app runs.

The Docker socket is root on the host: only the sandbox gate may hold it, with
no secrets and no way out.  Every container is capped, and the worker's
browser is the first thing the kernel kills when memory runs out.
"""

from pathlib import Path

import yaml

COMPOSE = Path(__file__).resolve().parents[2] / "deploy" / "aws-ec2" / "docker-compose.yml"
SERVICES = yaml.safe_load(COMPOSE.read_text(encoding="utf-8"))["services"]
NETWORKS = yaml.safe_load(COMPOSE.read_text(encoding="utf-8"))["networks"]


def _mounts_socket(service: dict) -> bool:
    return any("docker.sock" in str(v) for v in service.get("volumes") or [])


def test_only_the_sandbox_gate_holds_the_docker_socket():
    assert [name for name, s in SERVICES.items() if _mounts_socket(s)] == ["sandbox-gate"]
    assert not any("group_add" in s for name, s in SERVICES.items() if name != "sandbox-gate")


def test_the_gate_has_no_secrets_and_no_way_out():
    gate = SERVICES["sandbox-gate"]
    assert "env_file" not in gate and "ports" not in gate
    assert gate["networks"] == ["sandbox-gate"] and NETWORKS["sandbox-gate"]["internal"] is True
    assert gate["read_only"] is True and gate["cap_drop"] == ["ALL"]
    assert "no-new-privileges:true" in gate["security_opt"]
    # Only the worker shares its network
    assert sorted(n for n, s in SERVICES.items() if "sandbox-gate" in (s.get("networks") or [])) == ["sandbox-gate", "worker"]
    assert SERVICES["worker"]["environment"]["SANDBOX_GATE_URL"] == "http://sandbox-gate:8100"


def test_every_container_is_capped_and_the_worker_goes_first():
    for name, service in SERVICES.items():
        assert service.get("mem_limit"), f"{name} has no memory limit"
    worker = SERVICES["worker"]["oom_score_adj"]
    assert all(worker > s.get("oom_score_adj", 0) for n, s in SERVICES.items() if n != "worker")
