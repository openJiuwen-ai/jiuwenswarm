# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""External Linux evidence; never consult the engine's cleanup implementation."""

import asyncio
import json
import os
import re
import select
import signal
import threading
import time
from pathlib import Path


def process_table():
    result = {}
    for directory in Path("/proc").glob("[0-9]*"):
        try:
            fields = (directory / "stat").read_text().rsplit(") ", 1)[1].split()
            result[int(directory.name)] = (int(fields[19]), int(fields[1]), fields[0])
        except (FileNotFoundError, ProcessLookupError):
            continue
    return result


def namespaces(pid):
    return {kind: os.readlink(f"/proc/{pid}/ns/{kind}") for kind in ("pid", "mnt", "net")}


def descriptors(pid):
    links = set()
    for path in Path(f"/proc/{pid}/fd").glob("*"):
        try:
            links.add(os.readlink(path))
        except (FileNotFoundError, ProcessLookupError):
            pass
    return links


def counters(path):
    return {key: int(value) for key, value in (line.split() for line in path.read_text().splitlines())}


async def wait_until(predicate, seconds=10):
    async with asyncio.timeout(seconds):
        while not predicate():
            await asyncio.sleep(0.01)


class Observation:
    """Track a gated finite topology, its namespace members, sockets and leaf groups.

    Polling is not claimed to catch arbitrary fork-and-exit races. Tests hold all
    intended members at explicit gates and assert topology counts before faulting.
    Namespace membership continues to discover descendants after reparenting.
    """

    def __init__(self, root, evidence):
        self.root = root
        self.evidence = Path(evidence)
        self.baseline_namespaces = set(namespaces(os.getpid()).values())
        self.root_start = process_table()[root][0]
        self.handles = {}
        self.identities = {}
        self.namespace_ids = set()
        self.sockets = set()
        self.leaves = set()
        self.history = []
        self.error = None
        self.lock = threading.RLock()
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self._watch, daemon=True)
        self.thread.start()

    def _watch(self):
        while not self.stop.is_set():
            try:
                self.sample()
            except BaseException as exc:
                self.error = exc
                return
            self.stop.wait(0.01)

    def sample(self):
        with self.lock:
            table = process_table()
            known = {pid for pid, start in self.identities.items() if pid in table and table[pid][0] == start}
            if self.root in table and table[self.root][0] == self.root_start:
                known.add(self.root)
            changed = True
            while changed:
                added = {pid for pid, (_, parent, _) in table.items() if parent in known}
                changed = bool(added - known)
                known |= added
            for pid in table:
                if pid == self.root:
                    continue
                try:
                    view = namespaces(pid)
                    if pid not in known and not set(view.values()) & self.namespace_ids:
                        continue
                    known.add(pid)
                    start = table[pid][0]
                    if self.identities.get(pid) != start:
                        fd = os.pidfd_open(pid)
                        if process_table().get(pid, (None,))[0] != start:
                            os.close(fd)
                            continue
                        if pid in self.handles:
                            if not select.select([self.handles[pid]], [], [], 0)[0]:
                                raise AssertionError("live PID identity changed")
                            self.record("reused-pid", {
                                "pid": pid, "old_start": self.identities[pid], "new_start": start,
                            })
                            os.close(self.handles[pid])
                        self.identities[pid] = start
                        self.handles[pid] = fd
                    self.namespace_ids |= set(view.values()) - self.baseline_namespaces
                    self.sockets |= {link for link in descriptors(pid) if link.startswith("socket:[")}
                    for line in Path(f"/proc/{pid}/cgroup").read_text().splitlines():
                        _, controllers, path = line.split(":", 2)
                        if re.search(r"/jiuwenbox/lite-[a-f0-9]+$", path):
                            root = Path("/sys/fs/cgroup")
                            roots = [root / name for name in controllers.split(",")] if controllers else [root]
                            for base in roots:
                                leaf = base / path.lstrip("/")
                                if leaf.is_dir():
                                    self.leaves.add(leaf)
                except (FileNotFoundError, ProcessLookupError):
                    continue
                except PermissionError:
                    if pid in known:
                        if self.exited(pid):
                            self.record("exited-during-proc-read", {"pid": pid})
                            continue
                        raise PermissionError(f"cannot inspect live scoped process {pid}") from None

    def live_pids(self):
        self.check_error()
        with self.lock:
            return {pid for pid, fd in self.handles.items() if not select.select([fd], [], [], 0)[0]}

    def check_error(self):
        if self.error is not None:
            raise AssertionError(f"external observation failed: {self.error!r}")

    def exited(self, pid):
        fd = self.handles.get(pid)
        if fd is not None and select.select([fd], [], [], 0)[0]:
            return True
        state = process_table().get(pid)
        return state is None or state[2] == "Z"

    async def assert_topology(self, workspace, workers=0):
        files = [Path(workspace) / f"{name}.json" for name in ("root", "child", "grandchild", "detached")]
        await wait_until(lambda: all(path.exists() for path in files))
        manifests = [json.loads(path.read_text()) for path in files]

        def complete():
            self.sample()
            matched = set()
            for pid in self.live_pids():
                try:
                    view = namespaces(pid)
                    status_lines = Path(f"/proc/{pid}/status").read_text().splitlines()
                    status = dict(row.split(":", 1) for row in status_lines if ":" in row)
                    inside = int(status["NSpid"].split()[-1])
                    for index, row in enumerate(manifests):
                        if view["pid"] == row["namespace"] and inside == row["pid"]:
                            matched.add(index)
                except (FileNotFoundError, ProcessLookupError):
                    pass
            table = process_table()
            proxy_pids = []
            for pid in self.live_pids():
                try:
                    if Path(os.readlink(f"/proc/{pid}/exe")).name.startswith("python"):
                        count = sum(parent == pid for _, parent, _ in table.values())
                        if count >= workers and workers:
                            proxy_pids.append(pid)
                except (FileNotFoundError, ProcessLookupError):
                    pass
            return len(matched) == 4 and (not workers or bool(proxy_pids))

        await wait_until(complete)
        if len(self.namespace_ids) < 2:
            raise AssertionError(self.namespace_ids)
        if workers:
            if not self.sockets:
                raise AssertionError("network topology was never observed")
        self.record("gated-topology", {"tools": manifests, "expected_workers": workers})

    def record(self, label, values):
        self.history.append({"label": label, "monotonic": time.monotonic(), "values": values})

    def remaining(self):
        with self.lock:
            return self._remaining()

    def _remaining(self):
        self.sample()
        self.check_error()
        remaining = []
        table = process_table()
        for pid, start in self.identities.items():
            if pid in table and table[pid][0] == start:
                remaining.append(f"process:{pid}:{table[pid][2]}")
        for pid in table:
            try:
                for value in namespaces(pid).values():
                    if value in self.namespace_ids:
                        remaining.append(f"namespace:{pid}:{value}")
                for value in descriptors(pid):
                    if value in self.sockets or value in self.namespace_ids:
                        remaining.append(f"descriptor:{pid}:{value}")
            except (FileNotFoundError, ProcessLookupError):
                pass
            except PermissionError:
                if not self.exited(pid):
                    raise PermissionError(f"cannot inspect live process {pid} during cleanup check") from None
        remaining.extend(f"cgroup:{path}" for path in self.leaves if path.exists())
        # TIME_WAIT entries have no live socket inode and are intentionally not leaks.
        for name in ("tcp", "tcp6"):
            for line in Path(f"/proc/net/{name}").read_text().splitlines()[1:]:
                fields = line.split()
                if f"socket:[{fields[9]}]" in self.sockets and fields[3] in ("01", "0A"):
                    remaining.append(f"active-{name}:{fields[9]}")
        return remaining

    async def assert_clean(self, seconds=10):
        try:
            await wait_until(lambda: not self.remaining(), seconds)
        except TimeoutError:
            raise AssertionError(f"external resources remain: {self.remaining()}") from None
        self.record("external-clean", {
            "processes": len(self.identities), "namespaces": sorted(self.namespace_ids),
            "sockets": sorted(self.sockets), "leaves": sorted(map(str, self.leaves)),
        })

    def close(self):
        if not self.handles and self.stop.is_set():
            return
        self.stop.set()
        self.thread.join(3)
        if self.thread.is_alive():
            raise AssertionError("observation thread did not stop")
        self.evidence.parent.mkdir(parents=True, exist_ok=True)
        self.evidence.write_text(json.dumps({
            "root": self.root, "identities": self.identities,
            "namespaces": sorted(self.namespace_ids), "sockets": sorted(self.sockets),
            "leaves": sorted(map(str, self.leaves)), "history": self.history,
            "error": repr(self.error) if self.error else None,
        }, indent=2))
        for fd in self.handles.values():
            os.close(fd)
        self.handles.clear()
        self.check_error()

    def emergency_kill(self):
        for fd in self.handles.values():
            try:
                signal.pidfd_send_signal(fd, signal.SIGKILL)
            except ProcessLookupError:
                pass


TREE_HOLD = """
import json,os,pathlib,socket,sys,time
root=pathlib.Path('/work')
def announce(name):
    (root/(name+'.json')).write_text(json.dumps({'pid':os.getpid(),'namespace':os.readlink('/proc/self/ns/pid')}))
def hold(name):
    announce(name)
    while True: time.sleep(0.05)
first=os.fork()
if first==0:
    os.setsid()
    if os.fork()==0: hold('grandchild')
    hold('child')
second=os.fork()
if second==0:
    os.setsid()
    if os.fork()!=0: os._exit(0)
    hold('detached')
os.waitpid(second,0)
clients=[socket.create_connection(('127.0.0.1',18080)) for _ in range(int(sys.argv[1]))]
for client in clients: client.sendall(b'G')
announce('root')
while not all((root/(name+'.json')).exists() for name in ('child','grandchild','detached')): time.sleep(0.01)
print('READY',flush=True)
(root/'ready').touch()
while not (root/'release').exists(): time.sleep(0.01)
"""
