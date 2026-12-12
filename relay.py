import asyncio
import logging
import socket
import time

LOG = logging.getLogger("pfw")
CHUNK = 65536
MAX_RULE_SESSIONS = 128
MAX_TOTAL_SESSIONS = 512


async def pump(reader, writer):
    while True:
        data = await reader.read(CHUNK)
        if not data:
            if writer.can_write_eof():
                writer.write_eof()
                await writer.drain()
            return
        writer.write(data)
        await writer.drain()


async def bridge(reader, writer, target, connector=asyncio.open_connection):
    remote = None
    tasks = []
    try:
        upstream, remote = await asyncio.wait_for(connector(*target), timeout=10)
        tasks = [asyncio.create_task(pump(reader, remote)),
                 asyncio.create_task(pump(upstream, writer))]
        await asyncio.gather(*tasks)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        for stream in (remote, writer):
            if stream:
                stream.close()


def key(rule):
    return rule["protocol"], rule["listen_host"], int(rule["listen_port"])


class Budget:
    def __init__(self):
        self.count = 0

    def take(self):
        if self.count >= MAX_TOTAL_SESSIONS:
            return False
        self.count += 1
        return True


class Listener:
    def __init__(self, rule, budget):
        self.rule = rule
        self.budget = budget
        self.server = None
        self.tasks = set()
        self.peers = {}
        self.closed = False
        self.committed = False
        self.last_warning = float("-inf")

    def warn(self, message):
        now = time.monotonic()
        if now - self.last_warning >= 5:
            LOG.warning("rule=%s: %s", self.rule["id"], message)
            self.last_warning = now

    async def start(self):
        proto, host, port = key(self.rule)
        loop = asyncio.get_running_loop()
        kind = socket.SOCK_STREAM if proto == "tcp" else socket.SOCK_DGRAM
        infos = await loop.getaddrinfo(host, port, type=kind, flags=socket.AI_PASSIVE)
        family, _, _, _, addr = infos[0]
        sock = socket.socket(family, kind)
        try:
            if kind == socket.SOCK_STREAM:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            if family == socket.AF_INET6:
                sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, int(host != "::"))
            sock.setblocking(False)
            sock.bind(addr)
            if proto == "tcp":
                self.server = await asyncio.start_server(self.accept, sock=sock)
            else:
                self.server, _ = await loop.create_datagram_endpoint(lambda: UDPFront(self), sock=sock)
        except BaseException:
            sock.close()
            raise

    @property
    def target(self):
        return self.rule["target_host"], int(self.rule["target_port"])

    def accept(self, reader, writer):
        if not self.committed or self.closed or len(self.tasks) >= MAX_RULE_SESSIONS or not self.budget.take():
            writer.close()
            self.warn("connection limit or retiring listener")
            return
        task = asyncio.create_task(self.session(reader, writer, self.target))
        self.tasks.add(task)
        task.add_done_callback(lambda finished: self.done(finished, writer))

    def done(self, task, writer):
        writer.close()
        self.tasks.discard(task)
        self.budget.count -= 1

    async def session(self, reader, writer, target):
        try:
            await bridge(reader, writer, target)
        except (OSError, asyncio.TimeoutError) as exc:
            self.warn(repr(exc))

    def datagram(self, data, addr):
        if not self.committed or self.closed:
            return
        peer = self.peers.get(addr)
        if not peer:
            if len(self.peers) >= MAX_RULE_SESSIONS or not self.budget.take():
                self.warn("UDP mapping limit")
                return
            peer = self.peers[addr] = UDPPeer(self, addr)
            peer.opening = asyncio.create_task(peer.open(self.target))
        peer.send(data)

    def clear_peers(self):
        for peer in list(self.peers.values()):
            peer.close()

    def close(self):
        self.closed = True
        if self.server:
            self.server.close()
        self.clear_peers()
        for task in self.tasks:
            task.cancel()


class UDPFront(asyncio.DatagramProtocol):
    def __init__(self, listener):
        self.listener = listener

    def datagram_received(self, data, addr):
        self.listener.datagram(data, addr)

    def error_received(self, exc):
        self.listener.warn(repr(exc))


class UDPPeer(asyncio.DatagramProtocol):
    def __init__(self, owner, addr):
        self.owner, self.addr = owner, addr
        self.transport = self.opening = self.timer = None
        self.pending = []
        self.closed = False

    async def open(self, target):
        try:
            await asyncio.get_running_loop().create_datagram_endpoint(lambda: self, remote_addr=target)
        except (ValueError, OSError) as exc:
            self.error_received(exc)

    def touch(self):
        if self.timer:
            self.timer.cancel()
        self.timer = asyncio.get_running_loop().call_later(120, self.close)

    def send(self, data):
        try:
            self.touch()
            if self.transport:
                self.transport.sendto(data)
            elif len(self.pending) < 4:
                self.pending.append(data)
        except (ValueError, OSError) as exc:
            self.error_received(exc)

    def connection_made(self, transport):
        if self.closed:
            transport.close()
            return
        self.transport = transport
        for data in self.pending:
            self.send(data)
        self.pending.clear()

    def datagram_received(self, data, addr):
        if not self.closed:
            try:
                self.owner.server.sendto(data, self.addr)
                self.touch()
            except (ValueError, OSError) as exc:
                self.error_received(exc)

    def error_received(self, exc):
        self.owner.warn(repr(exc))
        self.close()

    def connection_lost(self, exc):
        self.close()

    def close(self):
        if self.closed:
            return
        self.closed = True
        self.owner.peers.pop(self.addr, None)
        self.owner.budget.count -= 1
        if self.timer:
            self.timer.cancel()
        if self.opening and self.opening is not asyncio.current_task():
            self.opening.cancel()
        if self.transport:
            self.transport.close()
