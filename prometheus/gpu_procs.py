#!/usr/bin/env python3
"""Prometheus exporter: which processes run on which GPU, and whose they are.

Neither dcgm-exporter nor the nvidia-smi based exporters report processes
(DCGM maps them to Kubernetes pods only), so this fills that gap for the
Grafana dashboard (docker/monitoring.yml, service gpu-procs).

Per scrape it runs `nvidia-smi --query-compute-apps` and exports one series per
GPU process:

    soofi_gpu_process_memory_bytes{gpu, uuid, pid, user, uid, command,
                                   container, project} <VRAM bytes>

- user/uid: the process's real uid, named from the HOST's /etc/passwd
  (mounted at PASSWD). A process inside a container usually runs as root.
- container/project: Docker container name and its Compose project, found via
  the container id in /proc/<pid>/cgroup and the Docker API (read-only GETs on
  DOCKER_SOCK). Empty for processes started directly on the host.

Needs `pid: host` (otherwise nvidia-smi and /proc see no host PIDs) and GPU
access with the `utility` capability (which injects nvidia-smi).

Env (defaults): PORT=9401  PASSWD=/host/etc/passwd
                DOCKER_SOCK=/var/run/docker.sock
Stdlib only.
"""
import http.client
import http.server
import json
import os
import re
import socket
import subprocess

PORT = int(os.environ.get("PORT", "9401"))
PASSWD = os.environ.get("PASSWD", "/host/etc/passwd")
DOCKER_SOCK = os.environ.get("DOCKER_SOCK", "/var/run/docker.sock")

CGROUP_ID = re.compile(r"(?:docker-|/docker/)([0-9a-f]{64})")
_containers = {}  # container id -> (name, compose project); ids never reuse


class _UnixConnection(http.client.HTTPConnection):
    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(3)
        self.sock.connect(DOCKER_SOCK)


def container_of(pid):
    try:
        with open(f"/proc/{pid}/cgroup") as f:
            m = CGROUP_ID.search(f.read())
    except OSError:
        return "", ""
    if not m:
        return "", ""
    cid = m.group(1)
    if cid not in _containers:
        name, project = cid[:12], ""
        try:
            conn = _UnixConnection("docker")
            conn.request("GET", f"/containers/{cid}/json")
            resp = conn.getresponse()
            if resp.status == 200:
                info = json.load(resp)
                name = info.get("Name", "").lstrip("/") or name
                labels = (info.get("Config") or {}).get("Labels") or {}
                project = labels.get("com.docker.compose.project", "")
            conn.close()
        except OSError:
            return name, project  # socket missing: don't cache the fallback
        _containers[cid] = (name, project)
    return _containers[cid]


def users():
    names = {}
    try:
        with open(PASSWD) as f:
            for line in f:
                parts = line.split(":")
                if len(parts) > 2:
                    names[parts[2]] = parts[0]
    except OSError:
        pass
    return names


def uid_of(pid):
    try:
        with open(f"/proc/{pid}/status") as f:
            for line in f:
                if line.startswith("Uid:"):
                    return line.split()[1]
    except OSError:
        pass
    return ""


def cmdline_of(pid, fallback):
    try:
        with open(f"/proc/{pid}/cmdline", "rb") as f:
            cmd = f.read().replace(b"\0", b" ").decode(errors="replace").strip()
    except OSError:
        cmd = ""
    cmd = cmd or fallback
    return cmd if len(cmd) <= 200 else cmd[:197] + "..."


def smi(query, what):
    out = subprocess.run(
        ["nvidia-smi", f"--query-{what}={query}", "--format=csv,noheader,nounits"],
        capture_output=True, text=True, timeout=10, check=True,
    ).stdout
    return [[c.strip() for c in line.split(",", query.count(","))]
            for line in out.splitlines() if line.strip()]


def esc(v):
    return v.replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ")


def metrics():
    lines = [
        "# HELP soofi_gpu_process_memory_bytes GPU memory used by a process.",
        "# TYPE soofi_gpu_process_memory_bytes gauge",
    ]
    try:
        index = {uuid: idx for idx, uuid in smi("index,uuid", "gpu")}
        apps = smi("gpu_uuid,pid,used_memory,process_name", "compute-apps")
        ok = 1
    except (OSError, subprocess.SubprocessError):
        index, apps, ok = {}, [], 0
    names = users()
    for uuid, pid, mem, pname in apps:
        uid = uid_of(pid)
        container, project = container_of(pid)
        labels = {
            "gpu": index.get(uuid, ""), "uuid": uuid, "pid": pid,
            "user": names.get(uid, uid), "uid": uid,
            "command": cmdline_of(pid, pname),
            "container": container, "project": project,
        }
        lbl = ",".join(f'{k}="{esc(v)}"' for k, v in labels.items())
        try:
            value = int(mem) * 1024 * 1024  # MiB
        except ValueError:
            value = 0  # "[N/A]"
        lines.append(f"soofi_gpu_process_memory_bytes{{{lbl}}} {value}")
    lines += [
        "# HELP soofi_gpu_procs_up 1 if the last nvidia-smi call succeeded.",
        "# TYPE soofi_gpu_procs_up gauge",
        f"soofi_gpu_procs_up {ok}",
    ]
    return "\n".join(lines) + "\n"


class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path.split("?")[0] != "/metrics":
            self.send_error(404)
            return
        body = metrics().encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; version=0.0.4")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    http.server.ThreadingHTTPServer(("", PORT), Handler).serve_forever()
