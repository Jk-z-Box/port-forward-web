"""Run only on an isolated Linux CI runner after a fresh systemd install."""
import http.cookiejar
import sys
import json
import socket
import threading
import urllib.request
opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
def api(path, data=None, method=None):
    req = urllib.request.Request("http://127.0.0.1:8080"+path,
        data=None if data is None else json.dumps(data).encode(),method=method,
        headers={"X-PFW":"1","Content-Type":"application/json"})
    with opener.open(req, timeout=5) as r:
        return json.load(r)

api("/api/login",{"username":"ci","password":sys.stdin.readline().strip()})
api("/api/groups",{"name":"CI","target_host":"::1"})
gid = next(g["id"] for g in api("/api/state")["groups"] if g["name"]=="CI")
def echo(sock, tcp):
    if tcp:
        c,_ = sock.accept()
        with c: c.sendall(c.recv(200))
    else:
        data,a = sock.recvfrom(200)
        sock.sendto(data,a)
try:
    for listen,target in (("127.0.0.1","::1"),("::1","127.0.0.1")):
        fam = socket.AF_INET6 if ":" in target else socket.AF_INET
        front = socket.AF_INET6 if ":" in listen else socket.AF_INET
        with socket.socket(fam) as tcp, socket.socket(fam,socket.SOCK_DGRAM) as udp:
            tcp.bind((target,0))
            port = tcp.getsockname()[1]
            udp.bind((target,port))
            tcp.listen()
            api("/api/rules",dict(name="smoke",protocol="both",group_id=gid,listen_host=listen,
                listen_port=22121,target_host=target,target_port=port,enabled=True))
            for typ,server in ((socket.SOCK_STREAM,tcp),(socket.SOCK_DGRAM,udp)):
                threading.Thread(target=echo,args=(server,typ==socket.SOCK_STREAM),daemon=True).start()
                with socket.socket(front,typ) as c:
                    c.settimeout(4)
                    c.connect((listen,22121))
                    c.sendall(b"dual stack")
                    assert c.recv(200)==b"dual stack"
            ids=[r["id"] for r in api("/api/state")["rules"] if r["group_id"]==gid]
            api("/api/rules/delete",{"ids":ids})
finally:
    api("/api/groups/"+gid,{},method="DELETE")
