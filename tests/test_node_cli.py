"""Tests for the node CLI."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from rescene import node_cli

FINGERPRINT = "SHA256:6zkijTPdPT6WfS5rwH9cKmrjcUOEAXfeneFegE8bUbw"
HOST = "connect.bjb1.seetacloud.com"
PORT = 39228


@pytest.fixture()
def registry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    path = tmp_path / "nodes.json"
    monkeypatch.setenv("RESCENE_NODES_FILE", str(path))
    identity = tmp_path / "id_test"
    identity.write_text("test-private-key\n", encoding="utf-8")
    return path, identity


def _register(path: Path, identity: Path) -> node_cli.Node:
    node = node_cli.Node(
        name="5090",
        host=HOST,
        port=PORT,
        user="root",
        identity=str(identity),
        root="/root/ReScene",
        data_root="/root/autodl-tmp/rescene",
        host_key=FINGERPRINT,
    )
    node_cli.save_nodes(path, {node.name: node})
    return node


def _add_args(identity: Path, *extra: str) -> list[str]:
    return [
        "add",
        "5090",
        "--host",
        HOST,
        "--port",
        str(PORT),
        "--identity",
        str(identity),
        "--root",
        "/root/ReScene",
        "--data-root",
        "/root/autodl-tmp/rescene",
        *extra,
    ]


def _stub_scan(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(node_cli, "scan_host_key", lambda node, expected=None: ("ssh-ed25519", FINGERPRINT))


def test_add_writes_registry_without_credentials(
    registry: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    path, identity = registry
    _stub_scan(monkeypatch)
    pinned: list[bool] = []

    def pin(node: node_cli.Node, known_hosts: Path, expected: str, *, force: bool) -> bool:
        pinned.append(force)
        return True

    monkeypatch.setattr(node_cli, "pin_host_key", pin)
    assert node_cli.main(_add_args(identity, "--host-key", FINGERPRINT)) == 0
    document = json.loads(path.read_text(encoding="utf-8"))
    assert document == {
        "version": 1,
        "nodes": {
            "5090": {
                "host": HOST,
                "port": PORT,
                "user": "root",
                "identity": str(identity.resolve()),
                "root": "/root/ReScene",
                "data_root": "/root/autodl-tmp/rescene",
                "host_key": FINGERPRINT,
            }
        },
    }
    assert pinned == [False]
    output = capsys.readouterr().out
    assert f"registered 5090: root@{HOST}:{PORT} root=/root/ReScene" in output
    assert f"host key: {FINGERPRINT} (pinned)" in output
    assert "key authentication: ok" in output
    assert "password" not in path.read_text(encoding="utf-8").lower()


def test_add_records_scanned_key_when_none_is_given(
    registry: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    path, identity = registry
    _stub_scan(monkeypatch)
    monkeypatch.setattr(node_cli, "pin_host_key", lambda node, known_hosts, expected, *, force: True)
    assert node_cli.main(_add_args(identity)) == 0
    assert json.loads(path.read_text(encoding="utf-8"))["nodes"]["5090"]["host_key"] == FINGERPRINT
    assert f"host key: {FINGERPRINT} (scanned)" in capsys.readouterr().out


def test_add_replaces_existing_node_only_with_force(
    registry: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    path, identity = registry
    _register(path, identity)
    _stub_scan(monkeypatch)
    monkeypatch.setattr(node_cli, "pin_host_key", lambda node, known_hosts, expected, *, force: True)
    assert node_cli.main(_add_args(identity, "--host-key", FINGERPRINT)) == 2
    assert "already registered; use --force" in capsys.readouterr().err
    assert node_cli.main(_add_args(identity, "--host-key", FINGERPRINT, "--force")) == 0


def test_add_reports_authentication_failure_and_keeps_registry(
    registry: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    path, identity = registry
    _stub_scan(monkeypatch)
    monkeypatch.setattr(node_cli, "pin_host_key", lambda node, known_hosts, expected, *, force: False)
    assert node_cli.main(_add_args(identity, "--host-key", FINGERPRINT)) == 1
    assert "key authentication: failed" in capsys.readouterr().out
    assert json.loads(path.read_text(encoding="utf-8"))["nodes"]["5090"]["host_key"] == FINGERPRINT


def test_add_rejects_scanned_key_that_differs_and_writes_nothing(
    registry: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    path, identity = registry
    stderr = "debug1: Server host key: ssh-ed25519 SHA256:AAAABBBBCCCCDDDDEEEEFFFFGGGGHHHHIIIIJJJJKKK\n"
    stderr += "root@host: Permission denied (publickey).\n"

    def fake_run(argv: list[str], *, capture: bool, timeout: float | None = None) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(argv, 255, "", stderr)

    monkeypatch.setattr(node_cli, "_run", fake_run)
    assert node_cli.main(_add_args(identity, "--host-key", FINGERPRINT)) == 2
    assert "host key mismatch" in capsys.readouterr().err
    assert not path.exists()


def test_add_selects_the_expected_key_from_several_candidates(
    registry: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    path, identity = registry
    stderr = (
        "debug1: Server host key: ecdsa-sha2-nistp256 SHA256:AAAABBBBCCCCDDDDEEEEFFFFGGGGHHHHIIIIJJJJKKK\n"
        f"debug1: Server host key: ssh-ed25519 {FINGERPRINT}\n"
    )
    monkeypatch.setattr(
        node_cli, "_run", lambda argv, *, capture, timeout=None: subprocess.CompletedProcess(argv, 255, "", stderr)
    )
    node = node_cli.Node(
        name="5090",
        host=HOST,
        port=PORT,
        user="root",
        identity=str(identity),
        root="/root/ReScene",
    )
    assert node_cli.scan_host_key(node, FINGERPRINT) == ("ssh-ed25519", FINGERPRINT)
    assert node_cli.scan_host_key(node) == ("ssh-ed25519", FINGERPRINT)


def test_ssh_argv_pins_identity_and_known_hosts(tmp_path: Path) -> None:
    node = node_cli.Node(
        name="5090",
        host=HOST,
        port=PORT,
        user="root",
        identity=str(tmp_path / "id_test"),
        root="/root/ReScene",
    )
    known_hosts = tmp_path / "known_hosts"
    argv = node_cli.ssh_argv(node, known_hosts, batch=True, command=["true"])
    assert argv[0] == "ssh"
    assert argv[argv.index("-p") + 1] == str(PORT)
    assert argv[argv.index("-i") + 1] == str(tmp_path / "id_test")
    assert "StrictHostKeyChecking=yes" in argv
    assert f"UserKnownHostsFile={known_hosts}" in argv
    assert "BatchMode=yes" in argv
    assert argv[-2:] == [f"root@{HOST}", "true"]
    assert "BatchMode=yes" not in node_cli.ssh_argv(node, known_hosts, batch=False)


def test_exec_runs_command_through_bash_and_propagates_status(
    registry: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    path, identity = registry
    _register(path, identity)
    seen: list[list[str]] = []

    def fake_run(argv: list[str], *, capture: bool, timeout: float | None = None) -> subprocess.CompletedProcess[str]:
        seen.append(list(argv))
        return subprocess.CompletedProcess(argv, 7)

    monkeypatch.setattr(node_cli, "_run", fake_run)
    assert node_cli.main(["exec", "5090", "--", "echo", "hi"]) == 7
    assert seen[0][-3:] == ["bash", "-lc", "'echo hi'"]
    assert seen[0][-4] == f"root@{HOST}"


def test_exec_requires_a_command(registry: tuple[Path, Path]) -> None:
    path, identity = registry
    _register(path, identity)
    assert node_cli.main(["exec", "5090", "--"]) == 2


def test_worker_runs_workerctl_from_the_checkout(registry: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch) -> None:
    path, identity = registry
    _register(path, identity)
    seen: list[list[str]] = []

    def fake_run(argv: list[str], *, capture: bool, timeout: float | None = None) -> subprocess.CompletedProcess[str]:
        seen.append(list(argv))
        return subprocess.CompletedProcess(argv, 0)

    monkeypatch.setattr(node_cli, "_run", fake_run)
    assert node_cli.main(["worker", "5090", "status"]) == 0
    assert seen[0][-1] == "cd /root/ReScene && ./workerctl status"
    with pytest.raises(SystemExit):
        node_cli.main(["worker", "5090", "explode"])


def test_remove_deletes_entry(registry: tuple[Path, Path], capsys: pytest.CaptureFixture[str]) -> None:
    path, identity = registry
    _register(path, identity)
    assert node_cli.main(["remove", "5090"]) == 0
    assert json.loads(path.read_text(encoding="utf-8"))["nodes"] == {}
    assert "removed 5090" in capsys.readouterr().out


def test_remove_and_show_reject_unknown_node(registry: tuple[Path, Path], capsys: pytest.CaptureFixture[str]) -> None:
    path, identity = registry
    _register(path, identity)
    assert node_cli.main(["remove", "4090"]) == 2
    assert node_cli.main(["show", "4090"]) == 2
    assert "is not registered" in capsys.readouterr().err


def test_show_prints_one_node(registry: tuple[Path, Path], capsys: pytest.CaptureFixture[str]) -> None:
    path, identity = registry
    _register(path, identity)
    assert node_cli.main(["show", "5090"]) == 0
    document = json.loads(capsys.readouterr().out)
    assert document["nodes"]["5090"]["host"] == HOST
    assert document["version"] == 1


def test_broken_registry_reports_the_file(registry: tuple[Path, Path], capsys: pytest.CaptureFixture[str]) -> None:
    path, _identity = registry
    path.write_text("{not json", encoding="utf-8")
    assert node_cli.main(["list"]) == 2
    assert str(path) in capsys.readouterr().err


def test_list_reports_an_empty_registry(registry: tuple[Path, Path], capsys: pytest.CaptureFixture[str]) -> None:
    assert node_cli.main(["list"]) == 0
    assert "no nodes registered" in capsys.readouterr().out


def test_list_prints_registered_nodes(registry: tuple[Path, Path], capsys: pytest.CaptureFixture[str]) -> None:
    path, identity = registry
    _register(path, identity)
    assert node_cli.main(["list"]) == 0
    lines = capsys.readouterr().out.strip().splitlines()
    assert lines[0] == "NAME\tENDPOINT\tROOT\tHOST KEY"
    assert lines[1] == f"5090\troot@{HOST}:{PORT}\t/root/ReScene\t{FINGERPRINT}"
