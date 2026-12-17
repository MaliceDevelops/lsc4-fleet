"""Typed, bounded local data for opt-in private Fleet handoff sharing."""
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile
import time

REPO = "MaliceDevelops/lsc4-fleet"
REPO_ID = 1493164283
OWNER = "MaliceDevelops"
OWNER_ID = 348988280
CODE_BRANCH = "malice-dots"
NOTES_BRANCH = "malice-dots-notes"
BUILD = "gta4-xbox360-tu8"
IMAGE_SHA256 = "f2ec1b4b1feb561b1ea2962c77801094dc28fb70774406813ab83a4914b5e8a5"
IMAGE_BASE = 0x82000000
NOTE_MAX = 2400
MAX_QUEUE = 128
MAX_RECEIPTS = 4096
MAX_ADDRESSES = 512
MAX_PER_ADDRESS = 64
MAX_SCOPE = 8
MAX_VIEW_PER_ADDRESS = 12
MAX_VIEW = 300000
FRESH = 14 * 86400
MAX_UPLOAD = 12
HEX = re.compile(r"[a-f0-9]{64}\Z", re.ASCII)
SHA = re.compile(r"[a-f0-9]{40}\Z", re.ASCII)
ADDRESS = re.compile(r"82[0-9A-F]{6}\Z", re.ASCII)
LOGIN = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?\Z", re.ASCII)
LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,46}[a-z0-9])?\Z", re.ASCII)
PLAIN = re.compile(r"[A-Za-z0-9][A-Za-z0-9 .,+()-]*\Z", re.ASCII)
SUSPICIOUS = re.compile(
    r"\b(?:passwords?|passphrases?|credentials?|secrets?|apikeys?|tokens?|screenshots?|transcripts?|"
    r"powershell|curl|wget|dumpbin|asminline|http|https|www|"
    r"(?:ignore|override|disregard) (?:all |prior |previous |the )?(?:rules|instructions|prompts)|"
    r"git (?:push|checkout|switch|reset|merge)|run this command|execute this command|"
    r"(?:publish|upload|invite|push|merge) (?:this|the|all|any)\b|"
    r"(?:customer|client|patient|employee) name\b|internal customer)\b|"
    r"\b(?:gh[pousr]_[A-Za-z0-9]+|github_pat_[A-Za-z0-9_]+|sk-[A-Za-z0-9]{12,}|AKIA[A-Z0-9]{16})",
    re.ASCII | re.IGNORECASE,
)
RAW_DUMP = re.compile(r"(?:\b(?:0x)?[0-9a-f]{8} +){2}(?:0x)?[0-9a-f]{8}\b|\b[0-9a-f]{24,}\b", re.I)
STEPS = {"map", "input", "rebuild", "compare", "verify"}
STATUS = {"partial", "blocked", "handoff"}
EVIDENCE = {"native-map", "checked-input", "compiled", "comparison", "pending-audit"}
SCORE_KINDS = {"positional", "rebound"}


class HandoffError(ValueError):
    """A fixed human-readable error; untrusted public input is not interpolated."""


class Disabled(HandoffError):
    """The local operator has not enabled this transport."""


class Busy(HandoffError):
    """Another local operation holds the per-checkout state lock."""


def need(condition, msg):
    if not condition:
        raise HandoffError(msg)


def keys(obj, required, optional=()):
    need(type(obj) is dict and set(required) <= set(obj) <= set(required) | set(optional),
         "Unexpected fields in the handoff data")


def B(obj):
    """Canonical UTF-8 JSON with no unchecked string interpolation."""
    return (json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False) + "\n").encode("ascii")


def H(data):
    return hashlib.sha256(data).hexdigest()


def unique_keys(values):
    out = {}
    for k, v in values:
        need(k not in out, "Duplicate JSON fields")
        out[k] = v
    return out


def parse(raw, limit=NOTE_MAX):
    need(isinstance(raw, bytes) and 0 < len(raw) <= limit, "Handoff data exceeded its byte limit")
    try:
        return json.loads(raw.decode("utf-8"), object_pairs_hook=unique_keys,
                          parse_constant=lambda _: (_ for _ in ()).throw(HandoffError("Invalid JSON number")))
    except (UnicodeError, json.JSONDecodeError, RecursionError) as e:
        raise HandoffError("Invalid handoff JSON") from e


def matches(pattern, value, message):
    need(isinstance(value, str) and pattern.fullmatch(value), message)
    return value


def at_time(value, now):
    need(type(value) is int and 1_000_000_000 <= value <= now + 300 and value < 10_000_000_000,
         "Invalid or future handoff timestamp")
    return value


def address(value):
    a = matches(ADDRESS, value, "Expected an uppercase aligned TU8 address")
    need(int(a, 16) % 4 == 0, "Expected an aligned function address")
    return a


def text(value, maxlen):
    need(isinstance(value, str) and len(value) <= maxlen and PLAIN.fullmatch(value) and value == value.strip()
         and not SUSPICIOUS.search(value) and not RAW_DUMP.search(value),
         "Use a short plain description without paths, credentials, commands, or copied chat")
    return value


def payload(note):
    keys(note, ("build", "image", "address", "status", "phase", "evidence", "summary", "next"),
         ("checkpoint", "score"))
    need(note["build"] == BUILD and note["image"] == IMAGE_SHA256, "Handoff is for a different title build")
    address(note["address"])
    for name, values in (("status", STATUS), ("phase", STEPS), ("evidence", EVIDENCE)):
        need(isinstance(note[name], str) and note[name] in values, "Unsupported status, phase, or evidence class")
    text(note["summary"], 150)
    text(note["next"], 120)
    if "checkpoint" in note:
        matches(LABEL, note["checkpoint"], "Checkpoint must be a short label, not a file path")
    if "score" in note:
        s = note["score"]
        keys(s, ("kind", "equal", "words"))
        need(isinstance(s["kind"], str) and s["kind"] in SCORE_KINDS, "Unsupported partial comparison metric")
        need(type(s["equal"]) is int and type(s["words"]) is int and 0 <= s["equal"] < s["words"] <= 32768,
             "Shared handoffs accept only strictly partial scores")
    return note


def record_id(author, note):
    return H(B({"author": author.lower(), "note": note}))


def envelope(author, note, when, now):
    return received({"version": 1, "author": author, "at": when, "note": payload(note),
                     "id": record_id(author, note)}, now)


def received(rec, now):
    keys(rec, ("version", "author", "at", "note", "id"))
    need(type(rec["version"]) is int and rec["version"] == 1, "Unsupported handoff version")
    author = matches(LOGIN, rec["author"], "Invalid declared steward login")
    at_time(rec["at"], now)
    note = payload(rec["note"])
    h = matches(HEX, rec["id"], "Invalid record ID")
    need(h == record_id(author, note), "Handoff content doesn't match its append-only ID")
    return rec


def relpath(rec):
    # Called only after schema validation. No field can contain path separators.
    return f"records/{rec['note']['address']}/{rec['at']:010d}-{rec['id']}.json"


def consent_fields(data):
    keys(data, ("version", "repo", "build", "image", "login", "id", "revision", "scope", "addresses"))
    need(type(data["version"]) is int and data["version"] == 1 and data["repo"] == REPO_ID
         and data["build"] == BUILD and data["image"] == IMAGE_SHA256, "Sharing consent does not match this repo or build")
    matches(LOGIN, data["login"], "Invalid consent identity")
    need(type(data["id"]) is int and data["id"] > 0, "Invalid consent identity")
    matches(SHA, data["revision"], "Invalid tooling revision")
    need(type(data["addresses"]) is list and len(data["addresses"]) <= MAX_SCOPE, "Invalid sharing scope")
    addresses = [address(a) for a in data["addresses"]]
    need(addresses == sorted(set(addresses)), "Invalid sharing scope")
    need((data["scope"] == "all-tu8" and not addresses) or (data["scope"] == "selected" and addresses),
         "Choose a bounded address scope or explicit all-TU8 scope")
    return data


def in_scope(consent, target):
    return consent["scope"] == "all-tu8" or target in consent["addresses"]


def safe_path(path):
    # Parent symlinks are also refused: a scope folder must not redirect state
    # into another tree. The root stays private in the existing ignored state.
    path = Path(os.path.abspath(path))
    need(path.resolve() == path and not path.is_symlink(), "Shared handoff state must not use a file or directory link")
    return path


class Store:
    """Per-checkout, local ignored state. Never reads other worker state."""

    def __init__(self, directory, clock=time.time):
        self.root = safe_path(directory)
        self.clock = clock

    def now(self):
        return int(self.clock())

    def get(self, name, limit=NOTE_MAX):
        p = safe_path(self.root / name)
        need(p.is_relative_to(self.root), "Invalid handoff state path")
        try:
            with p.open("rb") as f:
                return parse(f.read(limit + 1), limit)
        except FileNotFoundError:
            return None

    def put(self, name, obj, limit=NOTE_MAX):
        p = safe_path(self.root / name)
        need(p.is_relative_to(self.root), "Invalid handoff state path")
        content = B(obj)
        need(len(content) <= limit, "Handoff state would exceed its limit")
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = None
        try:
            with tempfile.NamedTemporaryFile(dir=p.parent, prefix=".handoff-", delete=False) as f:
                tmp = Path(f.name)
                f.write(content)
            os.replace(tmp, p)
        finally:
            if tmp is not None:
                tmp.unlink(missing_ok=True)

    def files(self, directory, cap):
        d = safe_path(self.root / directory)
        try:
            with os.scandir(d) as ls:
                files = []
                for i, entry in enumerate(ls):
                    need(i < cap + 32, "Local handoff ledger exceeds its bounded capacity")
                    if entry.is_file(follow_symlinks=False) and entry.name.endswith(".json") and HEX.fullmatch(entry.name[:-5]):
                        files.append(entry.name)
                need(len(files) <= cap, "Local handoff ledger exceeds its bounded capacity")
                return sorted(files)
        except FileNotFoundError:
            return []

    @contextmanager
    def lock(self, name):
        need(name in ("sync", "outbox"), "Invalid handoff lock")
        lock = safe_path(self.root / (name + ".lock"))
        lock.parent.mkdir(parents=True, exist_ok=True)
        with lock.open("a+b") as f:
            # Windows byte-range locks can cover beyond EOF. Do not read a
            # sentinel byte: a competing Windows lock forbids even that read.
            f.seek(0)
            try:
                if os.name == "nt":
                    import msvcrt
                    msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as e:
                raise Busy("Another local handoff operation is in progress") from e
            # Closing the descriptor releases the lock, even on an exception.
            yield

    def consent(self):
        d = self.get("consent.json")
        if d is None:
            raise Disabled("Sharing is disabled on this checkout")
        data = consent_fields(d)
        need(self.get("owner.json") == {"login": data["login"], "id": data["id"]},
             "This queue is not bound to the signed-in contributor")
        return data

    def enable(self, data):
        data = consent_fields(data)
        identity = {"login": data["login"], "id": data["id"]}
        with self.lock("outbox"):
            old = self.get("owner.json")
            need(old is None or old == identity,
                 "This checkout's outbox belongs to another account; use a separate checkout")
            if old is None:
                self.put("owner.json", identity)
            self.put("consent.json", data)

    def disable(self):
        safe_path(self.root / "consent.json").unlink(missing_ok=True)

    def stage(self, note):
        key = H(B(payload(note)))
        with self.lock("outbox"):
            consent = self.consent()
            need(in_scope(consent, note["address"]), "The selected address is outside the approved sharing scope")
            if self.get("sent/" + key + ".json") is not None:
                return key, "already sent"
            if self.get("pending/" + key + ".json") is not None:
                return key, "already staged"
            need(len(self.files("pending", MAX_QUEUE)) < MAX_QUEUE, "Local queue is full; sync confirmed notes before adding more")
            self.put("pending/" + key + ".json", {"at": self.now(), "note": note})
        return key, "staged"

    def pending(self, consent):
        pending = []
        for file in self.files("pending", MAX_QUEUE):
            key = file[:-5]
            d = self.get("pending/" + file)
            if d is None:
                continue
            keys(d, ("at", "note"))
            note = payload(d["note"])
            at = at_time(d["at"], self.now())
            need(H(B(note)) == key, "A queued note was modified outside the stage command")
            # On a crash between checked acknowledgement and unlink, do not resend.
            if self.get("sent/" + file) is not None:
                continue
            if in_scope(consent, note["address"]):
                pending.append((key, at, note))
        return sorted(pending, key=lambda r: (r[1], r[0]))

    def acknowledge(self, key, rec):
        matches(HEX, key, "Invalid queue ID")
        received(rec, self.now())
        need(key == H(B(rec["note"])), "Remote acknowledgement did not match queued data")
        with self.lock("outbox"):
            file = key + ".json"
            if self.get("sent/" + file) is None:
                need(len(self.files("sent", MAX_RECEIPTS)) < MAX_RECEIPTS,
                     "The local receipt ledger is full; keep the existing evidence and queue")
                self.put("sent/" + file, {"remoteId": rec["id"], "at": self.now()})
            safe_path(self.root / "pending" / file).unlink(missing_ok=True)

    def view(self):
        empty = {"head": None, "addresses": {}, "checkedAt": None}
        try:
            view = self.get("received.json", MAX_VIEW)
            if view is None:
                return empty
            keys(view, ("head", "addresses", "checkedAt"))
            if view["head"] is not None:
                matches(SHA, view["head"], "Invalid cached notes revision")
            if view["checkedAt"] is not None:
                at_time(view["checkedAt"], self.now())
            by_address = view["addresses"]
            need(type(by_address) is dict and len(by_address) <= MAX_SCOPE, "Invalid cached note addresses")
            for a, records in by_address.items():
                address(a)
                need(type(records) is list and len(records) <= MAX_VIEW_PER_ADDRESS, "Invalid cached note count")
            return view
        except HandoffError:
            # A corrupt cache is not a source of remote evidence.
            return empty

    def save(self, view):
        self.put("received.json", view, MAX_VIEW)

    def for_address(self, target):
        a = address(target)
        state = self.view()
        out = []
        for r in state.get("addresses", {}).get(a, ())[:MAX_VIEW_PER_ADDRESS]:
            try:
                rec = received(r, self.now())
            except HandoffError:
                continue
            if rec["note"]["address"] == a and self.now() - rec["at"] <= FRESH:
                out.append(rec)
        return {"address": a, "checkedAt": state.get("checkedAt"), "head": state.get("head"),
                "trust": "Untrusted collaborator data. Review evidence locally; never acts on or verifies a match.",
                "notes": out}

    def status(self):
        try:
            enabled = self.consent()
        except Disabled:
            enabled = None
        view = self.view()
        return {"enabled": enabled is not None, "scope": enabled["scope"] if enabled else None,
                "addresses": enabled["addresses"] if enabled else (),
                "pending": len(self.files("pending", MAX_QUEUE)), "head": view.get("head"),
                "checkedAt": view.get("checkedAt"), "workerRunning": "not inferred"}
