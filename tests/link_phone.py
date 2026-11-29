"""Reference phone client for the Fused Link protocol (docs/fused_link_protocol.md).

The Fused app implements the same steps. Also used by tests/link_e2e.py.
"""
import asyncio, base64, hashlib, hmac, json, urllib.parse

import nacl.signing, nacl.public
import websockets


def b64e(b):
    return base64.urlsafe_b64encode(b).decode().rstrip("=")


def b64d(s):
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def parse_qr(uri):
    """Check the printer's signature on a fused://pair QR and return its fields."""
    f = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(uri).query, keep_blank_values=True))
    msg = "|".join(f.get(k, "") for k in ("v", "id", "k", "c", "r", "l", "n", "e"))
    nacl.signing.VerifyKey(b64d(f["k"])).verify(msg.encode(), b64d(f["s"]))   # raises if forged or edited
    return f


class Phone:
    def __init__(self, name="Test phone", key=None):
        self.sk = nacl.signing.SigningKey(key) if key else nacl.signing.SigningKey.generate()
        self.pub = b64e(bytes(self.sk.verify_key))
        self.name = name
        self.printers = {}          # printer id -> {"k": printer pub, "r": relay, "l": lan}
        self.ws = None; self.mode = None; self.inbox = asyncio.Queue(); self.n = 0

    def box(self, pid):
        pk = nacl.signing.VerifyKey(b64d(self.printers[pid]["k"])).to_curve25519_public_key()
        return nacl.public.Box(self.sk.to_curve25519_private_key(), pk)

    async def connect(self, url, mode):
        self.ws = await websockets.connect(url, max_size=1_000_000)
        self.mode = mode
        ch = json.loads(await self.ws.recv())
        await self.ws.send(json.dumps({"t": "hello", "role": "phone", "key": self.pub, "sig": b64e(self.sk.sign(ch["nonce"].encode()).signature)}))
        r = json.loads(await self.ws.recv())
        assert r.get("t") == "ready", r
        self.reader = asyncio.ensure_future(self._read())

    async def _read(self):
        try:
            async for raw in self.ws:
                m = json.loads(raw)
                await self.inbox.put(m.get("body", m) if m.get("t") == "from" else m)
        except Exception:
            pass

    async def close(self):
        if self.ws:
            await self.ws.close()

    async def send(self, pid, body):
        await self.ws.send(json.dumps({"t": "send", "to": pid, "body": body} if self.mode == "relay" else {"body": body}))

    async def recv(self, pid, timeout=10):
        while True:
            m = await asyncio.wait_for(self.inbox.get(), timeout)
            if m.get("kind") == "box":
                return json.loads(self.box(pid).decrypt(b64d(m["box"])).decode())
            return m

    async def pair(self, uri):
        f = parse_qr(uri)
        self.printers[f["id"]] = {"k": f["k"], "r": f["r"], "l": f["l"], "n": f["n"]}
        proof = b64e(hmac.new(b64d(f["c"]), self.pub.encode(), hashlib.sha256).digest())
        await self.send(f["id"], {"kind": "pair", "proof": proof, "name": self.name, "platform": "test"})
        r = await self.recv(f["id"])
        if r.get("ok"):
            r["welcome"] = json.loads(self.box(f["id"]).decrypt(b64d(r["welcome"])).decode())
        else:
            del self.printers[f["id"]]
        return f["id"], r

    async def op(self, pid, obj):
        await self.send(pid, {"kind": "box", "box": b64e(bytes(self.box(pid).encrypt(json.dumps(obj).encode())))})

    async def rpc(self, pid, method, params=None):
        self.n += 1
        await self.op(pid, {"op": "rpc", "id": self.n, "method": method, "params": params or {}})
        while True:
            r = await self.recv(pid)
            if r.get("op") in ("result", "error") and r.get("id") == self.n or r.get("kind") == "error" or r.get("t") == "error":
                return r
