"""The tools/ hold: the team's tools/ and HOW-TO-MATCH.md on main, and the Rust picker's code, run only once
this PC (or AUTO_OK) has OK'd that exact tree. Also each batch's frozen function index and the Rust code it runs."""
import ast, contextlib, csv, hashlib, io, json, os, re, subprocess, sys, tempfile, time
from lsc4fleet.core import config, pinning


TOOLS_SEEN = config.STATE + '/tools_seen.json'   # each repo's tools/ the fleet may run: as first set up or started with, or OK'd since


def tools_seen():
    """{'cpp'|'rust': {'commit', 'tree', 'at'}} (an older file held the C++ repo's alone)."""
    try:
        s = json.load(open(TOOLS_SEEN, encoding='utf-8'))
        return {'cpp': s} if 'tree' in s else s if isinstance(s, dict) else {}
    except (OSError, ValueError, TypeError):
        return {}


STEER = ('tools', 'HOW-TO-MATCH.md', 'REGALLOC-STUDY.md')   # what of a repo runs here (tools/) or steers what the AI is
# told: the guide, and the study whose parts Combined beta shows on a stalled row (stall_ladder). The study's id is in a
# tree only where the repo has one, so a record made before it (the Rust repo's, which has none) still reads the same.


FLAGS = re.compile(r'/O[12](?: /GR)?')   # the compiler flags a matches.csv row may have here (and a model's reply)
HEADER = ['address', 'symbol', 'flags']   # matches.csv's first line, exactly
ADDR = re.compile(r'[0-9A-F]{8}', re.I)
SWITCH = re.compile(r'[/-][A-Za-z0-9_+=-]+')   # one cl switch: no file name, path, @file or quote can be in it
NEVER = re.compile(r'[/-](?:F|I|AI|B|T|Y|P|doc|link|d\d)', re.I)   # switches that name files to write or read, or other compiler parts
ODD = {}   # a matches.csv's git blob id -> its rows with other flags, and those no OK can pass
ODD_AT = {}   # (clone, rev) -> those, as tools_tree last saw them (for the settings page)


def csv_rows(raw):
    """matches.csv (bytes) as match.py reads it (universal newlines; delimiters are ASCII in any encoding), as dicts.
    ValueError unless its header is exactly HEADER: a quoted field could hide rows in it otherwise."""
    r = csv.DictReader(io.StringIO(raw.decode('utf-8', 'replace').replace('\r\n', '\n').replace('\r', '\n')))
    try:
        if r.fieldnames != HEADER:
            raise ValueError('its header is not exactly address,symbol,flags')
        return list(r)
    except csv.Error as e:
        raise ValueError('it does not read as CSV: %s' % e)


def never(r):
    """Why no OK can pass this matches.csv row, or ''."""
    if None in r or None in r.values():
        return 'it has more or fewer than 3 fields'
    if not ADDR.fullmatch(r['address']):
        return 'its address is not 8 hex digits'
    bad = [f for f in r['flags'].split() if not SWITCH.fullmatch(f) or NEVER.match(f)]
    return 'cl switches that name files, @files or other compiler parts: %s' % ' '.join(bad) if bad else ''


def odd_rows(raw, blob=None):
    """matches.csv (bytes) as {'odd': [[address, flags]] of rows whose flags aren't FLAGS, 'never': [[address, flags,
    why]] of rows no OK can pass}. match.py puts a row's flags on cl's command line, where /Fa or /FI could write or read
    any file: odd ones wait for an OK like tools/, those in never() (and a file not read as match.py reads it) never run."""
    blob = blob or hashlib.sha1(b'blob %d\0' % len(raw) + raw).hexdigest()
    if blob not in ODD:
        out = {'odd': [], 'never': []}
        try:
            for r in csv_rows(raw):
                if why := never(r):
                    out['never'].append([str(r.get('address')), str(r.get('flags')), why])
                elif not FLAGS.fullmatch(r['flags']):
                    out['odd'].append([r['address'], r['flags']])
        except ValueError as e:
            out = {'odd': [], 'never': [['', '', 'matches.csv: %s' % e]]}
        ODD[blob] = out
    return ODD[blob]


def odd_id(rows):
    """What tools_tree adds for odd or never-OK rows: the hash of the odd rows exactly as the page lists them."""
    return (' odd-' + hashlib.sha256(json.dumps(rows['odd']).encode('utf-8')).hexdigest()[:16] if rows['odd'] else '') + \
        (' never' if rows['never'] else '')


def tools_tree(d, rev='origin/main'):
    """The git ids of tools/, HOW-TO-MATCH.md and REGALLOC-STUDY.md at rev in the clone d, as one ('' when there's no tools/), and of
    matches.csv's rows with odd flags when it has any: a change to any of them waits for an OK on this PC."""
    r = subprocess.run([pinning.exe('git'), '-C', d, 'ls-tree', rev, '--', *STEER, 'matches.csv'], capture_output=True, text=True, creationflags=config.NOWIN)
    ids = {p: l.split()[2] for l in r.stdout.splitlines() if '\t' in l for p in [l.split('\t', 1)[1]]} if r.returncode == 0 else {}
    if 'tools' not in ids:
        return ''
    odd = {'odd': [], 'never': []}
    if 'matches.csv' in ids:
        b = subprocess.run([pinning.exe('git'), '-C', d, 'cat-file', 'blob', ids['matches.csv']], capture_output=True, creationflags=config.NOWIN)
        odd = odd_rows(b.stdout, ids['matches.csv']) if b.returncode == 0 else {'odd': [], 'never': [['', '', 'matches.csv could not be read']]}
    ODD_AT[d, rev] = odd
    return ' '.join([ids.get(p, '-') for p in STEER[:2]] + [ids[p] for p in STEER[2:] if p in ids]) + odd_id(odd)


def steered(tree):
    """The ids in a tools_tree() of what runs or steers (tools/, the guide, the study), without matches.csv's."""
    return [x for x in tree.split() if not x.startswith('odd-') and x != 'never']


def flags_held(wt):
    """'' when every row of the matches.csv match.py reads in wt has FLAGS, or its odd ones are as OK'd on this PC's
    settings page; else why not. Checked before any compile, since match.py uses a listed row's flags."""
    try:
        rows = odd_rows(open(wt + '/matches.csv', 'rb').read())
    except FileNotFoundError:
        return ''
    if rows['never']:
        a, f, why = rows['never'][0]
        return 'matches.csv has %d row(s) no OK can pass (%s: %s): the team has to fix it' % (len(rows['never']), a or 'the file', why)
    if not rows['odd'] or (tools_seen().get('cpp') or {}).get('tree', '').endswith(odd_id(rows)):
        return ''
    return ("matches.csv has %d row(s) whose compiler flags aren't /O1, /O2 or /O2 /GR (%s), and they go on cl's command "
            "line here: OK them at the top of this PC's settings page first" % (len(rows['odd']), ' '.join(rows['odd'][0])[:60]))


RUST_RUNS = ('tools/nextbatch.py', 'tools/xbox360-re/vmx128dis.py')
RUST_PATH = ('tools', 'tools/xbox360-re')
INDEX_PATH = 'rust/docs/function-index/'
# Also protect imports used by older approved versions of the fleet's picker.
PICKER_MODULES = {'capstone', 'functools', 'sqlite3', 'os', 'json'}
CODE_AT = {}


def _git_bytes(d, *args, data=None):
    p = subprocess.run([pinning.exe('git'), '-C', d, *args], input=data, capture_output=True,
                       timeout=120, creationflags=config.NOWIN)
    if p.returncode:
        raise RuntimeError('Cannot verify Rust tools: git '+args[0]+' failed')
    return p.stdout


def _commit(d, rev):
    sha = _git_bytes(d,'rev-parse','--verify',rev+'^{commit}').strip().decode('ascii')
    if not re.fullmatch('[0-9a-f]{40}',sha):
        raise RuntimeError('Invalid Git commit for tool approval')
    return sha


def _tree_files(d, sha, *paths):
    files = {}
    for item in _git_bytes(d,'ls-tree','-rz',sha,'--',*paths).split(b'\0'):
        if not item:
            continue
        meta, name = item.split(b'\t',1)
        mode, kind, oid = meta.decode('ascii').split()
        path = name.decode('utf-8')
        if (mode not in ('100644','100755') or kind!='blob' or not re.fullmatch('[0-9a-f]{40}',oid)
                or any(part in ('','.','..') or part.casefold()=='.git' or part.endswith((' ','.'))
                       for part in path.split('/')) or '\\' in path or ':' in path or path in files):
            raise RuntimeError('Unsupported Rust tool tree entry')
        files[path]=oid
    return files


def _check_blob(oid, raw):
    if hashlib.sha1(b'blob '+str(len(raw)).encode()+b'\0'+raw).hexdigest()!=oid:
        raise RuntimeError('Rust snapshot content does not match its pinned Git blob')
    return raw


def _blobs(d, files):
    if not files:
        return
    data=''.join(oid+'\n' for oid in files.values()).encode('ascii')
    stream=io.BytesIO(_git_bytes(d,'cat-file','--batch',data=data))
    for path,oid in files.items():
        header=stream.readline().split()
        if len(header)!=3 or header[:2]!=[oid.encode('ascii'),b'blob']:
            raise RuntimeError('Unreadable Git object in Rust tools')
        raw=stream.read(int(header[2]))
        if stream.read(1)!=b'\n':
            raise RuntimeError('Incomplete Git response for Rust tools')
        yield path,_check_blob(oid,raw)


def _imports(raw, path):
    """Unknown loaders or paths require whole-tree approval. No code is run here."""
    tree=ast.parse(raw)
    names=set()
    for node in ast.walk(tree):
        if isinstance(node,(ast.Import,ast.ImportFrom)):
            if isinstance(node,ast.ImportFrom) and node.level:
                return None
            modules=[node.module] if isinstance(node,ast.ImportFrom) else [a.name for a in node.names]
            for name in modules:
                base=name.split('.')[0]
                if base in {'importlib','runpy','ctypes','zipimport','marshal','pkgutil'}:
                    return None
                names.add(base)
        if isinstance(node,ast.Name) and node.id in {'exec','eval','__import__','compile','__loader__'}:
            return None
        if isinstance(node,ast.Attribute) and (node.attr in {'exec_module','load_module','startfile','Popen','execv'} or
                node.attr in {'executable','system','popen','spawn'} and ast.unparse(node.value) in ('os','sys','subprocess')):   # not argparse's a.system
            return None
        if isinstance(node,ast.Call):
            func=ast.unparse(node.func)
            if re.fullmatch(r'sys\.path\.\w+',func):   # its own call: subprocess.run(...).stdout.strip() is no loader
                if func!='sys.path.insert' or len(node.args)!=2 or ast.unparse(node.args[1]) not in (
                        "'tools'", "os.path.join(ROOT, 'tools')", "os.path.join(HERE, 'xbox360-re')",
                        "os.path.join(os.path.dirname(os.path.abspath(__file__)), 'xbox360-re')"):
                    return None
            if re.fullmatch(r'subprocess\.\w+',func):
                if func!='subprocess.run' or not node.args or any(k.arg in ('shell','executable',None) for k in node.keywords):
                    return None
                cmd=node.args[0]
                if isinstance(cmd,ast.List) and cmd.elts and isinstance(cmd.elts[0],ast.Constant) and cmd.elts[0].value in ('git','gh'):
                    continue
                if not (path=='tools/nextbatch.py' and isinstance(cmd,ast.Name) and cmd.id=='a'):
                    return None
            if func=='run' and path=='tools/nextbatch.py' and (not node.args or
                    not isinstance(node.args[0],ast.Constant) or node.args[0].value not in ('git','gh')):
                return None
    return names


def rust_code(d, rev):
    """Fingerprint the known dependency graph. A picker always uses approved blobs
    even if a future loader escapes the static analysis."""
    sha=_commit(d,rev)
    if (d,sha) in CODE_AT:
        return CODE_AT[d,sha]
    files=_tree_files(d,sha,'tools')
    if not files:
        raise RuntimeError('Missing Rust tools')
    whole=_git_bytes(d,'rev-parse','--verify',sha+':tools').strip().decode('ascii')
    if not re.fullmatch('[0-9a-f]{40}',whole):
        raise RuntimeError('Invalid Rust tools tree')
    roots=set()
    named={}
    for path in files:
        parts=path.split('/')
        for i in range(1,len(parts)):
            part=parts[i]
            if i==len(parts)-1 and not part.lower().endswith('.py'):
                continue
            module=part[:-3] if i==len(parts)-1 else part
            named.setdefault(module.casefold(),set()).add(path)
        for root in RUST_PATH:
            if path.startswith(root+'/'):
                roots.add((root,path[len(root)+1:].split('/')[0]))
    todo=set(RUST_RUNS)
    for name in sys.stdlib_module_names | PICKER_MODULES:   # only a file on the pickers' path shadows a module
        todo.update(p for p in named.get(name.casefold(),()) if p.rsplit('/',1)[0] in RUST_PATH)
    fallback=(not todo.issubset(files) or any(p.lower().endswith(('.pyd','.pyc','.dll','.so','.pth','.zip'))
                                            or '/__pycache__/' in p for p in files))
    covered=set()
    while todo and not fallback:
        batch={p:files[p] for p in sorted(todo)}
        covered.update(todo)
        todo.clear()
        for path,raw in _blobs(d,batch):
            if not path.lower().endswith('.py'):
                continue
            try:
                deps=_imports(raw,path)
            except (SyntaxError,UnicodeError,ValueError,RecursionError):
                deps=None
            if deps is None:
                fallback=True
                break
            for name in deps:
                todo.update(named.get(name.casefold(),set())-covered)
    result=whole if fallback else hashlib.sha256(repr((sorted(roots),sorted((p,files[p]) for p in covered))).encode()).hexdigest()
    CODE_AT[d,sha]=result
    return result


def tool_hold(w,d,t,was,rev='origin/main'):
    if not t:
        return bool(was) or os.path.isdir(os.path.join(d,'.git'))
    if t==was.get('tree'):
        return False
    if w!='rust' or not was.get('commit'):
        return True
    try:
        old=was['commit']
        before=tools_tree(d,old)
        return (not before or before.split()[1:]!=t.split()[1:] or
                rust_code(d,old)!=rust_code(d,rev))
    except (OSError,RuntimeError,ValueError,subprocess.SubprocessError):
        return True


def tools_held():
    seen=tools_seen()
    return [w for w,d in (('cpp',config.CPP_CLONE),('rust',config.RUST_CLONE))
            if tool_hold(w,d,tools_tree(d),seen.get(w) or {})]


def approved_rust(rev='origin/main'):
    """Bind the exact commit checked to the data used by this picker."""
    sha=_commit(config.RUST_CLONE,rev)
    was=tools_seen().get('rust') or {}
    if not was.get('commit') or tool_hold('rust',config.RUST_CLONE,tools_tree(config.RUST_CLONE,sha),was,sha):
        raise RuntimeError('Rust tools need approval')
    approved=was['commit']
    if tools_tree(config.RUST_CLONE,approved)!=was.get('tree'):
        raise RuntimeError('Rust approval record does not match its commit')
    return approved,sha


def _pin_file(oid):
    if not re.fullmatch('[0-9a-f]{40}',oid):
        raise RuntimeError('Invalid Rust snapshot id')
    return os.path.join(config.STATE,'row-snapshots',oid)


def pinned_bytes(oid):
    with open(_pin_file(oid),'rb') as f:
        return _check_blob(oid,f.read())


def pin_rows(revs=None):
    """Freeze a decoder and function index for one batch. Workers never import from the Rust clone (RUST_CLONE)."""
    if revs is None:
        try:
            revs=approved_rust('HEAD')
        except RuntimeError:
            # A held checkout can coexist with work that is already claimed.
            revs=approved_rust((tools_seen().get('rust') or {}).get('commit') or 'HEAD')
    approved,sha=revs
    index=INDEX_PATH+'functions.csv'
    files={**_tree_files(config.RUST_CLONE,approved,RUST_RUNS[1]),**_tree_files(config.RUST_CLONE,sha,index)}
    if set(files)!={RUST_RUNS[1],index}:
        raise RuntimeError('Missing Rust decoder or function index')
    for path,oid in files.items():
        dest=_pin_file(oid)
        if os.path.exists(dest):
            pinned_bytes(oid)
            continue
        raw=_check_blob(oid,_git_bytes(config.RUST_CLONE,'cat-file','blob',oid))
        directory=os.path.dirname(dest)
        os.makedirs(directory,exist_ok=True)
        fd,tmp=tempfile.mkstemp(dir=directory)
        try:
            with os.fdopen(fd,'wb') as f:
                f.write(raw)
            os.replace(tmp,dest)
        finally:
            if os.path.exists(tmp):
                os.remove(tmp)
    return [files[RUST_RUNS[1]],files[index]]


def batch_index(pin):
    return io.StringIO(pinned_bytes(pin[1]).decode('utf-8-sig'),newline='')


@contextlib.contextmanager
def rust_stage():
    """Private execution tree. Only code from the actual approved commit and three
    current CSV inputs are materialized. Git still needs the clone for behind_main."""
    revs=approved_rust()
    approved,sha=revs
    files=_tree_files(config.RUST_CLONE,approved,'tools')
    inputs=_tree_files(config.RUST_CLONE,sha,*(INDEX_PATH+n+'.csv' for n in ('functions','attempts','issues')))
    if not set(RUST_RUNS)<=files.keys() or INDEX_PATH+'functions.csv' not in inputs:
        raise RuntimeError('Approved picker snapshot is incomplete')
    with tempfile.TemporaryDirectory(prefix='fleet-picker-') as directory:
        root=directory.replace('\\','/')
        for path,raw in _blobs(config.RUST_CLONE,{**files,**inputs}):
            dest=os.path.join(root,path)
            os.makedirs(os.path.dirname(dest),exist_ok=True)
            with open(dest,'xb') as f:
                f.write(raw)
        env=dict(pinning.tool_env(),GIT_DIR=os.path.join(config.RUST_CLONE,'.git'),GIT_WORK_TREE=root)
        env.pop('GTA4_INDEX_CACHE',None)
        yield root,env,revs


def tools_record(trees=None):
    """Records each repo's tools/ on main as one the fleet may run. With trees ({'cpp'|'rust': id}, what this PC's own
    settings page showed and you OK'd there): those, if still the same. Without (Set up repos, Start fleet, which the map
    can press too): only a repo with none recorded yet, so neither ever OKs a change."""
    s = tools_seen()
    for w, d in (('cpp', config.CPP_CLONE), ('rust', config.RUST_CLONE)):
        if trees is None and (w in s or not os.path.isdir(os.path.join(d,'.git'))) or trees is not None and w not in trees:
            continue
        commit=_commit(d,'origin/main')
        t=tools_tree(d,commit)
        if not t:
            raise RuntimeError('Cannot verify '+w+' tools')
        if trees is not None and trees[w] != t:
            raise ValueError("the %s repo's tools/ changed again since this page showed it: look again" % ('C++' if w == 'cpp' else 'Rust'))
        if trees is not None and t.endswith(' never'):
            raise ValueError("the C++ repo's matches.csv has rows no OK can pass: the team has to fix them first")
        if trees is None:   # odd matches.csv flags are never OK'd for you, even the first time
            t = t.split(' odd-')[0]
        s[w] = {'commit': commit, 'tree': t, 'at': int(time.time())}
    config.write(TOOLS_SEEN, s)
