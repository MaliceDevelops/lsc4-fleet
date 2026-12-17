"""Pinned GitHub transport and append-only coordination for private handoff notes."""
from dataclasses import dataclass
import base64
import binascii
import os
import re
import shutil
import subprocess

from lsc4fleet.matching import handoff_notes as n

PREFIX = "repos/" + n.REPO
MARKER = "protocol.json"
MARKER_DATA = n.B({"version": 1, "repo": n.REPO_ID, "build": n.BUILD, "image": n.IMAGE_SHA256,
                   "format": "append-only-fleet-handoffs"})
NOTE_FILE = re.compile(r"([0-9]{10})-([a-f0-9]{64})\.json\Z", re.ASCII)
URL = re.compile(r"(?:https://github\.com/|git@github\.com:|ssh://git@github\.com/)malicedevelops/lsc4-fleet(?:\.git)?/?\Z", re.I)
CREATION = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class ApiError(n.HandoffError):
    def __init__(self, status=None):
        self.status = status
        super().__init__("Shared GitHub request failed; the local queue was kept")


class Race(n.HandoffError):
    """Another contributor advanced the notes ref; only retry after a new read."""


def execute(args, *, cwd=None, environment=None, data=None):
    try:
        return subprocess.run(args, cwd=cwd, env=environment, input=data, capture_output=True,
                              timeout=24, creationflags=CREATION)
    except (OSError, subprocess.SubprocessError) as e:
        raise ApiError() from e


class GitHub:
    """Explicit github.com path only. Uses gh's own sign-in; never reads or prints a token."""

    def __init__(self):
        self.gh = shutil.which("gh")
        n.need(self.gh, "Install GitHub CLI and sign in with your own authorized account")
        skip = {"GH_TOKEN", "GITHUB_TOKEN", "GH_ENTERPRISE_TOKEN", "GITHUB_ENTERPRISE_TOKEN", "GH_HOST", "GH_REPO",
                "GH_DEBUG"}
        self.env = {name: os.environ[name] for name in os.environ if name.upper() not in skip}
        self.env.update(GH_PROMPT_DISABLED="1", GH_NO_UPDATE_NOTIFIER="1")

    def request(self, method, endpoint, data=None, *, jq=None, absent=False):
        root_ok = endpoint == "user" or endpoint == PREFIX or endpoint.startswith(PREFIX + "/git/")
        n.need(root_ok and re.fullmatch(r"[A-Za-z0-9._/-]+", endpoint) and ".." not in endpoint,
               "Refusing an unpinned GitHub request")
        args = [self.gh, "api", "--hostname", "github.com", "--method", method, endpoint]
        if jq:
            args += ["--jq", jq]
        if data is not None:
            args += ["--input", "-"]
        r = execute(args, environment=self.env, data=None if data is None else n.B(data))
        if r.returncode:
            m = re.search(rb"\(HTTP ([45][0-9]{2})\)", r.stderr)
            status = int(m[1]) if m else None
            if absent and method == "GET" and status == 404:
                return None
            raise ApiError(status)
        # Fixed jq projections bound transport output, including the tree entry counts.
        return n.parse(r.stdout, 512 * 1024)


def checkout(directory):
    """Verify the script was launched from the right local code branch and origin."""
    git = shutil.which("git")
    n.need(git, "Git is needed to verify this checkout")

    def get(*args):
        r = execute([git, "-C", str(directory), *args])
        n.need(r.returncode == 0, "This must be a local clone of the private Fleet repository")
        try:
            return r.stdout.decode("ascii").strip()
        except UnicodeError as e:
            raise n.HandoffError("Unrecognized Fleet origin or branch") from e

    n.need(URL.fullmatch(get("remote", "get-url", "origin")) and
           URL.fullmatch(get("remote", "get-url", "--push", "origin")),
           "Refusing an unexpected Fleet origin")
    n.need(get("branch", "--show-current") == n.CODE_BRANCH,
           "Switch this Fleet checkout to malice-dots before syncing")
    changed = execute([git, "-C", str(directory), "diff", "--quiet", "HEAD", "--",
                       "scripts/astra_handoff.py", "lsc4fleet/matching/handoff_notes.py",
                       "lsc4fleet/matching/handoff_remote.py"])
    n.need(changed.returncode == 0, "Use the reviewed sync code, not a locally modified copy")
    return n.matches(n.SHA, get("rev-parse", "HEAD"), "Invalid local tooling revision")


def sha(value):
    return n.matches(n.SHA, value, "Invalid Git object reference")


@dataclass
class Snapshot:
    head: str | None
    tree: str | None
    addresses: dict


class Notes:
    """Read and update only a protocol-validated notes branch, never the tooling checkout."""

    def __init__(self, api, store, check_checkout):
        self.api = api
        self.store = store
        self.check_checkout = check_checkout

    def read(self, leaf, jq, absent=False):
        return self.api.request("GET", PREFIX + leaf, jq=jq, absent=absent)

    def ref(self, branch, absent=False):
        n.need(branch in (n.NOTES_BRANCH, n.CODE_BRANCH), "Unexpected branch")
        got = self.read("/git/ref/heads/" + branch, "{ref, object:{type:.object.type,sha:.object.sha}}", absent)
        if got is None:
            return None
        n.need(type(got) is dict and got.get("ref") == "refs/heads/" + branch and
               type(got.get("object")) is dict and got["object"].get("type") == "commit", "Unexpected GitHub branch response")
        return sha(got["object"].get("sha"))

    def access(self):
        local = self.check_checkout()
        repo = self.read("", "{id,full_name,owner:{login:.owner.login,id:.owner.id},private,visibility,push:.permissions.push}")
        n.need(type(repo) is dict and repo.get("id") == n.REPO_ID and repo.get("full_name") == n.REPO and
               repo.get("owner") == {"login": n.OWNER, "id": n.OWNER_ID} and repo.get("private") is True and
               repo.get("visibility") == "private" and repo.get("push") is True, "Private Fleet repository or push access not verified")
        actor = self.api.request("GET", "user", jq="{login,id}")
        n.need(type(actor) is dict and type(actor.get("id")) is int and actor["id"] > 0, "GitHub identity is unavailable")
        login = n.matches(n.LOGIN, actor.get("login"), "GitHub login is not an eligible contributor identity")
        n.need(self.ref(n.CODE_BRANCH) == local, "Update the local malice-dots checkout to its reviewed remote revision")
        return {"id": actor["id"], "login": login, "revision": local}

    def guard(self, consent):
        n.need(self.store.consent() == consent, "Sharing consent changed; restart only after reviewing it")
        current = self.access()
        n.need(all(consent[key] == current[key] for key in current),
               "Account or tooling revision changed; review and explicitly enable sharing again")
        n.need(self.store.consent() == consent, "Sharing consent changed during verification")
        return current

    def enable(self, scope, addresses):
        actor = self.access()
        d = dict(actor, version=1, repo=n.REPO_ID, build=n.BUILD, image=n.IMAGE_SHA256,
                 scope=scope, addresses=sorted(set(addresses)))
        self.store.enable(d)
        return d

    def tree(self, ident, limit):
        filt = ("if (.truncated == true or ((.tree | length) > " + str(limit) + ")) "
                "then {truncated:true} else {sha,tree:[.tree[] | {path,mode,type,sha,size}]} end")
        result = self.read("/git/trees/" + sha(ident), filt)
        n.need(type(result) is dict and not result.get("truncated") and result.get("sha") == ident
               and type(result.get("tree")) is list and len(result["tree"]) <= limit,
               "Shared note tree is invalid or larger than the supported bound")
        by_name = {}
        for entry in result["tree"]:
            n.need(type(entry) is dict and isinstance(entry.get("path"), str) and entry["path"] not in by_name,
                   "Duplicate or invalid Git tree path")
            sha(entry.get("sha"))
            by_name[entry["path"]] = entry
        return by_name

    def blob(self, entry, maximum):
        n.need(type(entry.get("size")) is int and 0 < entry["size"] <= maximum and
               entry.get("type") == "blob" and entry.get("mode") == "100644",
               "Unexpected or oversized handoff blob")
        ident = sha(entry.get("sha"))
        result = self.read("/git/blobs/" + ident, "{sha,size,encoding,content}")
        n.need(type(result) is dict and result.get("sha") == ident and result.get("size") == entry["size"]
               and result.get("encoding") == "base64" and isinstance(result.get("content"), str),
               "GitHub blob did not match its checked tree entry")
        try:
            raw = base64.b64decode(result["content"].replace("\n", ""), validate=True)
        except (binascii.Error, ValueError) as e:
            raise n.HandoffError("Invalid GitHub blob encoding") from e
        n.need(len(raw) == entry["size"], "The blob changed size")
        return raw

    def snapshot(self, head):
        if head is None:
            return Snapshot(None, None, {})
        obj = self.read("/git/commits/" + sha(head), "{sha,tree:{sha:.tree.sha}}")
        n.need(type(obj) is dict and obj.get("sha") == head and type(obj.get("tree")) is dict,
               "Unexpected notes commit")
        root = sha(obj["tree"].get("sha"))
        entries = self.tree(root, 2)
        n.need(set(entries) in ({MARKER}, {MARKER, "records"}), "The notes branch is not a notes-only branch")
        n.need(self.blob(entries[MARKER], 600) == MARKER_DATA, "The notes branch marker has a different scope or build")
        addresses = {}
        if "records" in entries:
            folder = entries["records"]
            n.need(folder.get("type") == "tree" and folder.get("mode") == "040000", "Invalid records folder")
            for a, row in self.tree(folder["sha"], n.MAX_ADDRESSES).items():
                n.address(a)
                n.need(row.get("type") == "tree" and row.get("mode") == "040000", "Invalid per-address folder")
                addresses[a] = row["sha"]
        return Snapshot(head, root, addresses)

    def indexed(self, snapshot, a):
        a = n.address(a)
        by_id = {}
        if a in snapshot.addresses:
            for filename, row in self.tree(snapshot.addresses[a], n.MAX_PER_ADDRESS).items():
                m = NOTE_FILE.fullmatch(filename)
                n.need(m and row.get("type") == "blob" and row.get("mode") == "100644"
                       and type(row.get("size")) is int and 0 < row["size"] <= n.NOTE_MAX and m[2] not in by_id,
                       "Unrecognized record path or duplicate handoff ID")
                by_id[m[2]] = (int(m[1]), row)
        return by_id

    def load_record(self, address, ident, item):
        when, blob = item
        rec = n.received(n.parse(self.blob(blob, n.NOTE_MAX)), self.store.now())
        n.need(rec["id"] == ident and rec["at"] == when and rec["note"]["address"] == address,
               "Shared note does not match its checked path")
        return rec

    def latest(self, snapshot, target, index=None):
        index = self.indexed(snapshot, target) if index is None else index
        now = self.store.now()
        out, rejected = [], 0
        for ident, item in sorted(index.items(), key=lambda kv: (kv[1][0], kv[0]), reverse=True):
            if item[0] > now + 300 or now - item[0] > n.FRESH:
                continue
            try:
                out.append(self.load_record(target, ident, item))
            except ApiError:
                raise
            except n.HandoffError:
                rejected += 1
            if len(out) >= n.MAX_VIEW_PER_ADDRESS or len(out) + rejected == 24:
                break
        return out, rejected

    def mutate(self, consent, method, tail, data, jq):
        # Re-verify ID/owner/private visibility/push rights/account/revision for
        # every API write, including orphan tree/commit creation, not just ref updates.
        self.guard(consent)
        return self.api.request(method, PREFIX + tail, data, jq=jq)

    def append(self, consent, snapshot, records):
        n.need(0 < len(records) <= n.MAX_UPLOAD, "Unexpected shared note batch size")
        original = snapshot.head
        if self.ref(n.NOTES_BRANCH, absent=True) != original:
            raise Race("Notes advanced before append")
        tree = [{"path": rel, "type": "blob", "mode": "100644", "content": n.B(rec).decode("ascii")}
                for rel, rec in records]
        if original is None:
            tree.insert(0, {"path": MARKER, "type": "blob", "mode": "100644", "content": MARKER_DATA.decode("ascii")})
        data = dict(tree=tree)
        if snapshot.tree is not None:
            data["base_tree"] = snapshot.tree
        built = self.mutate(consent, "POST", "/git/trees", data, "{sha}")
        noreply = {"name": consent["login"],
                   "email": f"{consent['id']}+{consent['login']}@users.noreply.github.com"}
        commit = self.mutate(consent, "POST", "/git/commits", {
            "message": "Append shared Astra handoff notes", "tree": sha(built.get("sha")),
            "parents": [] if original is None else [original],
            "author": noreply, "committer": noreply,
        }, "{sha}")
        child = sha(commit.get("sha"))
        if self.ref(n.NOTES_BRANCH, absent=True) != original:
            raise Race("Another contributor appended during the write")
        try:
            if original is None:
                self.mutate(consent, "POST", "/git/refs", {
                    "ref": "refs/heads/" + n.NOTES_BRANCH, "sha": child,
                }, "{ref}")
            else:
                self.mutate(consent, "PATCH", "/git/refs/heads/" + n.NOTES_BRANCH, {"sha": child, "force": False}, "{ref}")
        except ApiError as e:
            if e.status in (409, 422) and self.ref(n.NOTES_BRANCH, absent=True) != original:
                raise Race("Non-fast-forward append; checked a newer remote head") from e
            raise

    def acknowledge(self, snapshot, todo):
        seen = {}
        count = 0
        for key, rec in todo:
            a = rec["note"]["address"]
            if a not in seen:
                seen[a] = self.indexed(snapshot, a)
            item = seen[a].get(rec["id"])
            n.need(item is not None, "The append was not found on readback; queue retained")
            remote = self.load_record(a, rec["id"], item)
            n.need(remote["author"].lower() == rec["author"].lower() and remote["note"] == rec["note"],
                   "Shared record conflicts with queued content; not replacing it")
            self.store.acknowledge(key, remote)
            count += 1
        return count

    def run(self, interest=(), *, upload=True):
        # No repository or account access at all without the local explicit marker.
        consent = self.store.consent()
        interest = {n.address(a) for a in interest}
        n.need(len(interest) <= n.MAX_SCOPE and all(n.in_scope(consent, a) for a in interest),
               "Requested addresses are outside this checkout's approved scope")
        with self.store.lock("sync"):
            actor = self.guard(consent)
            previous = self.store.view()
            if not interest and consent["scope"] == "selected":
                interest = set(consent["addresses"])
            queued = self.store.pending(consent)[:n.MAX_UPLOAD] if upload else []
            receipts = [(key, n.envelope(actor["login"], note, at, self.store.now())) for key, at, note in queued]
            # Include pending target contexts when room remains, without broadening scope.
            for _, _, note in queued:
                if len(interest) < n.MAX_SCOPE:
                    interest.add(note["address"])
            if upload and consent["scope"] == "all-tu8":
                for a in previous.get("addresses", ()):
                    if len(interest) < n.MAX_SCOPE:
                        interest.add(a)
            posted = 0
            for retry in range(3):
                head = self.ref(n.NOTES_BRANCH, absent=True)
                cached = previous.get("addresses", {})
                if not receipts and head is not None and previous.get("head") == head and interest <= set(cached):
                    data = previous
                    rejected = 0
                    checked_through = head
                    break
                snapshot = self.snapshot(head)
                stale_files = {}
                changes = []
                for _, rec in receipts:
                    a = rec["note"]["address"]
                    if a not in stale_files:
                        stale_files[a] = self.indexed(snapshot, a)
                    idx = stale_files[a]
                    hit = idx.get(rec["id"])
                    if hit:
                        old = self.load_record(a, rec["id"], hit)
                        n.need(old["note"] == rec["note"], "ID collision or altered remote note; pending work kept")
                        continue
                    changes.append((n.relpath(rec), rec))
                by_addr = {}
                for _, rec in changes:
                    a = rec["note"]["address"]
                    by_addr[a] = by_addr.get(a, 0) + 1
                n.need(len(set(snapshot.addresses) | set(by_addr)) <= n.MAX_ADDRESSES and
                       all(len(stale_files[a]) + k <= n.MAX_PER_ADDRESS for a, k in by_addr.items()),
                       "Shared note branch hit a history cap; no note was overwritten")
                if changes:
                    try:
                        self.append(consent, snapshot, changes)
                    except Race:
                        if retry == 2:
                            raise
                        continue
                    posted = len(changes)
                    snapshot = self.snapshot(self.ref(n.NOTES_BRANCH, absent=True))
                self.acknowledge(snapshot, receipts)
                contexts, rejected = {}, 0
                for a in sorted(interest):
                    contexts[a], bad = self.latest(snapshot, a)
                    rejected += bad
                checked_through = snapshot.head
                data = {"addresses": contexts, "head": snapshot.head}
                break
            data = dict(data, checkedAt=self.store.now())
            self.store.save(data)
            return {"head": checked_through, "posted": posted, "pending": self.store.status()["pending"],
                    "rejected": rejected, "addresses": sorted(interest), "checkedAt": data["checkedAt"]}
