"""Register remote GPU nodes and drive them over SSH.

The registry lives in ``~/.rescene/nodes.json`` and never stores credentials: a
node is an SSH endpoint plus a pinned host key fingerprint and a private
known_hosts file. ``RESCENE_NODES_FILE`` moves both files together.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass, replace
from pathlib import Path

NAME_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,31}$")
FINGERPRINT_PATTERN = re.compile(r"^SHA256:[A-Za-z0-9+/=]+$")
FINGERPRINT_SCAN = re.compile(r"SHA256:[A-Za-z0-9+/=]+")
HOST_KEY_SCAN = re.compile(r"Server host key: (\S+) (SHA256:[A-Za-z0-9+/=]+)")
CONNECTION_ERROR_SCAN = re.compile(r"Host key verification failed|Permission denied|Connection refused|timed out")

WORKER_ACTIONS = (
    "bootstrap",
    "start",
    "drain",
    "stop",
    "status",
    "logs",
    "smoke",
    "sync-runtime",
    "sync-models",
)
PROBE_TIMEOUT = 60.0


class NodeCliError(RuntimeError):
    """A node CLI failure reported as ``rescene-node: <message>``."""


@dataclass(frozen=True)
class Node:
    """A registered node."""

    name: str
    host: str
    port: int
    user: str
    identity: str
    root: str
    data_root: str | None = None
    host_key: str | None = None

    @property
    def endpoint(self) -> str:
        return f"{self.user}@{self.host}:{self.port}"

    def record(self) -> dict[str, object]:
        record: dict[str, object] = {
            "host": self.host,
            "port": self.port,
            "user": self.user,
            "identity": self.identity,
            "root": self.root,
        }
        if self.data_root:
            record["data_root"] = self.data_root
        if self.host_key:
            record["host_key"] = self.host_key
        return record


def registry_path() -> Path:
    override = os.environ.get("RESCENE_NODES_FILE")
    if override:
        return Path(override).expanduser()
    return Path.home() / ".rescene" / "nodes.json"


def known_hosts_path(registry: Path) -> Path:
    """Return the private known_hosts file that belongs to ``registry``."""
    return registry.parent / "known_hosts"


def _invalid(registry: Path, detail: str) -> NodeCliError:
    return NodeCliError(f"invalid node registry {registry}: {detail}")


def _parse_node(registry: Path, name: object, record: object) -> Node:
    if not isinstance(name, str) or not NAME_PATTERN.match(name):
        raise _invalid(registry, f"bad node name {name!r}")
    if not isinstance(record, dict):
        raise _invalid(registry, f"node '{name}' must be an object")
    for field in ("host", "user", "identity", "root"):
        value = record.get(field)
        if not isinstance(value, str) or not value:
            raise _invalid(registry, f"node '{name}' field '{field}' must be a non-empty string")
    port = record.get("port")
    if not isinstance(port, int) or isinstance(port, bool) or not 1 <= port <= 65535:
        raise _invalid(registry, f"node '{name}' field 'port' must be an integer within 1-65535")
    data_root = record.get("data_root")
    if data_root is not None and (not isinstance(data_root, str) or not data_root):
        raise _invalid(registry, f"node '{name}' field 'data_root' must be a non-empty string")
    host_key = record.get("host_key")
    if host_key is not None and (not isinstance(host_key, str) or not FINGERPRINT_PATTERN.match(host_key)):
        raise _invalid(registry, f"node '{name}' field 'host_key' must be a SHA256: fingerprint")
    return Node(
        name=name,
        host=record["host"],
        port=port,
        user=record["user"],
        identity=record["identity"],
        root=record["root"],
        data_root=data_root,
        host_key=host_key,
    )


def load_nodes(registry: Path) -> dict[str, Node]:
    """Load the registry; a missing file is an empty registry."""
    if not registry.exists():
        return {}
    try:
        document = json.loads(registry.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise NodeCliError(f"cannot read node registry {registry}: {error}") from error
    if not isinstance(document, dict):
        raise _invalid(registry, "expected a JSON object")
    version = document.get("version")
    if version != 1:
        raise _invalid(registry, f"unsupported version {version!r}")
    raw_nodes = document.get("nodes")
    if not isinstance(raw_nodes, dict):
        raise _invalid(registry, "'nodes' must be an object")
    return {name: _parse_node(registry, name, record) for name, record in raw_nodes.items()}


def save_nodes(registry: Path, nodes: dict[str, Node]) -> None:
    """Write the registry atomically with owner-only permissions."""
    document = {"version": 1, "nodes": {name: nodes[name].record() for name in sorted(nodes)}}
    payload = json.dumps(document, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    registry.parent.mkdir(parents=True, exist_ok=True)
    handle, temp_name = tempfile.mkstemp(dir=registry.parent, prefix=f"{registry.name}.", suffix=".tmp")
    temp_path = Path(temp_name)
    try:
        with os.fdopen(handle, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(payload)
        os.chmod(temp_path, 0o600)
        try:
            os.replace(temp_path, registry)
        except OSError as error:
            raise NodeCliError(f"cannot write node registry {registry}: {error}") from error
    except BaseException:
        temp_path.unlink(missing_ok=True)
        raise


def known_hosts_host(node: Node) -> str:
    """Return the known_hosts entry name for a node endpoint."""
    return f"[{node.host}]:{node.port}"


def ssh_argv(
    node: Node,
    known_hosts: Path,
    *,
    batch: bool,
    strict: str = "yes",
    command: Sequence[str] | None = None,
) -> list[str]:
    """Build an ssh invocation that ignores ``~/.ssh/config``."""
    argv = [
        "ssh",
        "-o",
        "ConnectTimeout=15",
        "-o",
        "IdentitiesOnly=yes",
        "-o",
        f"StrictHostKeyChecking={strict}",
        "-o",
        f"UserKnownHostsFile={known_hosts}",
        "-o",
        "LogLevel=ERROR",
        "-i",
        node.identity,
        "-p",
        str(node.port),
    ]
    if batch:
        argv.extend(["-o", "BatchMode=yes"])
    argv.append(f"{node.user}@{node.host}")
    if command:
        argv.extend(command)
    return argv


def _run(
    argv: Sequence[str],
    *,
    capture: bool,
    timeout: float | None = None,
) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            list(argv),
            capture_output=capture,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
    except FileNotFoundError as error:
        raise NodeCliError(f"required command not found: {argv[0]}") from error
    except subprocess.TimeoutExpired as error:
        raise NodeCliError(f"command timed out after {timeout:g}s: {shlex.join(list(argv))}") from error


def _failure_detail(result: subprocess.CompletedProcess[str]) -> str:
    text = ((result.stderr or "") + (result.stdout or "")).strip()
    if not text:
        return f"exit status {result.returncode}"
    lines = [line for line in text.splitlines() if line.strip()]
    matches = [line for line in lines if CONNECTION_ERROR_SCAN.search(line)]
    return (matches or lines)[-1].strip()


def scan_host_key(node: Node, expected: str | None = None) -> tuple[str, str]:
    """Read the host key that ``node`` presents, before anything is trusted."""
    with tempfile.TemporaryDirectory(prefix="rescene-node-") as directory:
        empty = Path(directory) / "known_hosts"
        empty.touch()
        argv = [
            "ssh",
            "-vv",
            "-o",
            "BatchMode=yes",
            "-o",
            "ConnectTimeout=15",
            "-o",
            "StrictHostKeyChecking=no",
            "-o",
            f"UserKnownHostsFile={empty}",
            "-o",
            "IdentitiesOnly=yes",
            "-i",
            node.identity,
            "-p",
            str(node.port),
            f"{node.user}@{node.host}",
            "true",
        ]
        result = _run(argv, capture=True, timeout=PROBE_TIMEOUT)
        matches = HOST_KEY_SCAN.findall(result.stderr or "")
    if not matches:
        raise NodeCliError(f"cannot scan host key of {node.endpoint}: {_failure_detail(result)}")
    if expected is None:
        return matches[-1]
    for key_type, fingerprint in matches:
        if fingerprint == expected:
            return key_type, fingerprint
    raise NodeCliError(
        f"host key mismatch for {node.endpoint}: scanned {matches[-1][1]}, expected {expected}; "
        "verify the fingerprint out of band before using --force"
    )


def known_host_fingerprints(known_hosts: Path, node: Node) -> list[str]:
    """Return the fingerprints pinned for ``node`` in ``known_hosts``."""
    if not known_hosts.exists():
        return []
    result = _run(["ssh-keygen", "-l", "-F", known_hosts_host(node), "-f", str(known_hosts)], capture=True)
    return FINGERPRINT_SCAN.findall(result.stdout or "")


def pin_host_key(node: Node, known_hosts: Path, expected: str, *, force: bool) -> bool:
    """Pin ``expected`` into ``known_hosts``; return whether key auth succeeded."""
    known_hosts.parent.mkdir(parents=True, exist_ok=True)
    known_hosts.touch(mode=0o600, exist_ok=True)
    host = known_hosts_host(node)
    if force:
        _run(["ssh-keygen", "-R", host, "-f", str(known_hosts)], capture=True)
    probe = _run(
        ssh_argv(node, known_hosts, batch=True, strict="accept-new", command=["true"]),
        capture=True,
        timeout=PROBE_TIMEOUT,
    )
    authenticated = probe.returncode == 0
    pinned = known_host_fingerprints(known_hosts, node)
    if expected not in pinned:
        _run(["ssh-keygen", "-R", host, "-f", str(known_hosts)], capture=True)
        hint = (
            "; re-run with --force to replace the pinned key"
            if "Host key verification failed" in (probe.stderr or "")
            else "; verify the fingerprint out of band before using --force"
        )
        raise NodeCliError(
            f"cannot pin host key for {node.endpoint}: known_hosts has {pinned[0] if pinned else 'no entry'}, "
            f"expected {expected}{hint}"
        )
    os.chmod(known_hosts, 0o600)
    return authenticated


def _node_options(args: argparse.Namespace) -> Node:
    """Build a node from ``add`` arguments, validating every field."""
    if not NAME_PATTERN.match(args.name):
        raise NodeCliError(
            f"invalid node name '{args.name}': use 1-32 characters of A-Z a-z 0-9 . _ - starting with a letter or digit"
        )
    host = args.host.strip()
    user = args.user.strip()
    if not host or any(character.isspace() for character in host):
        raise NodeCliError("--host must be non-empty and contain no whitespace")
    if not user or any(character.isspace() for character in user):
        raise NodeCliError("--user must be non-empty and contain no whitespace")
    if not 1 <= args.port <= 65535:
        raise NodeCliError(f"invalid --port {args.port}: use 1-65535")
    if not args.root.startswith("/"):
        raise NodeCliError("--root must be an absolute path on the node")
    if args.data_root is not None and not args.data_root.startswith("/"):
        raise NodeCliError("--data-root must be an absolute path on the node")
    identity = Path(args.identity).expanduser()
    if not identity.is_file():
        raise NodeCliError(f"identity file not found: {identity}")
    if args.host_key is not None and not FINGERPRINT_PATTERN.match(args.host_key):
        raise NodeCliError("--host-key must be a SHA256: fingerprint")
    return Node(
        name=args.name,
        host=host,
        port=args.port,
        user=user,
        identity=str(identity.resolve()),
        root=args.root,
        data_root=args.data_root,
        host_key=args.host_key,
    )


def _require(nodes: dict[str, Node], name: str) -> Node:
    if name not in nodes:
        known = ", ".join(sorted(nodes)) or "none"
        raise NodeCliError(f"node '{name}' is not registered (registered: {known})")
    return nodes[name]


def _strip_separator(tokens: list[str]) -> list[str]:
    return tokens[1:] if tokens[:1] == ["--"] else list(tokens)


def _command_add(args: argparse.Namespace) -> int:
    registry = registry_path()
    nodes = load_nodes(registry)
    node = _node_options(args)
    if node.name in nodes and not args.force:
        raise NodeCliError(f"node '{node.name}' is already registered; use --force to replace it")
    expected = node.host_key
    _key_type, fingerprint = scan_host_key(node, expected)
    node = replace(node, host_key=expected or fingerprint)
    authenticated = pin_host_key(node, known_hosts_path(registry), node.host_key or "", force=args.force)
    nodes[node.name] = node
    save_nodes(registry, nodes)
    print(f"registered {node.name}: {node.endpoint} root={node.root}")
    print(f"host key: {node.host_key} ({'pinned' if expected else 'scanned'})")
    print(f"key authentication: {'ok' if authenticated else 'failed'}")
    print(f"known_hosts: {known_hosts_path(registry)}")
    return 0 if authenticated else 1


def _command_list(_args: argparse.Namespace) -> int:
    nodes = load_nodes(registry_path())
    if not nodes:
        print("no nodes registered")
        return 0
    print("NAME\tENDPOINT\tROOT\tHOST KEY")
    for name in sorted(nodes):
        node = nodes[name]
        print(f"{node.name}\t{node.endpoint}\t{node.root}\t{node.host_key or '-'}")
    return 0


def _command_show(args: argparse.Namespace) -> int:
    node = _require(load_nodes(registry_path()), args.name)
    document = {"version": 1, "nodes": {node.name: node.record()}}
    print(json.dumps(document, ensure_ascii=False, indent=2, sort_keys=True))
    return 0


def _command_remove(args: argparse.Namespace) -> int:
    registry = registry_path()
    nodes = load_nodes(registry)
    _require(nodes, args.name)
    del nodes[args.name]
    save_nodes(registry, nodes)
    print(f"removed {args.name}")
    return 0


def _command_ssh(args: argparse.Namespace) -> int:
    registry = registry_path()
    node = _require(load_nodes(registry), args.name)
    command = _strip_separator(args.remote)
    argv = ssh_argv(node, known_hosts_path(registry), batch=False, command=command or None)
    return _run(argv, capture=False).returncode


def _command_exec(args: argparse.Namespace) -> int:
    registry = registry_path()
    node = _require(load_nodes(registry), args.name)
    tokens = _strip_separator(args.remote)
    if not tokens:
        raise NodeCliError("exec requires a command, e.g. rescene-node exec 5090 -- cat /root/ReScene/VERSION")
    command = ["bash", "-lc", shlex.quote(shlex.join(tokens))]
    argv = ssh_argv(node, known_hosts_path(registry), batch=True, command=command)
    return _run(argv, capture=False).returncode


def _command_worker(args: argparse.Namespace) -> int:
    registry = registry_path()
    node = _require(load_nodes(registry), args.name)
    command = [f"cd {shlex.quote(node.root)} && ./workerctl {args.action}"]
    argv = ssh_argv(node, known_hosts_path(registry), batch=args.action != "logs", command=command)
    return _run(argv, capture=False).returncode


def _remote(
    node: Node, known_hosts: Path, command: str, timeout: float = PROBE_TIMEOUT
) -> subprocess.CompletedProcess[str]:
    argv = ssh_argv(node, known_hosts, batch=True, command=[command])
    return _run(argv, capture=True, timeout=timeout)


def _command_doctor(args: argparse.Namespace) -> int:
    registry = registry_path()
    node = _require(load_nodes(registry), args.name)
    known_hosts = known_hosts_path(registry)
    problems = 0

    identity = Path(node.identity)
    if identity.is_file():
        print(f"[ok] identity: {identity}")
    else:
        print(f"[fail] identity: {identity} does not exist")
        problems += 1

    pinned = known_host_fingerprints(known_hosts, node)
    if not pinned:
        print(f"[fail] known_hosts: {known_hosts_host(node)} is not pinned in {known_hosts}")
        problems += 1
    elif node.host_key and node.host_key not in pinned:
        print(f"[fail] known_hosts: pinned {pinned[0]}, registry records {node.host_key}")
        problems += 1
    else:
        print(f"[ok] known_hosts: {node.host_key or pinned[0]} in {known_hosts}")

    probe = _remote(node, known_hosts, "true")
    if probe.returncode != 0:
        print(f"[fail] authentication: {_failure_detail(probe)}")
        return 1
    print("[ok] authentication")

    root_check = _remote(node, known_hosts, f"test -d {shlex.quote(node.root)}")
    if root_check.returncode == 0:
        print(f"[ok] root: {node.root}")
    else:
        print(f"[fail] root: {node.root} is not a directory on the node")
        problems += 1

    workerctl = shlex.quote(f"{node.root}/workerctl")
    workerctl_check = _remote(node, known_hosts, f"test -x {workerctl}")
    if workerctl_check.returncode == 0:
        print(f"[ok] workerctl: {node.root}/workerctl")
    else:
        print(f"[fail] workerctl: {node.root}/workerctl is missing or not executable")
        problems += 1

    def report(label: str, result: subprocess.CompletedProcess[str]) -> None:
        text = (result.stdout or "").strip() or (result.stderr or "").strip()
        if result.returncode == 0 and text:
            for line in text.splitlines():
                print(f"[info] {label}: {line.strip()}")
        else:
            print(f"[info] {label}: unavailable")

    gpu = _remote(
        node,
        known_hosts,
        "nvidia-smi --query-gpu=name,memory.total,driver_version --format=csv,noheader",
    )
    report("gpu", gpu)
    report("worker", _remote(node, known_hosts, f"cd {shlex.quote(node.root)} && ./workerctl status"))
    report("disk", _remote(node, known_hosts, f"df -h {shlex.quote(node.root)}"))
    return 1 if problems else 0


HANDLERS = {
    "add": _command_add,
    "list": _command_list,
    "show": _command_show,
    "remove": _command_remove,
    "ssh": _command_ssh,
    "exec": _command_exec,
    "worker": _command_worker,
    "doctor": _command_doctor,
}


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="rescene-node", description="Register remote ReScene GPU nodes.")
    commands = parser.add_subparsers(dest="command", required=True)

    add = commands.add_parser("add", help="register a node, scanning and pinning its host key")
    add.add_argument("name")
    add.add_argument("--host", required=True)
    add.add_argument("--port", type=int, required=True)
    add.add_argument("--identity", required=True, help="private key used for SSH authentication")
    add.add_argument("--user", default="root")
    add.add_argument("--root", default="/root/ReScene", help="checkout on the node")
    add.add_argument("--data-root", dest="data_root", default=None, help="data directory on the node")
    add.add_argument("--host-key", dest="host_key", default=None, help="expected SHA256: host key fingerprint")
    add.add_argument("--force", action="store_true", help="replace an existing node and its pinned host key")

    commands.add_parser("list", help="list registered nodes")

    show = commands.add_parser("show", help="print one node as JSON")
    show.add_argument("name")

    remove = commands.add_parser("remove", help="forget a node")
    remove.add_argument("name")

    ssh = commands.add_parser("ssh", help="open an interactive shell or run a remote command")
    ssh.add_argument("name")
    ssh.add_argument("remote", nargs=argparse.REMAINDER)

    execute = commands.add_parser("exec", help="run one command on the node and return its status")
    execute.add_argument("name")
    execute.add_argument("remote", nargs=argparse.REMAINDER)

    worker = commands.add_parser("worker", help="run workerctl on the node")
    worker.add_argument("name")
    worker.add_argument("action", choices=WORKER_ACTIONS)

    doctor = commands.add_parser("doctor", help="check identity, host key, checkout, GPU and worker")
    doctor.add_argument("name")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        return HANDLERS[args.command](args)
    except NodeCliError as error:
        print(f"rescene-node: {error}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
