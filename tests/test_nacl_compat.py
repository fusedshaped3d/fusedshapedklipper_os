"""The pure-Python NaCl stand-in (guard/fused_nacl.py) must give exactly the same bytes as PyNaCl/libsodium,
so a printer without PyNaCl pairs with the same phone app. Needs PyNaCl installed to compare against."""
import os, sys, time
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "guard"))
from fused_nacl import nacl as pure
try:
    import nacl.signing, nacl.public, nacl.exceptions
except ImportError:
    print("nacl compat: PyNaCl not installed here, cannot compare (skipped)"); sys.exit(0)
fails = 0
def check(name, cond):
    global fails
    if not cond: print("FAIL", name)
    fails += 0 if cond else 1
for i in range(12):
    seed = os.urandom(32); msg = os.urandom(i * 37)
    a, b = nacl.signing.SigningKey(seed), pure.signing.SigningKey(seed)
    check("public key", bytes(a.verify_key) == bytes(b.verify_key))
    check("signature", a.sign(msg).signature == b.sign(msg).signature)
    pure.signing.VerifyKey(bytes(a.verify_key)).verify(msg, a.sign(msg).signature)
    a.verify_key.verify(msg, b.sign(msg).signature)
    try:
        pure.signing.VerifyKey(bytes(a.verify_key)).verify(msg + b"x", a.sign(msg).signature); check("forged rejected", False)
    except pure.exceptions.BadSignatureError:
        pass
    check("curve25519 private", bytes(a.to_curve25519_private_key()) == bytes(b.to_curve25519_private_key()))
    check("curve25519 public", bytes(a.verify_key.to_curve25519_public_key()) == bytes(b.verify_key.to_curve25519_public_key()))
    peer = nacl.signing.SigningKey.generate(); nonce = os.urandom(24); body = os.urandom(i * 211)
    ra = nacl.public.Box(a.to_curve25519_private_key(), peer.verify_key.to_curve25519_public_key())
    rb = pure.public.Box(b.to_curve25519_private_key(), pure.signing.VerifyKey(bytes(peer.verify_key)).to_curve25519_public_key())
    check("box encrypt", bytes(ra.encrypt(body, nonce)) == bytes(rb.encrypt(body, nonce)))
    other = nacl.public.Box(peer.to_curve25519_private_key(), a.verify_key.to_curve25519_public_key())
    check("phone -> printer", rb.decrypt(other.encrypt(body)) == body)
    check("printer -> phone", other.decrypt(bytes(rb.encrypt(body))) == body)
    try:
        bad = bytearray(rb.encrypt(body)); bad[-1] ^= 1; rb.decrypt(bytes(bad)); check("tamper rejected", False)
    except pure.exceptions.CryptoError:
        pass
t = time.time(); k = pure.signing.SigningKey.generate(); k.sign(b"x" * 64); bx = pure.public.Box(k.to_curve25519_private_key(), k.verify_key.to_curve25519_public_key()); bx.encrypt(os.urandom(60000))
print("nacl compat: %d failed (sign + 60 KB box in %.2f s here)" % (fails, time.time() - t)); sys.exit(1 if fails else 0)
