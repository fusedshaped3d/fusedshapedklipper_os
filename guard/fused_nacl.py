"""Pure-Python stand-in for the small part of PyNaCl that Fused Link uses, for printer boards where PyNaCl
cannot be installed (Creality K1/K2 MIPS/ARMv7 boards have no compiler). Byte-for-byte compatible with
libsodium / PyNaCl / tweetnacl (tested against PyNaCl in tests/test_nacl_compat.py):

  Ed25519 signatures (RFC 8032), Ed25519 -> X25519 key conversion (as libsodium crypto_sign_*_to_curve25519),
  X25519 (RFC 7748) and crypto_box = X25519 + HSalsa20 + XSalsa20-Poly1305 (NaCl).

It is slower than libsodium (a signature takes milliseconds on a PC, around a second on a small printer board),
which is fine for pairing and for messages; Fused Link prefers PyNaCl whenever it is installed.
Use:  from fused_nacl import nacl   (gives nacl.signing, nacl.public, nacl.exceptions like the real package)"""
import hashlib, os, types

P = 2 ** 255 - 19
L = 2 ** 252 + 27742317777372353535851937790883648493
D = (-121665 * pow(121666, P - 2, P)) % P
SQRTM1 = pow(2, (P - 1) // 4, P)


# ---------------------------------------------------------------- Ed25519 (RFC 8032), extended coordinates
def _add(Pt, Q):
    x1, y1, z1, t1 = Pt; x2, y2, z2, t2 = Q
    a = (y1 - x1) * (y2 - x2) % P; b = (y1 + x1) * (y2 + x2) % P
    c = 2 * t1 * t2 * D % P; d = 2 * z1 * z2 % P
    e, f, g, h = b - a, d - c, d + c, b + a
    return (e * f % P, g * h % P, f * g % P, e * h % P)


def _mul(s, Pt):
    Q = (0, 1, 1, 0)
    while s > 0:
        if s & 1:
            Q = _add(Q, Pt)
        Pt = _add(Pt, Pt); s >>= 1
    return Q


def _recover_x(y, sign):
    if y >= P:
        return None
    x2 = (y * y - 1) * pow(D * y * y + 1, P - 2, P) % P
    if x2 == 0:
        return None if sign else 0
    x = pow(x2, (P + 3) // 8, P)
    if (x * x - x2) % P != 0:
        x = x * SQRTM1 % P
    if (x * x - x2) % P != 0:
        return None
    if (x & 1) != sign:
        x = P - x
    return x


_GY = 4 * pow(5, P - 2, P) % P
_GX = _recover_x(_GY, 0)
G = (_GX, _GY, 1, _GX * _GY % P)


def _compress(Pt):
    zinv = pow(Pt[2], P - 2, P)
    x = Pt[0] * zinv % P; y = Pt[1] * zinv % P
    return int.to_bytes(y | ((x & 1) << 255), 32, "little")


def _decompress(s):
    if len(s) != 32:
        raise ValueError("bad point")
    y = int.from_bytes(s, "little"); sign = y >> 255; y &= (1 << 255) - 1
    x = _recover_x(y, sign)
    if x is None:
        raise ValueError("bad point")
    return (x, y, 1, x * y % P)


def _equal(Pt, Q):
    return (Pt[0] * Q[2] - Q[0] * Pt[2]) % P == 0 and (Pt[1] * Q[2] - Q[1] * Pt[2]) % P == 0


def _sha512i(*parts):
    return int.from_bytes(hashlib.sha512(b"".join(parts)).digest(), "little")


def _expand(seed):
    h = hashlib.sha512(seed).digest()
    a = int.from_bytes(h[:32], "little")
    a &= (1 << 254) - 8; a |= 1 << 254
    return a, h[32:], h


# ---------------------------------------------------------------- X25519 (RFC 7748)
def _x25519(k, u):
    k = bytearray(k); k[0] &= 248; k[31] &= 127; k[31] |= 64
    k = int.from_bytes(k, "little"); x1 = int.from_bytes(u, "little") & ((1 << 255) - 1)
    x2, z2, x3, z3, swap = 1, 0, x1, 1, 0
    for t in range(254, -1, -1):
        kt = (k >> t) & 1; swap ^= kt
        if swap:
            x2, x3, z2, z3 = x3, x2, z3, z2
        swap = kt
        A = (x2 + z2) % P; AA = A * A % P; B = (x2 - z2) % P; BB = B * B % P; E = (AA - BB) % P
        C = (x3 + z3) % P; Dd = (x3 - z3) % P; DA = Dd * A % P; CB = C * B % P
        x3 = (DA + CB) ** 2 % P; z3 = x1 * (DA - CB) ** 2 % P
        x2 = AA * BB % P; z2 = E * (AA + 121665 * E) % P
    if swap:
        x2, x3, z2, z3 = x3, x2, z3, z2
    return int.to_bytes(x2 * pow(z2, P - 2, P) % P, 32, "little")


# ---------------------------------------------------------------- Salsa20 / HSalsa20 / Poly1305
_M = 0xffffffff


def _rounds(x):
    def q(a, b, c, d):
        x[b] ^= ((x[a] + x[d]) & _M) << 7 & _M | ((x[a] + x[d]) & _M) >> 25
        x[c] ^= ((x[b] + x[a]) & _M) << 9 & _M | ((x[b] + x[a]) & _M) >> 23
        x[d] ^= ((x[c] + x[b]) & _M) << 13 & _M | ((x[c] + x[b]) & _M) >> 19
        x[a] ^= ((x[d] + x[c]) & _M) << 18 & _M | ((x[d] + x[c]) & _M) >> 14
    for _ in range(10):
        q(0, 4, 8, 12); q(5, 9, 13, 1); q(10, 14, 2, 6); q(15, 3, 7, 11)
        q(0, 1, 2, 3); q(5, 6, 7, 4); q(10, 11, 8, 9); q(15, 12, 13, 14)
    return x


_SIGMA = [0x61707865, 0x3320646e, 0x79622d32, 0x6b206574]


def _words(b):
    return [int.from_bytes(b[i:i + 4], "little") for i in range(0, len(b), 4)]


def _state(key, n16):
    k = _words(key); n = _words(n16)
    return [_SIGMA[0], k[0], k[1], k[2], k[3], _SIGMA[1], n[0], n[1], n[2], n[3], _SIGMA[2], k[4], k[5], k[6], k[7], _SIGMA[3]]


def _hsalsa20(key, n16):
    x = _rounds(_state(key, n16))
    return b"".join(int.to_bytes(x[i], 4, "little") for i in (0, 5, 10, 15, 6, 7, 8, 9))


def _salsa20_stream(key, n8, length):
    out = bytearray(); ctr = 0; n = _words(n8)
    k = _words(key)
    while len(out) < length:
        s = [_SIGMA[0], k[0], k[1], k[2], k[3], _SIGMA[1], n[0], n[1], ctr & _M, (ctr >> 32) & _M, _SIGMA[2], k[4], k[5], k[6], k[7], _SIGMA[3]]
        x = _rounds(list(s))
        out += b"".join(int.to_bytes((x[i] + s[i]) & _M, 4, "little") for i in range(16)); ctr += 1
    return bytes(out[:length])


def _poly1305(msg, key):
    r = int.from_bytes(key[:16], "little") & 0x0ffffffc0ffffffc0ffffffc0fffffff
    s = int.from_bytes(key[16:32], "little"); p = (1 << 130) - 5; acc = 0
    for i in range(0, len(msg), 16):
        blk = msg[i:i + 16]
        acc = (acc + int.from_bytes(blk + b"\x01", "little")) * r % p
    return int.to_bytes((acc + s) & ((1 << 128) - 1), 16, "little")


def _xor(a, b):
    return (int.from_bytes(a, "little") ^ int.from_bytes(b[:len(a)], "little")).to_bytes(len(a), "little")


def _secretbox(k, nonce, msg):
    sub = _hsalsa20(k, nonce[:16]); ks = _salsa20_stream(sub, nonce[16:24], 32 + len(msg))
    ct = _xor(msg, ks[32:]) if msg else b""
    return _poly1305(ct, ks[:32]) + ct


def _secretbox_open(k, nonce, box):
    if len(box) < 16:
        raise CryptoError("too short")
    sub = _hsalsa20(k, nonce[:16]); ks = _salsa20_stream(sub, nonce[16:24], 32 + len(box) - 16)
    tag, ct = box[:16], box[16:]
    if not _hmac_eq(_poly1305(ct, ks[:32]), tag):
        raise CryptoError("Decryption failed. Ciphertext failed verification")
    return _xor(ct, ks[32:]) if ct else b""


def _hmac_eq(a, b):
    import hmac
    return hmac.compare_digest(a, b)


# ---------------------------------------------------------------- PyNaCl-shaped API
class CryptoError(Exception):
    pass


class BadSignatureError(CryptoError):
    pass


class _Signed(bytes):
    @property
    def signature(self):
        return bytes(self[:64])

    @property
    def message(self):
        return bytes(self[64:])


class PrivateKey:
    def __init__(self, key):
        if len(key) != 32:
            raise ValueError("PrivateKey must be 32 bytes")
        self._k = bytes(key)
        self.public_key = PublicKey(_x25519(self._k, int.to_bytes(9, 32, "little")))

    def __bytes__(self):
        return self._k

    @classmethod
    def generate(cls):
        return cls(os.urandom(32))


class PublicKey:
    def __init__(self, key):
        if len(key) != 32:
            raise ValueError("PublicKey must be 32 bytes")
        self._k = bytes(key)

    def __bytes__(self):
        return self._k


class VerifyKey:
    def __init__(self, key):
        key = bytes(key)
        if len(key) != 32:
            raise ValueError("The key must be exactly 32 bytes long")
        self._k = key
        self._A = _decompress(key)

    def __bytes__(self):
        return self._k

    def verify(self, smessage, signature=None):
        if signature is None:
            signature, smessage = smessage[:64], smessage[64:]
        signature = bytes(signature)
        if len(signature) != 64:
            raise BadSignatureError("Signature was forged or corrupt")
        try:
            R = _decompress(signature[:32])
        except ValueError:
            raise BadSignatureError("Signature was forged or corrupt") from None
        s = int.from_bytes(signature[32:], "little")
        if s >= L:
            raise BadSignatureError("Signature was forged or corrupt")
        h = _sha512i(signature[:32], self._k, smessage) % L
        if not _equal(_mul(s, G), _add(R, _mul(h, self._A))):
            raise BadSignatureError("Signature was forged or corrupt")
        return smessage

    def to_curve25519_public_key(self):
        y = int.from_bytes(self._k, "little") & ((1 << 255) - 1)
        u = (1 + y) * pow((1 - y) % P, P - 2, P) % P
        return PublicKey(int.to_bytes(u, 32, "little"))


class SigningKey:
    def __init__(self, seed):
        seed = bytes(seed)
        if len(seed) != 32:
            raise ValueError("The seed must be exactly 32 bytes long")
        self._seed = seed
        self._a, self._prefix, self._h = _expand(seed)
        self.verify_key = VerifyKey(_compress(_mul(self._a, G)))

    def __bytes__(self):
        return self._seed

    @classmethod
    def generate(cls):
        return cls(os.urandom(32))

    def sign(self, message):
        message = bytes(message); A = bytes(self.verify_key)
        r = _sha512i(self._prefix, message) % L
        Rs = _compress(_mul(r, G))
        h = _sha512i(Rs, A, message) % L
        s = (r + h * self._a) % L
        return _Signed(Rs + int.to_bytes(s, 32, "little") + message)

    def to_curve25519_private_key(self):
        k = bytearray(self._h[:32]); k[0] &= 248; k[31] &= 127; k[31] |= 64
        return PrivateKey(bytes(k))


class _Encrypted(bytes):
    pass


class Box:
    NONCE_SIZE = 24

    def __init__(self, private_key, public_key):
        shared = _x25519(bytes(private_key), bytes(public_key))
        self._k = _hsalsa20(shared, b"\x00" * 16)

    def __bytes__(self):
        return self._k

    def encrypt(self, plaintext, nonce=None):
        nonce = os.urandom(24) if nonce is None else bytes(nonce)
        if len(nonce) != 24:
            raise ValueError("The nonce must be exactly 24 bytes long")
        return _Encrypted(nonce + _secretbox(self._k, nonce, bytes(plaintext)))

    def decrypt(self, ciphertext, nonce=None):
        ciphertext = bytes(ciphertext)
        if nonce is None:
            nonce, ciphertext = ciphertext[:24], ciphertext[24:]
        return _secretbox_open(self._k, bytes(nonce), ciphertext)


nacl = types.SimpleNamespace(
    signing=types.SimpleNamespace(SigningKey=SigningKey, VerifyKey=VerifyKey, SignedMessage=_Signed),
    public=types.SimpleNamespace(Box=Box, PrivateKey=PrivateKey, PublicKey=PublicKey),
    exceptions=types.SimpleNamespace(CryptoError=CryptoError, BadSignatureError=BadSignatureError),
    pure_python=True)
