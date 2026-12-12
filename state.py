import copy
import hashlib
import ipaddress
import json
import os
import re
import tempfile
import uuid
from pathlib import Path
from relay import Budget, Listener, key

def atomic(path, data):
    path = Path(path)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as out:
        try:
            out.write(data)
            out.flush()
            os.fsync(out.fileno())
            out.close()
            os.replace(out.name, path)
        finally:
            if os.path.exists(out.name):
                os.unlink(out.name)

def host(value):
    value = str(value).strip()
    if value.startswith("[") and value.endswith("]"):
        value = value[1:-1]
    try:
        return str(ipaddress.ip_address(value))
    except ValueError:
        if len(value) > 253 or not re.fullmatch(r"[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+)*\.?", value):
            raise ValueError("地址格式无效")
        return value.lower()

def port(n):
    if type(n) not in (str, int) or not str(n).isascii() or not str(n).isdigit() or not 1 <= int(n) <= 65535:
        raise ValueError("端口必须在 1 至 65535 之间")
    return int(n)

def uid():
    return str(uuid.uuid4())

def load(path):
    path = Path(path)
    cfg = json.loads(path.read_bytes()) if path.exists() else {"rules": [], "groups": []}
    for r in cfg["groups"] + cfg["rules"]:
        if not re.fullmatch(r"[\w-]{1,128}", r["id"], flags=re.ASCII):
            raise ValueError("invalid saved ID")
    # Legacy paired rules had no pair ID. Only pair an unambiguous TCP/UDP combination.
    buckets = {}
    for r in cfg["rules"]:
        if "bundle_id" not in r:
            name = re.sub(r"\s+(TCP|UDP)$", "", r["name"], flags=re.I)
            k = (r["group_id"], name, r["listen_host"], r["listen_port"], r["target_host"], r["target_port"])
            buckets.setdefault(k, []).append(r)
    for rows in buckets.values():
        if len(rows) == 2 and {r["protocol"] for r in rows} == {"tcp", "udp"}:
            pair = "legacy-" + hashlib.sha256(rows[0]["id"].encode()).hexdigest()[:20]
            for r in rows:
                r["bundle_id"] = pair
    return cfg

class State:
    def __init__(self, path, factory=Listener):
        self.path, self.factory = Path(path), factory
        self.data = load(path)
        self.active, self.errors, self.budget = {}, {}, Budget()

    async def restore(self):
        for r in self.data["rules"]:
            if r["enabled"]:
                try:
                    if key(r) in self.active:
                        raise ValueError("监听地址重复")
                    obj = self.factory(r, self.budget)
                    await obj.start()
                    obj.committed = True
                    self.active[key(r)] = obj
                except (OSError, ValueError) as exc:
                    self.errors[r["id"]] = str(exc)

    def state(self):
        runtime = {}
        for r in self.data["rules"]:
            obj = self.active.get(key(r))
            runtime[r["id"]] = {"running": bool(obj and obj.rule["id"] == r["id"]),
                                 "error": self.errors.get(r["id"], "")}
        return dict(self.data, runtime=runtime)

    async def change(self, route, b):
        cfg = copy.deepcopy(self.data)
        rows, groups = cfg["rules"], cfg["groups"]
        if route == "/api/groups":
            name = b["name"].strip()
            if not name:
                raise ValueError("分组名称不能为空")
            groups.append(dict(id=uid(), name=name, target_host=host(b["target_host"]), description=b.get("description","")))
        elif route.startswith("/api/groups/"):
            gid = route.rsplit("/",1)[1]
            cfg["groups"] = [g for g in groups if g["id"] != gid]
            cfg["rules"] = [r for r in rows if r["group_id"] != gid]
        elif route in ("/api/rules", "/api/rules/replace", "/api/rules/delete", "/api/rules/toggle"):
            ids = set(b.get("ids", []))
            old = [r for r in rows if r["id"] in ids]
            if route != "/api/rules" and (not ids or len(ids) != len(old)):
                raise ValueError("规则已变化，请刷新")
            if route == "/api/rules/toggle":
                for r in old:
                    r["enabled"] = b["enabled"] is True
            else:
                cfg["rules"] = [r for r in rows if r not in old]
                if route != "/api/rules/delete":
                    if b["group_id"] not in {g["id"] for g in groups}:
                        raise ValueError("分组不存在")
                    ps = ["tcp","udp"] if b["protocol"] == "both" else [b["protocol"]]
                    pair = old[0].get("bundle_id", uid()) if old else uid()
                    for proto in ps:
                        if proto not in ("tcp","udp"):
                            raise ValueError("协议无效")
                        rid = next((r["id"] for r in old if r["protocol"] == proto), None)
                        cfg["rules"].append(dict(id=rid or uid(), bundle_id=pair,
                            group_id=b["group_id"], name=b["name"].strip() or "未命名规则",
                            protocol=proto, listen_host=host(b["listen_host"]), listen_port=port(b["listen_port"]),
                            target_host=host(b["target_host"]), target_port=port(b["target_port"]),
                            enabled=b.get("enabled") is True))
        elif route != "/api/save":
            raise ValueError("请求无效")
        await self.commit(cfg)

    async def commit(self, cfg):
        desired, staged = {}, {}
        try:
            for r in cfg["rules"]:
                if not r["enabled"]:
                    continue
                k = key(r)
                if k in desired:
                    raise ValueError("监听端口冲突")
                desired[k] = r
                if k not in self.active:
                    listener = self.factory(r, self.budget)
                    await listener.start()
                    staged[k] = listener
            atomic(self.path, (json.dumps(cfg, ensure_ascii=False, indent=2)+"\n").encode())
        except BaseException:
            for obj in staged.values():
                obj.close()
            raise
        self.active.update(staged)
        for k, obj in list(self.active.items()):
            if k not in desired:
                self.active.pop(k).close()
            else:
                r = desired[k]
                if obj.target != (r["target_host"], int(r["target_port"])):
                    obj.clear_peers()
                obj.rule = r
                obj.committed = True
        self.data, self.errors = cfg, {}
