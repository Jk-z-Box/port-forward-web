import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from relay import Listener, Budget
from state import State, key

class Fake(Listener):
    fails = set()
    async def start(self):
        if key(self.rule) in self.fails:
            raise OSError("address in use")

class Rules(unittest.IsolatedAsyncioTestCase):
    async def test_limit_closes_only_new_client(self):
        listener=Listener({"id":"test"},Budget())
        listener.committed=True
        listener.budget.count=512
        writer=Mock()
        listener.accept(None,writer)
        writer.close.assert_called_once()
        self.assertFalse(listener.tasks)
        self.assertEqual(listener.budget.count,512)

    async def test_transactional_edit_and_combined_actions(self):
        with tempfile.TemporaryDirectory() as td:
            p=Path(td)/"config.json"
            s=State(p,Fake)
            await s.change("/api/groups",dict(name="G",target_host="::1"))
            gid=s.data["groups"][0]["id"]
            rule=dict(group_id=gid,name="A",protocol="both",listen_host="::",listen_port=1008,target_host="::1",target_port=36688,enabled=True)
            await s.change("/api/rules",rule)
            ids=[r["id"] for r in s.data["rules"]]
            orig=list(s.active.values())
            data=p.read_bytes()
            Fake.fails={("udp","::",2048)}
            with self.assertRaises(OSError):
                await s.change("/api/rules/replace",dict(rule,ids=ids,listen_port=2048))
            self.assertEqual(p.read_bytes(),data)
            self.assertEqual(list(s.active.values()),orig)
            with patch("state.atomic",side_effect=OSError("disk full")),self.assertRaises(OSError):
                await s.change("/api/rules/delete",dict(ids=ids))
            self.assertEqual(list(s.active.values()),orig)
            await s.change("/api/rules/replace",dict(rule,ids=ids,name="renamed"))
            self.assertEqual([r["id"] for r in s.data["rules"]],ids)
            self.assertEqual(list(s.active.values()),orig)
            await s.change("/api/rules/toggle",dict(ids=ids,enabled=False))
            self.assertFalse(s.active)
            await s.change("/api/rules/delete",dict(ids=ids))
            self.assertFalse(s.data["rules"])

    async def test_udp_peer_error_is_isolated(self):
        owner=Listener({"id":"udp","target_host":"localhost","target_port":1},Budget())
        owner.committed=True
        loop=asyncio.get_running_loop()
        with patch.object(loop,"create_datagram_endpoint",side_effect=OSError("dns")):
            owner.datagram(b"one",("a",1))
            await asyncio.sleep(.01)
        self.assertFalse(owner.closed)
        self.assertEqual(owner.budget.count,0)
        self.assertFalse(owner.peers)
