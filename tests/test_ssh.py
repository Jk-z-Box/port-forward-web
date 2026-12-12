import asyncio
import socket
import threading
import time
import unittest
import paramiko
from relay import bridge


class Server(paramiko.ServerInterface):
    def check_auth_none(self, username):
        return paramiko.AUTH_SUCCESSFUL
    def check_channel_request(self, kind, chanid):
        return paramiko.OPEN_SUCCEEDED if kind == "session" else paramiko.OPEN_FAILED_ADMINISTRATIVELY_PROHIBITED


class SSHIdle(unittest.IsolatedAsyncioTestCase):
    async def test_ssh_remains_bidirectional_after_65_seconds_without_keepalive(self):
        client, front = socket.socketpair()
        back, server = socket.socketpair()
        local = await asyncio.open_connection(sock=front)
        async def connect(*_):
            return await asyncio.open_connection(sock=back)
        relay = asyncio.create_task(bridge(*local,("test",22),connect))
        def exchange():
            a, b = paramiko.Transport(client), paramiko.Transport(server)
            try:
                b.add_server_key(paramiko.RSAKey.generate(2048))
                ev = threading.Event()
                b.start_server(event=ev,server=Server())
                a.start_client(timeout=5)
                a.auth_none("test")
                c = a.open_session(timeout=5)
                s = b.accept(5)
                c.settimeout(5)
                s.settimeout(5)
                c.sendall(b"start")
                self.assertEqual(s.recv(5),b"start")
                time.sleep(65)
                c.sendall(b"request")
                self.assertEqual(s.recv(7),b"request")
                s.sendall(b"response")
                self.assertEqual(c.recv(8),b"response")
            finally:
                a.close()
                b.close()
        try:
            await asyncio.get_running_loop().run_in_executor(None,exchange)
        finally:
            relay.cancel()
            await asyncio.gather(relay,return_exceptions=True)

    async def test_tcp_listener_ssh_idle_on_linux(self):
        import sys
        if sys.platform != "linux":
            self.skipTest("Linux TCP integration runs in Linux CI")
        from relay import Listener, Budget
        target=socket.socket()
        target.bind(("127.0.0.1",0))
        target.listen()
        target.settimeout(8)
        listener=Listener(dict(id="ssh",protocol="tcp",listen_host="127.0.0.1",listen_port=0,
                      target_host="127.0.0.1",target_port=target.getsockname()[1]),Budget())
        await listener.start()
        listener.committed=True
        endpoint=listener.server.sockets[0].getsockname()
        def exchange():
            client=paramiko.Transport(socket.create_connection(endpoint,timeout=5))
            conn,_=target.accept()
            server=paramiko.Transport(conn)
            try:
                server.add_server_key(paramiko.RSAKey.generate(2048))
                server.start_server(event=threading.Event(),server=Server())
                client.start_client(timeout=5)
                client.auth_none("ci")
                c=client.open_session(timeout=5)
                s=server.accept(5)
                c.settimeout(5)
                s.settimeout(5)
                time.sleep(65)
                c.sendall(b"ping")
                self.assertEqual(s.recv(4),b"ping")
                s.sendall(b"pong")
                self.assertEqual(c.recv(4),b"pong")
            finally:
                client.close()
                server.close()
        try:
            await asyncio.get_running_loop().run_in_executor(None,exchange)
        finally:
            listener.close()
            target.close()


class HalfClose(unittest.IsolatedAsyncioTestCase):
    async def test_eof_then_full_reply(self):
        a,f=socket.socketpair()
        b,s=socket.socketpair()
        r,w=await asyncio.open_connection(sock=f)
        cr,cw=await asyncio.open_connection(sock=a)
        sr,sw=await asyncio.open_connection(sock=s)
        async def connect(*args):
            return await asyncio.open_connection(sock=b)
        t=asyncio.create_task(bridge(r,w,("test",22),connect))
        cw.write(b"request")
        cw.write_eof()
        self.assertEqual(await asyncio.wait_for(sr.read(),2),b"request")
        sw.write(b"x"*200000)
        sw.write_eof()
        self.assertEqual(await asyncio.wait_for(cr.read(),2),b"x"*200000)
        await asyncio.wait_for(t,2)
        cw.close()
        sw.close()
