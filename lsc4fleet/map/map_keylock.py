"""Keys typed on the map come locked to this PC: it makes an RSA-3072 key pair once (state/map_key.json, the
private half never leaves this PC) and posts only the public half. The browser locks each key with RSA-OAEP (SHA-256)
to it, together with the agent's name, the address its keys go to and the time; the mailbox only ever holds that. Here
it opens it (unseal); map_commands checks those three and stores the key through /api/key, as the settings page does.
No key is ever sent back. The board pins the lock's fingerprint the first time and refuses a changed one; this PC's
settings page shows it to compare."""
import base64, hashlib, hmac, json, os, secrets
from lsc4fleet.core import config


KEYFILE = config.STATE + '/map_key.json'
PAIR = []   # (n, d), read once
SMALL = [p for p in range(3, 2000, 2) if all(p % q for q in range(3, int(p ** .5) + 1, 2))]


def prime(bits):
    while True:
        p = secrets.randbits(bits) | 3 << bits - 2 | 1   # top two bits set: p*q has all its bits
        if any(p % q == 0 for q in SMALL) or p % 65537 == 1:
            continue
        d, s = p - 1, 0
        while d % 2 == 0:
            d, s = d // 2, s + 1
        for _ in range(40):   # Miller-Rabin
            x = pow(secrets.randbelow(p - 3) + 2, d, p)
            if x in (1, p - 1):
                continue
            for _ in range(s - 1):
                x = x * x % p
                if x == p - 1:
                    break
            else:
                break
        else:
            return p


def keypair():
    if not PAIR:
        if not os.path.exists(KEYFILE):   # once per PC; under a second
            p, q = prime(1536), prime(1536)
            os.makedirs(config.STATE, exist_ok=True)
            config.write(KEYFILE, {'n': hex(p * q), 'd': hex(pow(65537, -1, (p - 1) * (q - 1)))})
        k = json.load(open(KEYFILE, encoding='utf-8'))
        PAIR[:] = [int(k['n'], 16), int(k['d'], 16)]
    return PAIR


b64u = lambda b: base64.urlsafe_b64encode(b).rstrip(b'=').decode()
unb64u = lambda s: base64.urlsafe_b64decode(s + '=' * (-len(s) % 4))
kid = lambda n: hashlib.sha256(n.to_bytes(384, 'big')).hexdigest()[:16]


def public():
    """The public half as a JWK the browser's WebCrypto imports for RSA-OAEP with SHA-256."""
    n = keypair()[0]
    return {'kty': 'RSA', 'alg': 'RSA-OAEP-256', 'n': b64u(n.to_bytes(384, 'big')), 'e': 'AQAB', 'kid': kid(n)}


def mgf1(seed, n):
    return b''.join(hashlib.sha256(seed + i.to_bytes(4, 'big')).digest() for i in range((n + 31) // 32))[:n]


def open_block(c):
    """One RSA-OAEP block (RFC 8017 7.1.2, SHA-256, no label). Every failure is the same error, so it tells nothing."""
    n, d = keypair()
    c = unb64u(c)
    if len(c) != 384 or int.from_bytes(c, 'big') >= n:
        raise ValueError('that key did not open: type it again')
    em, h = pow(int.from_bytes(c, 'big'), d, n).to_bytes(384, 'big'), 32
    seed = bytes(a ^ b for a, b in zip(em[1:1 + h], mgf1(em[1 + h:], h)))
    db = bytes(a ^ b for a, b in zip(em[1 + h:], mgf1(seed, 384 - h - 1)))
    rest = db[h:].lstrip(b'\0')
    if (em[0] != 0) | (not hmac.compare_digest(db[:h], hashlib.sha256(b'').digest())) | (rest[:1] != b'\1'):
        raise ValueError('that key did not open: type it again')
    return rest[1:]


def lock(nb, b):
    """Bytes (or msg as JSON) locked with RSA-OAEP (SHA-256) to the public key whose modulus is nb, as the board's browser
    locks them: the self-test's stand-in for it."""
    n, b, k, h = int.from_bytes(nb, 'big'), b if isinstance(b, bytes) else json.dumps(b).encode(), len(nb), 32
    if k != 384 or len(b) > k - 2 * h - 2:
        raise ValueError('cannot lock that')
    db, seed = hashlib.sha256(b'').digest() + b'\0' * (k - len(b) - 2 * h - 2) + b'\1' + b, secrets.token_bytes(h)
    mdb = bytes(x ^ y for x, y in zip(db, mgf1(seed, k - h - 1)))
    em = b'\0' + bytes(x ^ y for x, y in zip(seed, mgf1(mdb, h))) + mdb
    return b64u(pow(int.from_bytes(em, 'big'), 65537, n).to_bytes(k, 'big'))


def fingerprint():
    """This PC's lock as people compare it by eye: the board shows the one it locks keys to, this PC's page its own."""
    h = hashlib.sha256(keypair()[0].to_bytes(384, 'big')).hexdigest()[:20].upper()
    return ' '.join(h[i:i + 4] for i in range(0, 20, 4))


def unseal(k, ct):
    """A key the map locked to this PC: {'agent', 'to', 'key', 't'}."""
    if k != kid(keypair()[0]):
        raise ValueError("that key was locked to this PC's old lock: reload the board and type it again")
    try:
        return json.loads(b''.join(open_block(c) for c in ct))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise ValueError('that key did not open: type it again') from None
