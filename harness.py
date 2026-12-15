"""Matching harness: a model writes the C++ for one function; this script compiles it with tools/match.py and sends back
only the verdict and the words that differ, for up to --rounds rounds. The model gets no tools and reads no files: the
prompt carries the game's words (gx.py, call targets named) and up to two relevant matched sources. Functions run in
parallel (--jobs), and each conversation stays a few short turns, so it costs a few thousand tokens, not millions.

  python -I harness.py --rows <tsv> --worker <worker from settings> --wt <worktree> [--issue 105] [--rounds 8] [--jobs 3] [--commit] [--seed] [--passes N] [--max-tokens N]
  python -I harness.py --selftest
  python -I test_harness.py   (offline, stub worker configuration)

A poor second pass (<75% aligned) starts with the listing and prior edits, then gets the best source back.
To compare with always showing it, pass --seed-ab or place an empty seed-ab.enabled file in state/ for the fleet.
The done events include seed_trial, seed_eligible, seed_band and seed_arm. Compare eligible rows within bands
by exact share, (runs + seed_probes) per exact and repeated listings. Both arms keep the same budgets.

Rows tsv: n, address, size[, hint]. Everything goes to state/<worker>/harness/: <address>.cpp (best source), <address>.json
(the conversation), results.tsv. Only --commit touches the worktree: each EXACT source is copied to src/, its
matches.csv line inserted in address order, and the row committed alone with the worker's Agent line.
"""
import argparse, ast, concurrent.futures as cf, contextlib, datetime, difflib, glob, hashlib, json, os, posixpath, random, re, shutil, subprocess, sys, tempfile, threading, time, types, urllib.error, urllib.request
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))   # -I leaves this folder off the path
import config
import harness_feedback as hf
import provider
from functools import lru_cache

TOOLS, PY, HERE = config.STATE, config.PY, config.HERE
MAPLE = os.path.dirname(HERE) + '/maple-tools/nearmiss'   # shortcut: this PC's layout (maple-tools beside the fleet
# folder, where Codex saves its near misses); make it a setting if another member keeps theirs elsewhere
BACKENDS = config.workers()   # worker -> its agent's settings, one worker per API key (settings.json, keys.json)
# __pragma and _Pragma are #pragma inside a macro: they could carry include_alias past the #include check below. ## too:
# cl 14 runs a __pragma that J(__pra,gma) pastes together (tried: it read a file named in J(include,_alias) into the errors)
BANNED = re.compile(r'__asm|__declspec\s*\(\s*naked|__emit\s*\(|__gregister_(get|set)|#\s*pragma\s+optimize|__pragma|_Pragma|##')
TRI = dict(zip('=/\'()!<>-', '#\\^[]|{}~'))   # ??= is #, ??/ is a backslash, ...: cl 14 undoes them before anything else
# Spellings cl reads as other characters, which no check here would see as them: a universal character name (cl reads
# #\u0069nclude as #include and __\u0070ragma as __pragma), a trigraph (??= is #) and %: (#). The game's code uses none.
ODD = re.compile(r"\\[uU][0-9A-Fa-f]|\?\?[=/'()!<>-]|%:")
# The only directives a source may have, each a # at the start of its line with the word right after it (as cl reads the
# line: joined, comments gone): no # include, #/**/include, /**/#include, #import, #using, #line or any other
DIRECTIVE = re.compile(r'#(?:define|undef|if|ifdef|ifndef|else|elif|endif|include|pragma|error)\b')
CMT = re.compile(r'"(?:\\.|[^"\\\n])*"|\'(?:\\.|[^\'\\\n])*\'|//[^\n]*|/\*.*?\*/', re.S)   # a string, character or comment


def spliced(src):
    """src as cl reads it before anything else: CR LF as LF, trigraphs undone, then each backslash-newline joined. Every
    check of a source runs on this, so a word split by a line splice (__pra\\<newline>gma) is still that word."""
    s = re.sub(r"\?\?([=/'()!<>-])", lambda m: TRI[m.group(1)], src.replace('\r\n', '\n'))
    return re.sub(r'\\[ \t]*\n', '', s)


def uncomment(s):
    """s with every comment gone (a block comment as a space, as cl reads it); strings and characters stay as they are."""
    return CMT.sub(lambda m: m.group(0) if m.group(0)[0] in '"\'' else ' ' * m.group(0).startswith('/*'), s)


def odd(src):
    """Whether src has an ODD spelling, as written or once its lines are joined (\\ then a newline, then u0069)."""
    return bool(ODD.search(src) or ODD.search(spliced(src)))


def code(s):
    """s (spliced) with each comment a space and each string and character blanked: what's left is what cl reads as code."""
    return CMT.sub(lambda m: m.group(0)[0] * 2 if m.group(0)[0] in '"\'' else ' ', s)


def banned(src):
    """A BANNED word in src as cl reads it, with its comments (__pragma anywhere) or without them (__declspec/**/(naked));
    an ODD spelling; or a NUL, which cl would take for UTF-16 (plain)."""
    s = spliced(src)
    return '\0' in src or odd(src) or bool(BANNED.search(s) or BANNED.search(uncomment(s)))


def plain(raw):
    """raw (a file's bytes) as text when it's UTF-8 with no NUL and no UTF-16 mark, else None. cl reads a file that starts
    FF FE or FE FF, or has NULs where UTF-16 has them, as UTF-16: an #include written so is one to cl, while every check
    here, reading UTF-8, would see none. Every source the fleet compiles or commits, and each repo file one includes, is
    held to this. (A UTF-16 mark never decodes: FF and FE are never in UTF-8.)"""
    if b'\0' in raw:
        return None
    try:
        return raw.decode('utf-8-sig')   # review 12 LOW: a UTF-8 BOM is dropped, as cl does; '\ufeff#include' failed every check
    except UnicodeDecodeError:
        return None


# The C++ repo's own rule (tools/match.py since 12-15, its README's "Write the function in C++"): a source with a decompiler's
# names, any #pragma or inline asm is refused before it is compiled, but for the rows matched before the rule (its lists).
# The fleet applies the same rule to every compile (compile_bytes), so such a row never counts as EXACT here and never goes
# out in a PR the team's checker then holds. The rules and lists are read as data from the match.py of the tools/ this PC
# OK'd (tools_seen): parsed, never run, so no repo code runs that didn't before, and they change only with an OK. match.py's
# refused() itself is copied (team_refused): its rules change, the way it applies them hasn't.
TEAM_FIX = ("Name each thing for what it is (Sub_<address>, g_<address>, field_<offset>, or what it holds), never with a decompiler's "
            "name (param_1, local_50, uVar3, iStack_10, FUN_<address>, DAT_<address>); write no #pragma of any kind and no inline "
            "asm (__asm, __emit, __gregister_get/set).")
TEAM_BAD = set()   # tools/ trees whose match.py rules could not be read (said once each)


def rules_of(text):
    """match.py's RULES ((label, regex, the rows it lets pass) each) from its text. Its top-level constants are evaluated
    as data only: strings, numbers, tuples, %, names set above them, re.compile, re's flags and
    {int(a, 16) for a in '...'.split()}. () for a match.py from before the rule; ValueError for RULES in another shape."""
    env, body = {}, ast.parse(text).body

    def val(n):
        if isinstance(n, ast.Constant) and type(n.value) in (str, int):
            return n.value
        if isinstance(n, ast.Name):
            return env[n.id]
        if isinstance(n, ast.Tuple):
            return tuple(map(val, n.elts))
        if isinstance(n, ast.BinOp) and isinstance(n.op, ast.Mod) and isinstance(left := val(n.left), str):
            return left % val(n.right)
        if isinstance(n, ast.Attribute) and ast.unparse(n.value) == 're' and isinstance(getattr(re, n.attr, None), re.RegexFlag):
            return getattr(re, n.attr)
        if isinstance(n, ast.Call) and ast.unparse(n.func) == 're.compile' and not n.keywords:
            return re.compile(*map(val, n.args))
        if isinstance(n, ast.SetComp) and len(n.generators) == 1 and not n.generators[0].ifs:
            g = n.generators[0]
            if (ast.unparse(n.elt) == 'int(%s, 16)' % ast.unparse(g.target) and isinstance(g.iter, ast.Call) and not g.iter.args
                    and ast.unparse(g.iter.func).endswith('.split') and isinstance(g.iter.func.value, ast.Constant)
                    and isinstance(g.iter.func.value.value, str)):
                return frozenset(int(a, 16) for a in g.iter.func.value.value.split())
        raise ValueError('cannot read %s' % ast.unparse(n)[:60])
    for st in body:
        if isinstance(st, ast.Assign) and len(st.targets) == 1 and isinstance(st.targets[0], ast.Name):
            try:
                env[st.targets[0].id] = val(st.value)
            except (ValueError, KeyError, TypeError, re.error):
                env.pop(st.targets[0].id, None)   # (HERE = os.path..., and the like: never needed)
    if 'RULES' not in env:
        if any(isinstance(st, ast.Assign) and 'RULES' in map(ast.unparse, st.targets) for st in body):
            raise ValueError('its RULES are not plain data')
        return ()
    rules = env['RULES']
    if not (isinstance(rules, tuple) and rules and all(isinstance(r, tuple) and len(r) == 3 and isinstance(r[0], str) and
                                                       isinstance(r[1], re.Pattern) and isinstance(r[2], frozenset) for r in rules)):
        raise ValueError('its RULES are not (label, regex, rows) each')
    return rules


@lru_cache(maxsize=4)
def _team_rules(wt, tree):
    r = subprocess.run([config.exe('git'), '-C', wt, 'cat-file', 'blob', tree + ':match.py'], capture_output=True, timeout=60,
                       creationflags=config.NOWIN)
    if r.returncode:
        raise ValueError('git could not read it: %s' % r.stderr.decode('utf-8', 'replace').strip()[:100])
    return rules_of(r.stdout.decode('utf-8'))


def team_rules(wt):
    """rules_of() the match.py in the C++ repo's tools/ as OK'd on this PC (its tree in tools_seen), read from wt's git
    objects; () with none OK'd or one that can't be read (said once: then only match.py's own runs refuse such a source)."""
    tree = ((config.tools_seen().get('cpp') or {}).get('tree') or '').split()[:1]
    try:
        return _team_rules(wt, tree[0]) if tree else ()
    except (OSError, SyntaxError, ValueError, UnicodeDecodeError, re.error, subprocess.SubprocessError) as e:
        if tree[0] not in TEAM_BAD:
            TEAM_BAD.add(tree[0])
            print("the C++ repo's tools/match.py source rules could not be read (%s): only its own runs refuse such a source" % e,
                  flush=True)
        return ()


def team_refused(wt, src, addr):
    """What in src, the source of the row at addr, the C++ repo's match.py refuses before compiling it, in its words
    ('decompiler name local_58 (line 12); #pragma intrinsic(x) (line 3)'), or ''. Its refused(), on team_rules(wt)."""
    rules = team_rules(wt)
    if not rules:
        return ''
    a = int(addr, 16) if re.fullmatch(r'[0-9A-Fa-f]{8}', addr) else -1
    text = src.replace('\r\n', '\n').replace('\r', '\n')   # (match.py reads the file with universal newlines)
    code = re.sub(r'//[^\n]*|/\*.*?\*/|"(?:\\.|[^"\\\n])*"|\'(?:\\.|[^\'\\\n])*\'',
                  lambda m: re.sub(r'[^\n]', ' ', m.group()), text, flags=re.S)
    why = {}
    for rule, pat, old in rules:
        for m in pat.finditer(code) if a not in old else ():
            seen = text[m.start():m.start() + len(m.group().rstrip())].strip()   # as written, without a trailing comment
            why.setdefault(rule + seen, code.count('\n', 0, m.start()) + 1)
    return '; '.join('%s (line %d)' % kv for kv in why.items())
# The AI apps run with no tools that reach this PC, and none of the user's own instructions, hooks, plugins or MCP servers:
# each run gets throwaway config folders (cli_cmd). Codex with these features off; OpenCode with these permissions denied
# and read allowed only inside its own empty work folder (OpenCode 1.19 hangs if read is denied outright).
CODEX_OFF = ('shell_tool', 'unified_exec', 'code_mode_host', 'apps', 'plugins', 'browser_use', 'browser_use_external', 'computer_use',
             'image_generation', 'view_image', 'in_app_browser', 'multi_agent', 'hooks', 'goals', 'tool_suggest', 'sleep_tool', 'memories',
             'skill_mcp_dependency_install')
OPENCODE_DENY = ('bash', 'edit', 'glob', 'grep', 'list', 'webfetch', 'websearch', 'task', 'external_directory', 'todowrite', 'lsp', 'skill',
                 'question', 'doom_loop')
# The Antigravity CLI has no switch for no tools, so each kind of action they ask leave for is denied by name (a deny goes over
# every other rule, for its subagents too; tried on 1.5.30: files, commands, web pages and MCP all refused). Its web search
# asks no leave: it sees the prompt alone
AGY_SETTINGS = json.dumps({'toolPermission': 'strict', 'allowNonWorkspaceAccess': False, 'permissions': {'deny': [
    x + '(*)' for x in ('command', 'read_file', 'write_file', 'read_url', 'execute_url', 'mcp')]}})
CODEX_FEATURES = {}   # `codex features list` with CODEX_OFF, read once: code_mode_host must be off


def opencode_permission(work):
    """Every OpenCode tool denied; read allowed only inside the run's own empty work folder."""
    return json.dumps(dict({k: 'deny' for k in OPENCODE_DENY}, read={'*': 'deny', work.replace('\\', '/') + '/*': 'allow'}))


# Codex's own config in that home (--strict-config: a field this Codex doesn't know stops it). Its project is its empty work
# folder alone, so it reads no AGENTS.md and no .agents/skills from a folder above that has a .git (tried: it did, review
# 11's question), and no skill is offered: not the user's own (~/.agents/skills, read whatever HOME says) nor its bundled ones
CODEX_CFG = ('project_root_markers = []\nproject_doc_max_bytes = 0\n[skills]\ninclude_instructions = false\n'
             '[skills.bundled]\nenabled = false\n')


def codex_home():
    """A throwaway CODEX_HOME holding only the sign-in (auth.json, linked) and CODEX_CFG, so no AGENTS.md, config, hooks,
    plugins or skills of the user's load. Returns (real home, throwaway home, the sign-in as it was)."""
    real, home = os.environ.get('CODEX_HOME') or os.path.expanduser('~/.codex'), tempfile.mkdtemp(prefix='lsc4-cx-')
    open(home + '/config.toml', 'w', encoding='utf-8').write(CODEX_CFG)
    before = b''
    if os.path.exists(real + '/auth.json'):
        before = open(real + '/auth.json', 'rb').read()
        try:
            os.link(real + '/auth.json', home + '/auth.json')
        except OSError:
            shutil.copyfile(real + '/auth.json', home + '/auth.json')
    return real, home, before


def codex_home_done(real, home, before):
    """Codex may renew its sign-in while it runs: a renewed auth.json goes back to the real home (unless that changed meanwhile)."""
    a, b = home + '/auth.json', real + '/auth.json'
    try:
        if before and os.path.exists(a) and not os.path.samefile(a, b):
            new = open(a, 'rb').read()
            if new != before and open(b, 'rb').read() == before:
                shutil.copyfile(a, b)
    finally:
        shutil.rmtree(home, ignore_errors=True)


def own_home(home):
    """The environment that gives a CLI a home, data and temp folders of its own in `home`, so none of the user's settings,
    rules, plugins, MCP servers or conversations load, and what it writes goes with the folder."""
    u = os.path.join(home, 'profile')
    os.makedirs(os.path.join(u, 'tmp'), exist_ok=True)
    return dict(USERPROFILE=u, HOME=u, APPDATA=os.path.join(u, 'AppData', 'Roaming'), LOCALAPPDATA=os.path.join(u, 'AppData', 'Local'),
                XDG_DATA_HOME=os.path.join(u, 'data'), XDG_CACHE_HOME=os.path.join(u, 'cache'), XDG_STATE_HOME=os.path.join(u, 'state'),
                TMP=os.path.join(u, 'tmp'), TEMP=os.path.join(u, 'tmp'))


def agy_env(home):
    return dict(os.environ, **own_home(home), AGY_CLI_DISABLE_AUTO_UPDATE='1')   # (its sign-in is in Windows' own credential store)


def cli_cmd(b, work, home):
    """(argv, stdin prefix, env) for one CLI run in the empty folder `work`, with its config in the throwaway folder `home`."""
    if b['connect'] == 'agy-cli':
        return ([config.exe('agy'), '--disable-slash-commands', '--sandbox', '--settings', AGY_SETTINGS, '--output-format', 'json',
                 *(['--model=' + b['api_model']] if b['api_model'] else [])],
                'Answer in text only. Do not use any tools or subagents, search the web, run commands, or read or write files.\n\n', agy_env(home))
    if b['connect'] == 'opencode-cli':
        # OpenCode serves its free models only to its stock agent, which has tools: denied, and its config is an empty folder
        # (each model goes as --model=VALUE: one that starts with '-' is a value, never a switch such as --share). Its home,
        # data, cache, state and temp folders are throwaway ones too: it reads ~/.opencode as config, opencode.json merged
        # in and plugin/*.js run as code, and other accounts may write there. --pure: no plugin, so none is installed
        return ([config.exe('opencode'), 'run', '--pure', '--format', 'json', '--model=' + (b['api_model'] or 'opencode/muse-ember-1.1-free')],
                'Answer in text only. Do not use any tools, run commands, or read or write files.\n\n',
                dict(os.environ, OPENCODE_PERMISSION=opencode_permission(work), OPENCODE_DISABLE_PROJECT_CONFIG='1', OPENCODE_DISABLE_CLAUDE_CODE='1',
                     OPENCODE_DISABLE_AUTOUPDATE='1',   # (it runs from its copy: config.copy_in, which an update would change)
                     XDG_CONFIG_HOME=home, OPENCODE_CONFIG_DIR=home + '/opencode', **own_home(home)))
    if b['connect'] == 'claude-cli':   # --safe-mode: no CLAUDE.md, skills, plugins, hooks, MCP servers or custom agents
        return ([config.exe('claude'), '-p', '--safe-mode', '--setting-sources', '', '--output-format', 'json', '--tools', '',
                 '--no-session-persistence', '--strict-mcp-config', '--system-prompt', 'You write the next assistant reply of the conversation you are given.',
                 *(['--model=' + b['api_model']] if b['api_model'] else [])], '', dict(os.environ, DISABLE_AUTOUPDATER='1'))
    return ([config.exe('codex'), 'exec', '--skip-git-repo-check', '--ephemeral', '--strict-config', '--ignore-rules',
             '-s', 'read-only', *[x for f in CODEX_OFF for x in ('--disable', f)], '-C', work,
             *(['-c', 'model_reasoning_effort="%s"' % {'max': 'xhigh'}.get(b['effort'], b['effort'])] if b.get('effort') else []),
             '--json', '-o', work + '/reply.txt', *(['--model=' + b['api_model']] if b['api_model'] else []), '-'], '', dict(os.environ, CODEX_HOME=home))


def codex_check(env):
    """Codex starts only if its code-mode host is off with these flags (`codex features list`)."""
    if not CODEX_FEATURES:
        r = subprocess.run([config.exe('codex'), *[x for f in CODEX_OFF for x in ('--disable', f)], 'features', 'list'],
                           capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=120, creationflags=config.NOWIN, env=env)
        CODEX_FEATURES.update({l.split()[0]: l.split()[-1] for l in r.stdout.splitlines() if len(l.split()) >= 3})
    if CODEX_FEATURES.get('code_mode_host') != 'false':
        raise RuntimeError('codex: its code-mode host is not off (codex features list), so it could run code here: not started')


# A model's #include is one of what the C++ repo's own sources use: an XDK header by bare name in <>, "common.h",
# another source by its address ("8221CA08.cpp"), or a shared struct's header in src/structs/ (STRUCTS.md, 12-13:
# "structs/rage/phCollider.h"; a header there has "phCollider.h" and "../../common.h", from its own folder). Plain
# folder and file names, / between them, .. only at the start; where each leads is repo_reach's to check. Nothing else:
# no other path, and nothing else that reads a file (#import, include_alias); else a made-up "AI" could include
# keys.json and read it back from the compiler's errors. Line splices are joined and comments taken out first; a source
# with an ODD spelling is refused outright.
INCLUDE = re.compile(r'#include[ \t]*(?:<([A-Za-z_]\w*(?:\.h)?)>|"((?:\.\./)*(?:[A-Za-z_][A-Za-z0-9_]*/)*'
                     r'(?:[0-9A-Fa-f]{8}\.cpp|[A-Za-z0-9_]+\.h))")[ \t]*(?://.*)?')
TOP = re.compile(r'common\.h|[0-9A-Fa-f]{8}\.(?:cpp|h)')   # a quoted name that may lead to a file at src/'s top


def includes_ok(src):
    """Whether src, as cl reads it, has no ODD spelling, include_alias, lone CR or NUL; every line with a # outside a
    string or comment starts with a DIRECTIVE; and each line where include or import follows a # or a comment's end is
    one of INCLUDE (#define I 1 /*<newline>*/ include ..., refused as well; so every #include line is checked here)."""
    if odd(src):
        return False
    s = spliced(src)
    if '\r' in s or '\0' in s or re.search(r'\binclude_alias\b', s):   # (a lone CR: a line end some compilers see and some
        return False   # don't; a NUL: see plain)
    for c in code(s).split('\n'):
        if '#' in c and not DIRECTIVE.match(c):
            return False
    for line in s.split('\n'):
        for w in re.finditer(r'\b(include|import)\b', line):   # a directive only after a # or a comment that ends here
            if '#' in line[:w.start()] or '*/' in line[:w.start()]:
                if w.group(1) != 'include' or not INCLUDE.fullmatch(line):
                    return False
    return True


def cap(size):  # MODEL-TIERS.md compile-run caps per function: tiers 1-2 / 3 / 4
    return 10 if size <= 100 else 12 if size <= 200 else 15
SUMMARY = re.compile(r'(\d+)/(\d+) equal, mine (\d+), theirs (\d+)')
CLERR = re.compile(r'\b(?:fatal )?error [A-Z]\d{4}\b')   # how cl names each error it stops on
O1_FROM = 0x82A00000   # the automatic /O1 second compile: 48 of 253 matches from here on came at /O1, 4 of 1,705 below
EXTRA = 5              # rounds a conversation may run past its budget while its best keeps rising


def more(hist, extra):
    """Whether a conversation whose budget is spent gets one more round. hist: its best score after each compile.
    The first extra round needs the best to have risen over the last 3 compiles; each later one, the last compile."""
    if extra >= EXTRA:
        return False
    if extra == 0:
        return len(hist) >= 4 and hist[-1] > hist[-4]
    return len(hist) >= 2 and hist[-1] > hist[-2]

RULES = """You write C++ that the Xbox 360 XDK compiler (cl 14.00, PowerPC) turns into exactly the game's machine code
for one function. Reply with exactly one ```cpp block holding the whole source file, then two lines:
symbol: <the function's name as defined in the file; for one cl generates itself, its decorated name: ??_9C, ??_GC>
flags: /O2        (or /O1)

Rules:
- Start the file with one comment line: // 0x<ADDRESS>: <what the function does, in plain words>
- Declare everything it uses (structs, externs, called functions) in the file. Calls and global addresses are
  relocated, so their names don't matter, only the instruction shapes. Name unknown things neutrally (Sub_<address>,
  g_<address>, field_<offset>). Game strings are `extern const char name[];`.
- Pure C++ only: never write __asm, __declspec(naked), __emit(...), __gregister_get/__gregister_set,
  #pragma optimize, __pragma or ## (token pasting). Other named XDK intrinsics from <ppcintrinsics.h> (__mftb, __fsel, __lwsync and the like) are fine.
- Write every character plainly: no \\u or \\U escapes, trigraphs (??=) or %:. Each # line starts with # and its directive
  (#include, #define, #if, ...) at the very start of the line.
- No #pragma of any kind, and no decompiler's names (param_1, local_50, uVar3, iStack_10, FUN_/DAT_<address>): the team's
  checker refuses both. No volatile unless the guide below names that idiom.
- Core library code near the end of the image (0x82A0xxxx and up) is often built /O1: where /O2 gives `cmplwi cr6`
  and the game has a record form on cr0 (clrlwi., rlwinm., rotlwi.), use flags: /O1.
- A one-bit test where the game has `rlwinm rX,rY,<k>,31,31` (extract) and yours `rlwinm rX,rY,0,<n>,<n>` (mask):
  write it through an explicit bool, e.g. `(bool)((v >> 26) & 1)`; cl folds every plain test into the mask form.
- Bitfields on this compiler are packed from the top bit down (the first field is the most significant).
- After each compile you get the verdict, then your instructions lined up with the game's: each line names an offset
  and an instruction that is extra in yours, missing from yours, or different (yours | the game's).
  Trace a swapped register from definition to use. Try the single suggested edit first, preserving matched code.
  If a listing repeats, change the source representation. Do not repeat a failed edit.
- Respect the game callee's live arguments. Relocation matching cannot verify which constant you used.
  Use the image bits shown for literal loads, even when a different value would pass the comparison.

The repo's guide, HOW-TO-MATCH.md:
"""


# A symbol: a name as written in C++ (Sub_82A75784, C::Get, C::~C), or MSVC's decorated name for a function cl makes itself and
# C++ can't name: a vcall thunk ??_9C (taking &C::vfN), a scalar deleting destructor ??_GC. match.py takes the first function
# whose name holds it. The team has matched 8 ??_9 and 55 ??_G that way. With only plain names, a reply that gave one was
# turned away as having no symbol line (Muse did on 39 rows up to 12-15; most were the 0x82A75xxx thunks that
# harness_feedback.odd_word now leaves out, whose image words no compile matches).
SYMBOL = r'[A-Za-z_?][\w:~?@$]*'


def parse_reply(text):
    """(source, symbol, flags) from a model reply; source or symbol None when missing."""
    text = re.sub(r'```(?:variant|json)[ \t]*\n.*?```', '', text, flags=re.S)   # search.py's edits of the block
    blocks = re.findall(r'```(?:cpp|c\+\+|c)?[ \t]*\n(.*?)```', text, re.S)
    sym = re.search(r'symbol:\s*`?(%s)`?' % SYMBOL, text)
    fl = re.search(r'flags:\s*`?(%s)`?' % config.FLAGS.pattern, text)
    return (blocks[-1] if blocks else None), (sym.group(1) if sym else None), (fl.group(1) if fl else '/O2')


class Run(str):
    """match.py's output, as the model is shown it, with its verdict (verdict()) beside it."""
    verdict = (0, 0, False)


def verdict(addr, rc, stdout):
    """(equal, total, exact) of one match.py run for addr; total 0 when it did not compile. match.py prints cl's messages
    only when cl fails, and a model's #pragma message, #line or #error can put any text there, a fake summary too: so only
    match.py's exit code says EXACT, and the score counts only from match.py's own last line, which names addr, in a run
    where cl printed no error."""
    last = (stdout.strip().splitlines() or [''])[-1]
    m = re.match(re.escape(addr.upper()) + r' \S+ [^:]*: (\d+)/(\d+) equal, mine (\d+), theirs (\d+), same order \d+% -> (NOT )?EXACT', last)
    if not m or CLERR.search(stdout):
        return 0, 0, False
    eq, _, mine, theirs = map(int, m.groups()[:4])
    return eq, max(mine, theirs), rc == 0 and not m.group(5)


def score(out):
    """(equal, total, exact) of a compile_check run; (0, 0, False) for anything else."""
    return getattr(out, 'verdict', (0, 0, False))


MAX_TOKENS = 24000  # --max-tokens; a reply that spends it all on reasoning comes back empty


REST = {}   # worker -> when its calls may go on after a 429: one wait for all its rows, not a retry storm
RATE, LOG_LOCK = {}, threading.Lock()  # latest x-ratelimit-* response headers per worker; one writer at a time


def log_event(args, what, addr, n='', rnd=0, out='', best=(-1.0,), usage=(0, 0), flags='', **metrics):
    """Append one line to state/<worker>/harness/events.jsonl; portal/server.py reads it live.
    what: start (row begins), compile, empty / format / banned (a reply with nothing compiled), done (row ends),
    error (row abandoned: the model call failed for good)."""
    eq, tot, exact = score(out) if out else (0, 0, False)
    line = json.dumps(dict(t=round(time.time(), 1), worker=args.worker, issue=args.issue, n=n, addr=addr, what=what,
                           round=rnd, eq=eq, tot=tot, best=round(best[0], 4), exact=exact, flags=flags,
                           tok=list(usage), rl=RATE.get(args.worker), **metrics))
    with LOG_LOCK, open('%s/%s/harness/events.jsonl' % (TOOLS, args.worker), 'a', encoding='utf-8') as f:
        f.write(line + '\n')


CALLER = threading.local()   # .addr: the row this thread works on, for log_call


def log_call(worker, what, **more):
    """One line in state/<worker>/harness/calls.jsonl for the portal's Workers page. what: ask (a model call goes out),
    reply, failed (it is tried again, or the row is given up), hold (waiting for the spending limit), line (waiting for a
    call of the same key to end, provider.Pace)."""
    if getattr(CALLER, 'addr', None):
        if 'why' in more:   # an error can quote the key it was sent
            more['why'] = config.scrub(more['why'])[:200]
        line = json.dumps(dict(t=round(time.time(), 1), addr=CALLER.addr, what=what, **more))
        with LOG_LOCK, open('%s/%s/harness/calls.jsonl' % (TOOLS, worker), 'a', encoding='utf-8') as f:
            f.write(line + '\n')


def http_error(code, body):
    """A failed call's error: the body's start, plus `[reset <ms>]` when the body says when a rate limit resets
    (OpenRouter's daily free allowance), so the fleet can rest the worker until then."""
    m = re.search(r'"X-RateLimit-Reset"\s*:\s*"?(\d{10,13})', body)
    return '%s %s%s' % (code, body[:300], ' [reset %s]' % m.group(1) if m else '')


def ask(worker, messages, usage, effort=None, deadline=None):   # deadline (time.time()): no call or retry past it, its row's time is up
    """The worker's reply, its tokens added to usage. effort: this call's reasoning effort, when the agent sets one."""
    b = BACKENDS[worker]
    if b['connect'].endswith('-cli'):
        t0, before = time.time(), list(usage)
        log_call(worker, 'ask')
        try:
            reply = ask_cli(b, messages, usage)
        except Exception as e:
            log_call(worker, 'failed', why=str(e))
            raise
        log_call(worker, 'reply', secs=round(time.time() - t0, 1), tok=[usage[0] - before[0], usage[1] - before[1]])
        return reply

    def say(*a, **k):   # wait_for_budget's one line when it holds a call
        log_call(worker, 'hold')
        print(*a, **k)
    body = {'model': b['api_model'], 'messages': messages}
    if b.get('max_tokens', MAX_TOKENS):   # some providers cap it lower (settings: max_tokens, 0 = don't send)
        body['max_tokens'] = b.get('max_tokens', MAX_TOKENS)
    if b.get('effort'):
        body['reasoning_effort'] = effort or b['effort']
    if b.get('stream'):
        body.update(stream=True, stream_options={'include_usage': True})
    key = b['key'] if b['connect'] == 'direct' else config.proxy_key(worker)   # a LiteLLM proxy holds the real key itself
    pace = provider.pace(b)   # None: the agent has a fixed number of rows
    for attempt in range(4):
        if deadline and time.time() >= deadline:
            raise TimeoutError("the row's time is up")
        while (wait := REST.get(worker, 0) - time.time()) > 0:
            time.sleep(min(wait, 5) + random.random())   # not all at once when it ends
        provider.wait_for_budget(b, say)
        try:
            with pace.call(lambda: log_call(worker, 'line')) if pace else contextlib.nullcontext({}) as out:
                t0 = time.time()
                log_call(worker, 'ask', **({'effort': body['reasoning_effort']} if body.get('reasoning_effort') else {}))
                try:
                    req = urllib.request.Request(b['url'], json.dumps(body).encode(), {'Content-Type': 'application/json',
                                                                                       'Authorization': 'Bearer ' + key})
                    # shortcut: a reply that keeps trickling can still run past the deadline; 12-14's sent nothing for 15 min
                    resp = urllib.request.urlopen(req, timeout=max(5, min(900, deadline - time.time())) if deadline else 900)
                    RATE[worker] = {k.lower(): v for k, v in resp.headers.items() if 'ratelimit' in k.lower()} or None
                    r = provider.read_stream(resp) if b.get('stream') else json.load(resp)
                    u = r.get('usage') or {}
                    out.update(ok=True, tokens=u.get('completion_tokens') or 0)
                except urllib.error.HTTPError as e:
                    if e.code in (408, 429) or e.code >= 500:   # (a bad request or key says nothing about how many calls it takes)
                        after = (e.headers or {}).get('Retry-After') or ''
                        out.update(status=e.code, retry_after=min(int(after), 900) if after.isdigit() else 0)
                    raise
                except Exception:
                    out.update(status=0)
                    raise
            usage[0] += u.get('prompt_tokens', 0); usage[1] += u.get('completion_tokens', 0)
            text = r['choices'][0]['message'].get('content') or ''
            log_call(worker, 'reply', secs=round(time.time() - t0, 1), tok=[u.get('prompt_tokens', 0), u.get('completion_tokens', 0)])
            return text
        except urllib.error.HTTPError as e:
            err = http_error(e.code, e.read().decode('utf-8', 'replace'))
            log_call(worker, 'failed', code=e.code, why=' '.join(re.sub(r'<[^>]*>', ' ', err).split()))
            if e.code in (400, 422) and body.get('reasoning_effort') not in (None, b['effort']):
                body['reasoning_effort'] = b['effort']   # it doesn't know this call's effort: the agent's own
                continue
            if 400 <= e.code < 500 and e.code not in (408, 429):   # a bad request or key: retrying won't help
                break
            if e.code == 429 and pace:   # its line rests for everyone already
                continue
            if e.code == 429:
                after = (e.headers or {}).get('Retry-After') or ''
                REST[worker] = max(REST.get(worker, 0), time.time() + (min(int(after), 900) if after.isdigit() else 20 * (attempt + 1)))
                continue
        except Exception as e:  # rate limits and network hiccups: back off and retry
            err = e
            log_call(worker, 'failed', why='%s: %s' % (type(e).__name__, e))
        time.sleep(20 * (attempt + 1))
    raise RuntimeError('model call failed: %s' % err)


def transcript(messages):
    """The conversation as one prompt, for a CLI that takes a single message."""
    return ('Below is a conversation. Write only the assistant\'s next reply.\n\n' +
            '\n\n'.join('=== %s ===\n%s' % (m['role'].upper(), m['content']) for m in messages) + '\n\n=== ASSISTANT ===\n')


def opencode_reply(out, usage):
    """The reply in opencode run --format json output (one event per line)."""
    text, err = [], ''
    for l in out.splitlines():
        try:
            e = json.loads(l)
        except ValueError:
            continue
        p = e.get('part') or {}
        if e.get('type') == 'text':
            text.append(p.get('text') or '')
        elif e.get('type') == 'step_finish':
            t = p.get('tokens') or {}
            usage[0] += t.get('input', 0) + (t.get('cache') or {}).get('read', 0); usage[1] += t.get('output', 0)
        elif e.get('type') == 'error':
            err = (e.get('error') or {}).get('message') or str(e.get('error'))
    reply = '\n'.join(text)
    if err or not reply.strip():   # e.g. the free daily limit: the fleet pauses this worker and retries later
        raise RuntimeError('opencode: %s' % (err or out)[-300:])
    return reply


def agy_reply(out, err, usage):
    """The reply in the Antigravity CLI's --output-format json answer."""
    try:
        o = json.loads(out[out.index('{'):])
    except ValueError:
        raise RuntimeError('agy: %s' % (out or err)[-300:]) from None
    u = o.get('usage') or {}
    usage[0] += u.get('input_tokens', 0) + u.get('cache_read_tokens', 0); usage[1] += u.get('output_tokens', 0)
    if o.get('status') != 'SUCCESS' or not (o.get('response') or '').strip():
        raise RuntimeError('agy: %s' % (o.get('error') or o.get('response') or err or out)[-300:])
    return o['response']


def quota(b):
    """What's left of a subscription, from its CLI, without a model call: {'five': % of the 5-hour limit, 'week': % of the weekly
    one, 'resets': when the 5-hour one starts over, 'week_resets'} (a limit the plan doesn't have: 100, 0). None for a
    connection that can't say."""
    if b['connect'] == 'agy-cli':
        home = tempfile.mkdtemp(prefix='lsc4-cfg-')
        try:
            r = subprocess.run([config.exe('agy'), 'usage'], stdin=subprocess.DEVNULL, cwd=home, capture_output=True, text=True, encoding='utf-8',
                               errors='replace', timeout=120, creationflags=config.NOWIN, env=agy_env(home))
        finally:
            shutil.rmtree(home, ignore_errors=True)
        return agy_quota(r.stdout, b['api_model'])
    if b['connect'] == 'codex-cli':
        real, home, before = codex_home()
        try:
            return codex_quota(home)
        finally:
            codex_home_done(real, home, before)
    return None


def agy_quota(out, model):
    """quota() from `agy usage`: lines of group, limit, % left and reset time, by tabs; Gemini's models have limits of their own."""
    group = 'Gemini Models' if model.startswith('gemini') or not model else 'Claude and GPT models'
    got = {c[1].strip(): c[2:] for c in (l.split('\t') for l in out.splitlines()) if len(c) >= 3 and c[0].strip() == group}
    def one(name):
        c = got[name]
        at = c[1].strip() if len(c) > 1 else ''
        return float(c[0].strip().rstrip('%')), datetime.datetime.fromisoformat(at.replace('Z', '+00:00')).timestamp() if at else 0
    try:
        (five, resets), (week, wr) = one('Five Hour Limit Remaining'), one('Weekly Limit Remaining')
    except (KeyError, ValueError, IndexError):
        raise RuntimeError('agy usage: no limits in its answer') from None
    return dict(five=five, week=week, resets=resets, week_resets=wr)


def codex_quota(home):
    """quota() from `codex app-server` (JSON-RPC account/rateLimits/read)."""
    p = subprocess.Popen([config.exe('codex'), 'app-server'], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
                         encoding='utf-8', cwd=home, env=dict(os.environ, CODEX_HOME=home), creationflags=config.NOWIN)
    timer = threading.Timer(60, p.kill)
    timer.start()
    try:
        for o in ({'id': 1, 'method': 'initialize', 'params': {'clientInfo': {'name': 'lsc4-fleet', 'version': '1'}}},
                  {'method': 'initialized'}, {'id': 2, 'method': 'account/rateLimits/read'}):
            p.stdin.write(json.dumps(dict(o, jsonrpc='2.0')) + '\n')
        p.stdin.flush()
        for line in p.stdout:
            o = json.loads(line)
            if o.get('id') == 2:
                return codex_windows((o.get('result') or {}).get('rateLimits') or {})
        raise RuntimeError('codex app-server gave no answer')
    finally:
        timer.cancel()
        p.kill()
        p.wait()


def codex_windows(rl):
    """Codex's limits as quota gives them: a window of up to a day is the short one, a longer one the week's, and one that
    doesn't say its length counts as both. The fuller one counts when two are of a kind."""
    w = [x for x in (rl.get('primary'), rl.get('secondary')) if x]
    if not w:
        raise RuntimeError('codex app-server: no limits in its answer')
    used = lambda x: x.get('usedPercent') or 0
    five, week = (max([x for x in w if not x.get('windowDurationMins') or (x['windowDurationMins'] <= 1440) == day], key=used, default={}) for day in (True, False))
    return dict(five=100 - (five.get('usedPercent') or 0), week=100 - (week.get('usedPercent') or 0), resets=five.get('resetsAt') or 0,
                week_resets=week.get('resetsAt') or 0)


def ask_cli(b, messages, usage):
    """One reply from your Claude, ChatGPT or Google AI subscription, or OpenCode's free models, through its CLI, run in an empty folder."""
    tmp = tempfile.mkdtemp(prefix='lsc4-')
    real, home, before = codex_home() if b['connect'] == 'codex-cli' else (None, tempfile.mkdtemp(prefix='lsc4-cfg-'), b'')
    try:
        cmd, pre, env = cli_cmd(b, tmp, home)
        run = lambda: subprocess.run(cmd, input=pre + transcript(messages), cwd=tmp, capture_output=True, text=True,
                                     encoding='utf-8', errors='replace', timeout=1800, creationflags=config.NOWIN, env=env)
        if b['connect'] == 'opencode-cli':
            r = run()
            return opencode_reply(r.stdout + r.stderr[-300:] * (not r.stdout.strip()), usage)
        if b['connect'] == 'agy-cli':
            r = run()
            return agy_reply(r.stdout, r.stderr, usage)
        if b['connect'] == 'claude-cli':
            r = run()
            o = json.loads(r.stdout or '{}')
            if r.returncode or o.get('is_error') or 'result' not in o:
                raise RuntimeError('claude: %s' % (o.get('result') or r.stderr or r.stdout)[-300:])
            u = o.get('usage') or {}
            usage[0] += u.get('input_tokens', 0) + u.get('cache_read_input_tokens', 0) + u.get('cache_creation_input_tokens', 0)
            usage[1] += u.get('output_tokens', 0)
            return o['result']
        codex_check(env)
        r = run()
        for l in r.stdout.splitlines():   # JSONL events; the turn's usage comes on turn.completed
            try:
                u = json.loads(l).get('usage') or {}
            except (ValueError, AttributeError):
                continue
            usage[0] += u.get('input_tokens', 0); usage[1] += u.get('output_tokens', 0)
        if r.returncode or not os.path.exists(tmp + '/reply.txt'):
            raise RuntimeError('codex: %s' % (r.stderr or r.stdout)[-300:])
        return open(tmp + '/reply.txt', encoding='utf-8', errors='replace').read()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
        if real:
            codex_home_done(real, home, before)
        else:
            shutil.rmtree(home, ignore_errors=True)


PASTES = {'0bcfab69eb12247a20eeb8c1317724707497b3672eec6f326808f07affc5b4d0'}   # main's 823491E8.cpp: #define VF(n) virtual void vf##n();


def pastes_ok(s):
    """Whether each line of s (spliced) that has ## is one of PASTES, by its hash: main's one known line, which pastes
    onto vf and so can't make __pragma or _Pragma (the only words a macro could make that carry include_alias). Any other
    ## is refused: which names a #define's parameters are, through comments, $ in names and the rest, is cl's to read."""
    return all(hashlib.sha256(l.encode('utf-8')).hexdigest() in PASTES for l in s.split('\n') if '##' in l)


def repo_reach(wt, src, name='this file', seen=None, files=None, own=False, dirs=('',)):
    """The first of src and the C++ repo's own files it includes (and they in turn) that could read a file from outside
    the repo and the XDK into the compiler's output, which goes back to the AI; '' when none. They're held to a model's
    own rule (includes_ok: INCLUDE's names and paths only, no include_alias), and no __pragma, _Pragma or ##, which can
    carry include_alias. files gets each src/ file it checked, its path in src/ -> its bytes as read: all of the repo a
    compile may see (compile_bytes). With own (a row's own file, as match.py compiles it in place), main's known ## line
    is allowed (pastes_ok). dirs: the folders of src/ where cl looks for src's quoted #includes, in its order: src's own,
    then that of each file that included it (an #include in src/structs/rage/x.h is read from there first).
    A quoted name other than TOP's, or a path, must lead to a file in src/structs/ (or, with .., to one of TOP's at
    src/'s top): a shared struct's header (STRUCTS.md). One with .. must lead from src's own folder to a file that's
    there: else cl would look for it from the includers' folders next, and from src/'s top that's outside src/."""
    seen, files = set() if seen is None else seen, {} if files is None else files
    s = spliced(src)
    if not includes_ok(src) or re.search(r'__pragma|_Pragma' + '|##' * (not own), s) or own and not pastes_ok(s):   # ##: a macro of the repo's could paste __pragma together
        return name
    for line in s.split('\n'):
        m = INCLUDE.fullmatch(line)
        if not m:
            continue
        inc = m.group(1) or m.group(2)
        if m.group(1):   # <name> (checked even when the XDK has one by that name: from a file in src/, cl looks there first)
            ways = [inc]
        elif '..' in inc.split('/'):   # from src's own folder only (one that leaves src/ or names no file is refused below)
            ways = [posixpath.normpath(posixpath.join(dirs[0], inc))]
        else:
            ways = [posixpath.normpath(posixpath.join(d, inc)) for d in dirs]
        rel = next((w for w in ways if os.path.lexists(wt + '/src/' + w)), None)
        if rel is None:
            if m.group(1) or TOP.fullmatch(inc):   # not the repo's: the XDK's, or none (cl says so)
                continue
            return name   # a path or a struct's name that names no file of src/structs/
        if m.group(2) and not (rel.lower().startswith('structs/') or TOP.fullmatch(rel)):
            return name   # a path to anywhere else in src/
        if rel.lower() in seen:
            continue
        seen.add(rel.lower())
        if os.path.islink(wt + '/src/' + rel) or not real(wt, 'src/' + rel):   # a link git made, or a junction on the way
            return 'src/' + rel
        if os.path.isfile(wt + '/src/' + rel):
            files[rel] = open(wt + '/src/' + rel, 'rb').read()
            if (text := plain(files[rel])) is None:   # UTF-16 to cl: what it includes, no check here would see
                return 'src/' + rel
            if bad := repo_reach(wt, text, 'src/' + rel, seen, files, dirs=tuple(dict.fromkeys((posixpath.dirname(rel),) + dirs))):
                return bad
    return ''


REPO_BAD = "has an #include the fleet doesn't allow (a path outside src/structs, #import or include_alias), __pragma, _Pragma or a ## paste that could make one, or isn't plain UTF-8 text"


def src_ok(wt, rows):
    """'' when every file in the clone's src/ (and in any folder in it) is plain UTF-8 text, no link, inside the clone,
    and could read no file from outside the repo (repo_reach: no path in an #include, no __pragma, _Pragma or ##; a row's
    own file, src/<one of rows>, may have main's known paste: pastes_ok); else the first that isn't. Before match.py
    compiles rows in place (--all, Check setup's test compile): an XDK header can include a name the XDK doesn't ship
    (d3dx9.h's "ObjBase.h", safecrt.h's .inl files), and cl then reads that name from src/, beside the row's file. The
    same checks a model's source and the repo files it includes get before a compile (compile_bytes)."""
    own, seen = {'src/' + r.lower() for r in rows}, set()
    for d, ds, fs in os.walk(wt + '/src'):
        for n in ds + fs:   # (a junction to a folder outside src/, say: refused before it's walked into)
            rel = os.path.relpath(os.path.join(d, n), wt).replace('\\', '/')
            if os.path.islink(os.path.join(d, n)) or not real(wt, rel):
                return rel
        for n in fs:
            p = os.path.join(d, n)
            rel = os.path.relpath(p, wt).replace('\\', '/')
            if not os.path.isfile(p) or (text := plain(open(p, 'rb').read())) is None:
                return rel
            if bad := repo_reach(wt, text, rel, seen, own=rel.lower() in own, dirs=(posixpath.dirname(rel[4:]),)):
                return bad
    return ''


def real(wt, rel):
    """Whether wt/rel, followed through every link and junction, is wt/rel itself: none on its way down from wt (a
    junction in src/ to another folder of the clone included, which neither os.path.islink nor being inside wt shows)."""
    return os.path.normcase(os.path.realpath(wt + '/' + rel)) == os.path.normcase(os.path.join(real_root(wt), *rel.split('/')))


@lru_cache(maxsize=64)
def real_root(wt):
    return os.path.realpath(wt)


def compile_check(wt, path, sym, flags):
    """The file at path (in the clone, or anywhere), compiled by compile_bytes."""
    full = path if os.path.isabs(path) else wt + '/' + path
    if os.path.islink(full):
        return 'error: %s is a link: not compiled\n' % os.path.basename(path)
    return compile_bytes(wt, os.path.basename(full), open(full, 'rb').read(), sym, flags)


def compile_text(wt, src, addr, sym, flags):
    return compile_bytes(wt, addr + '.cpp', src.encode('utf-8'), sym, flags)   # match.py takes the address from the file's name


def compile_bytes(wt, name, raw, sym, flags):
    """raw compiled by match.py as the file name, alone in a fresh folder that's deleted afterwards, beside only the repo
    files it includes, as checked (repo_reach): cl looks in the file's own folder first, and the XDK's headers ask for some
    it doesn't ship (xbcrash.h for <xboxdbg.h>, d3dx9.h for "ObjBase.h"), so with src/ in reach an unchecked file of the
    repo's could put any file into the errors. INCLUDE is the XDK's headers only, and cl runs in that folder."""
    files = {}
    if (text := plain(raw)) is None:
        return 'error: %s is not plain UTF-8 text (a NUL byte, or UTF-16): not compiled\n' % name
    if why := team_refused(wt, text, os.path.splitext(name)[0]):   # as the team's match.py does: never compiled, never EXACT
        return "error: REFUSED by the C++ repo's tools/match.py, not compiled: %s. %s\n" % (why, TEAM_FIX)
    bad = repo_reach(wt, text, files=files)
    if bad:   # not compiled: its errors could quote a file from outside the repo
        return 'error: %s %s: not compiled\n' % (bad, REPO_BAD)
    if why := config.flags_held(wt):   # match.py compiles a listed address with its matches.csv row's flags
        return 'error: not compiled: %s\n' % why
    if why := config.compiler_changed():
        return 'error: not compiled: %s\n' % why
    d = tempfile.mkdtemp(prefix='lsc4-try-')
    try:
        for n, b in files.items():   # (the file itself, if it includes its own name, is what cl finds there)
            if os.path.normcase(n) != os.path.normcase(name):   # in its folders, as in src/ (structs/rage/phCollider.h)
                os.makedirs(os.path.dirname(os.path.join(d, n)), exist_ok=True)
                open(os.path.join(d, n), 'wb').write(b)
        open(os.path.join(d, name), 'wb').write(raw)
        r = config.match(wt, [os.path.join(d, name), sym, *flags.split()], config.COMPILE_SECS, cwd=d)
    finally:
        shutil.rmtree(d, ignore_errors=True)
    out = Run(unroot(unroot(unroot(r.stdout + r.stderr, d, ''), config.pins()['cl'], 'XDK/'), config.xdk(), 'XDK/'))   # (feedback
    # blanks any other path)
    out.verdict = verdict(os.path.splitext(name)[0], r.returncode, r.stdout)
    return out


def unroot(text, root, short):
    """text with the folder root (either slash, any case) and the slash after it as short: cl names each file by its full
    path, and the model needs only "82000010.cpp(4) : error C2065" or "XDK/include/xbox/xtl.h(9)"."""
    if not root:
        return text
    return re.sub('(?i)' + r'[\\/]+'.join(map(re.escape, re.split(r'[\\/]+', root.rstrip('\\/')))) + r'[\\/]*', lambda m: short, text)


ROW = re.compile(r'(\*\*|  ) [0-9a-f]{8}  ')   # match.py's listing: '%s %08x  %-36s | %s', ** where a word differs
TARGET = re.compile(r'-?(0x)?[0-9a-f]+')   # a branch's last operand when it is an address, not a register


def branch_key(t):
    """A branch without its target (ours is relative, the game's absolute, and calls are relocated)."""
    op, _, rest = t.partition(' ')
    ops = [o.strip() for o in rest.split(',') if o.strip()]
    if op[:1] == 'b' and ops and TARGET.fullmatch(ops[-1]):
        ops = ops[:-1]
    return ' '.join([op] + [', '.join(ops)] if ops else [op])


MEM = re.compile(r'(-?(?:0x)?[0-9a-f]+)\((r\d+)\)$')   # a load or store's d(rA)


def global_keys(insns):
    """Each instruction's key for lining up, and whether ours holds the linker's placeholder (0) there. The part of a
    global's address the linker fills in is left out of the key: a lis's value, and the low half on an addi, load or
    store whose base register a lis set. Struct offsets on other registers stay in."""
    keys, hold, hi = [], [], set()
    for t in insns:
        op, _, rest = t.partition(' ')
        ops = [o.strip() for o in rest.split(',') if o.strip()]
        k, ph, m = branch_key(t), False, MEM.match(ops[-1]) if ops else None
        if op == 'lis' and len(ops) == 2:
            k, ph = 'lis ' + ops[0], ops[1] == '0'
        elif op == 'addi' and len(ops) == 3 and ops[1] in hi:
            k, ph = 'addi %s, %s' % (ops[0], ops[1]), ops[2] == '0'
        elif m and len(ops) == 2 and m.group(2) in hi:
            k, ph = '%s %s, (%s)' % (op, ops[0], m.group(2)), m.group(1) == '0'
        keys.append(k)
        hold.append(ph)
        if ops and not op.startswith(('st', 'b', 'cmp', 'mt')):   # its first operand is the register it writes
            if op == 'lis':
                hi.add(ops[0])
            else:
                hi.discard(ops[0])
    return keys, hold


@lru_cache(maxsize=32)
def aligned(out):
    """(instructions that line up, the longer side's count, difference lines) from match.py's listing, lined up by
    instruction rather than by position: one extra instruction near the top is one line, not every word after it.
    Local branch destinations are checked after alignment. A pair match.py marks equal counts
    as equal wherever it lines up."""
    mine, theirs, same, marked = [], [], set(), set()
    base = None
    for l in out.splitlines():
        if ROW.match(l):
            if base is None:
                base = int(l[3:11], 16)
            if l.startswith('**'):
                marked.add(len(mine))
            a, _, b = l[13:].partition(' | ')
            a, b = a.strip(), b.strip()
            if a:
                mine.append(a)
            if b:
                theirs.append(b)
            if l[:2] == '  ' and a and b and a != b and not a.startswith('.long'):
                same.add(a)
    if not theirs:
        return 0, 0, []
    mk, ph = global_keys(mine)
    sm = difflib.SequenceMatcher(None, mk, global_keys(theirs)[0], autojunk=False)
    lines, eq = [], 0
    edits = sm.get_opcodes()
    mapping = {i+k: j+k for op, i, end, j, stop in edits
               for k in range(min(end-i, stop-j))}
    for op, i1, i2, j1, j2 in edits:
        if op == 'equal':   # same key: a real difference only in a part ours doesn't leave to the linker
            for k in range(i2 - i1):
                a, b = mine[i1 + k], theirs[j1 + k]
                i, j = i1 + k, j1 + k
                jump = (hf.branch_difference(a, b, i, j, base, mapping, len(theirs))
                        if a.startswith('b') and (i != j or i in marked) else '')
                if jump:
                    lines.append(jump)
                elif branch_key(a) == branch_key(b) or ph[i] or a in same:
                    eq += 1
                else:
                    lines.append('+0x%X: yours `%s` | the game\'s `%s`' % (4 * (i1 + k), a, b))
            continue
        n = min(i2 - i1, j2 - j1)
        lines += ['+0x%X: yours `%s` | the game\'s `%s`' % (4 * (i1 + k), mine[i1 + k], theirs[j1 + k]) for k in range(n)]
        lines += ['+0x%X: extra in yours: `%s`' % (4 * i, mine[i]) for i in range(i1 + n, i2)]
        lines += ['+0x%X: missing from yours (the game has): `%s`' % (4 * j, theirs[j]) for j in range(j1 + n, j2)]
    if not lines and marked and SUMMARY.search(out) and not score(out)[2]:
        # A masked key or unknown disassembly must never make a failure look perfect.
        for i in sorted(marked):
            if i < min(len(mine), len(theirs)):
                lines.append("+0x%X: yours `%s` | the game's `%s`" % (4*i, mine[i], theirs[i]))
        eq = max(0, eq-len(lines))
    return eq, max(len(mine), len(theirs)), lines


def rank(out):
    """How close a compile is, for keeping the best attempt: 1.0 when EXACT, 0.0 when it did not compile, else mostly
    the aligned share with match.py's positional share as the tie-break (both 0-1, so the portal's percent holds)."""
    eq, tot, exact = score(out)
    if exact or not tot:
        return 1.0 if exact else 0.0
    a, at, _ = aligned(out)
    return min(0.999999, 0.999 * (a / at if at else eq / tot) + 0.001 * eq / tot)


VMX = {}   # a decoder's blob id -> its decode(word), or None when it can't be read


def vmx(word):
    """The VMX128 instruction a word holds (lvx128 v0, r0, r11), read by the Rust repo's vmx128dis.py as the row's batch pinned
    it (gx.py reads the game's words with the same file), or None. capstone, and so match.py, prints these words as .long."""
    pin = getattr(CALLER, 'pin', None)
    if not pin:
        return None
    if pin not in VMX:
        try:
            mod = types.ModuleType('vmx128dis')
            exec(compile(config.pinned_bytes(pin), 'vmx128dis.py', 'exec'), mod.__dict__)
            VMX[pin] = mod.decode
        except Exception:
            VMX[pin] = None
    try:
        return VMX[pin](word) if VMX[pin] else None
    except Exception:
        return None


def decoded(out):
    """out with each .long word that is a VMX128 instruction written as one. In batches 15-38, 135 rows saw such words in
    their feedback, theirs and the game's: 33% matched, against 77% of the rest; the model could not read them."""
    text = re.sub(r'\.long 0x([0-9a-f]{8})\b', lambda m: vmx(int(m[1], 16)) or m[0], out)
    if text == out:
        return out
    r = Run(text)
    r.verdict = score(out)
    return r


def feedback(out, packet_text='', repeated=False):
    """What the model is told of a compile (the only way a compile's output reaches it), with every path on this PC and
    anything shaped like a key blanked: cl quotes file names, and a model can make it print more."""
    out = decoded(out)
    summ = [l for l in out.splitlines() if SUMMARY.search(l)]
    if not score(out)[1] or not summ:  # compile error: cl's own messages
        text = 'It did not compile:\n' + '\n'.join(out.strip().splitlines()[-25:])
    else:
        a, at, diff = aligned(out)
        rows = [l for l in out.splitlines() if ROW.match(l)]
        eq, total, exact = score(out)
        summary = SUMMARY.search(summ[-1])
        marks = hf.positional(rows)
        extra = []
        if not exact and marks and eq >= .7 * total and summary[3] == summary[4]:
            pcs = set(re.findall(r'^([0-9A-F]{8}) loads ', packet_text, re.M))
            tag, hint = hf.symptom(rows, marks, pcs, ', direct callee) ---' in packet_text)
            if tag:
                extra.append(tag + ('. Try: ' + hint if hint and not repeated else ''))
            # Include positional pairs that alignment turns into insert/delete operations.
            pairs = ['+0x%X %s | %s' % (k, u, v) for k, u, v in marks[:8]
                     if not any(('+0x%X:' % k) in l and u in l and v in l for l in diff)]
            if pairs:
                extra.append('By position (yours | game): ' + '; '.join(pairs))
        if not exact:
            extra += hf.moved(diff, ' '.join(extra))
        if not diff and not exact:
            diff = [l for l in rows if l.startswith('**')] or ['No differing words printed. Check size and symbol.']
        more = '\n(%d more not shown)' % (len(diff) - 40) if len(diff) > 40 else ''
        text = '%s\nLined up: %d of %d instructions match. Differences:\n%s%s' % (
            summ[-1], a, at, '\n'.join(diff[:40] + extra), more)
    return config.scrub(config.paths(text))


def packet(wt, n, addr, size, hint, matched, row_pin=None):
    pin_args=['--row-pin',*row_pin] if row_pin else []
    gx = subprocess.run([PY, '-I', HERE + '/gx.py', addr, '--no-ghidra',*pin_args], capture_output=True, text=True,
                        creationflags=config.NOWIN).stdout
    a0, end = int(addr, 16), int(addr, 16) + size
    words = [l for l in gx.splitlines() if re.match(r'[0-9A-F]{8} ', l) and a0 <= int(l[:8], 16) < end]
    if not words:   # without the game's code the model can only guess
        raise RuntimeError('gx.py printed no listing for %s: check the game image and state/rust' % addr)
    try:
        image = open(config.compile_env()['GTA4_IMAGE'], 'rb')
    except (KeyError, OSError):
        image = None
    try:
        calls, notes = hf.image_notes(words, image)
        sib = hf.examples(wt, matched, addr, calls, words, image)
    finally:
        if image:
            image.close()
    literals = '\nImage reads (verify any literal, relocation masks can hide errors):\n' + '\n'.join(notes) if notes else ''
    return ('Function 0x%s, %d bytes (%d instructions)%s.\nThe game\'s words (address, word, instruction, note):\n%s\n'
            '%s\nMatched examples:%s\nName the function Sub_%s unless you know its real name. '
            'Base budget per pass: %d compiles.'
            % (addr, size, size // 4, '; issue name: ' + hint if hint else '', '\n'.join(words), literals, sib, addr, cap(size)))


def work(args, guide, matched, row):
    CALLER.addr = row[1]
    CALLER.pin = (getattr(args, 'row_pin', None) or [None])[0]   # the batch's decoder, for vmx()
    try:
        if BACKENDS.get(args.worker, {}).get('loop') == 'search':   # the agent's `loop` setting: several sources per reply
            import search
            return search.work_row(args, guide, matched, row)
        return work_row(args, guide, matched, row)
    except Exception:
        log_event(args, 'error', row[1], row[0])   # so the portal stops showing the row as running
        raise
    finally:
        CALLER.addr = CALLER.pin = None


def work_row(args, guide, matched, row):
    n, addr, size, hint = row
    d = '%s/%s/harness' % (TOOLS, args.worker)
    done = '%s/%s.exact.json' % (d, addr)
    note = getattr(args, 'note', '')   # the fleet's: a review comment that holds this row in its PR, and its source there
    if os.path.exists(done) and not note:  # matched by an earlier run that was stopped before it committed
        with open(done, encoding='utf-8') as f:
            r = json.load(f)
        if not banned(r['src']) and includes_ok(r['src']) and not team_refused(args.wt, r['src'], addr):
            return r
    usage, t0, limit = [0, 0], time.time(), cap(size)
    seen = {}
    best = seed(args, addr, seen) if args.seed else (-1.0, None, None, None, '')
    start = best[0]
    probes = len(seen.get('src', {}))
    trial = getattr(args, 'seed_ab', False) or os.path.isfile(os.path.join(TOOLS, 'seed-ab.enabled'))
    initial = alignment(best)
    band, arm = hf.experiment(addr, size, initial, trial)
    log_event(args, 'start', addr, n, best=best, out=best[4])
    rnd, total, resets, eligible = 0, 0, 0, False
    # Optional A/B. Set the marker in the deployed copy only when starting a trial.
    flat_trial = (129 <= size <= 256 and start > 0 and os.path.isfile(os.path.join(TOOLS, 'flat-ab.enabled')))
    flat_arm = flat_trial and hf.compact_arm(addr, 'flat-' + band)
    flat_stopped = False
    compact_trial = not flat_trial and os.path.isfile(os.path.join(TOOLS, 'compact-ab.enabled'))
    compact = compact_trial and hf.compact_arm(addr, band)
    replies, pass_replies, skipped = 0, [], ''
    if not score(best[4])[2]:
        first = packet(args.wt, n, addr, size, hint, matched, getattr(args,'row_pin',None))
        skipped = hf.cannot_match(first)   # (no model call: nothing it writes can match)
    for pass_no in range(args.passes):
        if score(best[4])[2] or skipped:
            break
        poor = bool(pass_no and best[1] and alignment(best) < .75)
        eligible |= poor
        reset = poor and arm == 'adaptive'
        resets += int(reset)
        pass_start = best[0]
        packet_text = hf.compact_retry(first) if compact and pass_no else first
        prompt = packet_text + note + hf.history_note(seen)
        if reset:
            prompt += '\nReconstruct from the game listing first. Your earlier best is retained for comparison.'
        else:
            prompt += seed_note(best, packet_text)
        msgs = [{'role': 'system', 'content': RULES + guide}, {'role': 'user', 'content': prompt}]
        runs, empty, hist, extra, rnd = 0, 0, [], 0, 0
        seen.update(hist=hist, pass_no=pass_no+1, previous=None if reset else best[1], pivots=0,
                    packet=packet_text, compact=bool(compact and pass_no), reset=reset)
        while True:
            rnd += 1
            if rnd > args.rounds or runs >= limit:
                if not more(hist, extra):
                    rnd -= 1
                    break
                extra += 1
            left = max(limit-runs, 1)
            remaining = max(args.rounds-rnd+1, 0)
            pivot = reserve(best, hist, seen, remaining, left)
            if pivot and seen['pivots'] == 1 and left == 2:
                left = 1  # keep a compile for the second alternative
            msgs[-1]['content'] += ('\nBase rounds left %d, base compiles left %d (including this attempt).'
                                    % (remaining, max(limit-runs, 0)))
            if extra:
                msgs[-1]['content'] += ' Extension %d/%d.' % (extra, EXTRA)
            if pivot:
                # reserve() chose the retained best. A bad last candidate can be dozens of words away.
                if seen.get('last_output') != best[4] and best[1]:
                    eq, tot, _ = score(best[4])
                    if not any(best[1].strip() in m['content'] for m in msgs):
                        msgs[-1]['content'] += seed_note(best, packet_text)
                    msgs[-1]['content'] += '\nReturn to the %d/%d best (%s) for this edit.' % (eq, tot, best[3])
                msgs[-1]['content'] += '\n' + pivot
            best, exact, used, blank = one_round(args, d, addr, msgs, usage, best, rnd, left, seen)
            runs += used
            empty = empty + 1 if blank else 0
            if exact or empty >= 2:
                break
            # Opt-in trial only. Preserve any improvement and keep all of pass one.
            if flat_arm and pass_no == 1 and rnd == 6 and best[0] <= pass_start and args.rounds > rnd and runs < limit:
                flat_stopped = True
                break
            if reset and rnd == 1:
                msgs[-1]['content'] += seed_note(best, packet_text)
        total += runs
        replies += rnd
        pass_replies.append(rnd)
        with open('%s/%s.json' % (d, addr), 'w', encoding='utf-8') as f:
            json.dump(msgs, f, indent=1)
    eq, tot, exact = score(best[4])
    r = dict(n=n, addr=addr, exact=exact, score='%d/%d' % (eq, tot), rounds=rnd, runs=total, sym=best[2],
             flags=best[3], src=best[1], tokens=usage, secs=int(time.time() - t0), start=round(start, 3),
             replies=replies, pass_replies=pass_replies, compact_trial=compact_trial, compact=compact,
             flat_trial=flat_trial, flat_arm=flat_arm, flat_stopped=flat_stopped,
             seed_probes=probes, seed_band=band, seed_arm=arm, seed_resets=resets,
             seed_trial=trial, seed_eligible=eligible, start_aligned=round(initial, 4),
             cached=seen.get('cached', 0), repeated=sum(v-1 for v in seen.get('lst', {}).values()),
             diff=[l for l in best[4].splitlines() if l.startswith('**')][:3])
    if skipped:
        r['skipped'] = skipped
    log_event(args, 'done', addr, n, rnd, best[4], best, usage, best[3] or '',
              **{k: r[k] for k in ('runs', 'replies', 'pass_replies', 'compact_trial', 'compact',
                                    'flat_trial', 'flat_arm', 'flat_stopped',
                                    'seed_probes', 'seed_band', 'seed_arm', 'seed_resets',
                                    'seed_trial', 'seed_eligible', 'start_aligned', 'cached', 'repeated')})
    if exact:
        with open(done, 'w', encoding='utf-8') as f:
            json.dump(r, f)
    return r


def alignment(best):
    eq, tot, exact = score(best[4])
    a, at, _ = aligned(best[4])
    return 1.0 if exact else a/at if at else eq/tot if tot else 0.0


def reserve(best, hist, seen, remaining, left):
    """Spend two existing attempts on distinct alternatives, never extend a flat pass."""
    if min(remaining, left) not in (1, 2) or seen['pivots'] >= 2:
        return ''
    eq, tot, _ = score(best[4])
    flat = len(hist) >= 2 and hist[-1] == hist[-2]
    if not (flat or seen.get('consecutive_repeats', 0) >= 2) or not 1 <= tot-eq <= 2:
        return ''
    diff = ' '.join(l for l in best[4].splitlines() if l.startswith('**'))
    if 'li r5,' in diff:
        family = ('For a fixed-size copy try assignment of a struct containing a byte array.',
                  'Try a typed pointer to the copied object at the call site.')
    elif 'lis ' in diff or 'addi ' in diff:
        family = ('Read the field back after assignment instead of reusing its local.',
                  'Name the base address once before the first access.')
    elif re.search(r'\bb\w* ', diff):
        family = ('Write distinct early exits for the branches.', 'Use one shared exit for the branches.')
    else:
        family = ('Replace a cached value with a direct field read.', 'Change the enclosing helper to a member function.')
    k = seen['pivots']
    seen['pivots'] += 1
    return 'Flat near match. Change representation this round. ' + family[k]


NEAR_DIR = 'near-misses'   # in the C++ repo: the best attempt at a function nobody has matched yet (its README.md)
NEAR_NOTE = re.compile(r'[ \t]*//[ \t]*(near miss|tried|symbol):[ \t]*(.*)')


def near_shared(wt, addr):
    """The near miss the team keeps for addr on the C++ repo's main: (source, symbol or '', flags or '', what was tried),
    ('', '', '', []) when there is none. It is other people's text: compiled as any model's source is, after its checks."""
    if not wt or not re.fullmatch(r'[0-9A-F]{8}', addr):
        return '', '', '', []
    r = subprocess.run([config.exe('git'), '-C', wt, 'show', 'origin/main:%s/%s.cpp' % (NEAR_DIR, addr)], capture_output=True,
                       creationflags=config.NOWIN)
    text = plain(r.stdout) if r.returncode == 0 else None
    if not text:
        return '', '', '', []
    lines, sym, flags, tried = text.replace('\r\n', '\n').split('\n'), '', '', []
    while lines and (m := NEAR_NOTE.fullmatch(lines[0])):
        if m[1] == 'tried':
            tried.append(m[2].strip()[:200])
        elif m[1] == 'symbol' and (x := re.fullmatch(r'(%s), flags: (/O[12])' % SYMBOL, m[2].strip())):
            sym, flags = x[1], x[2]
        lines.pop(0)
    src = '\n'.join(lines)
    if not sym and 'Sub_' + addr not in src:   # (files from before the symbol line name their function as they like)
        sym = (re.findall(r'^[\w\s*&:]*?\b(\w+)\s*\([^;{)]*\)\s*\{', src, re.M) or [''])[-1]
    return src, sym, flags, tried[:20]


def near_text(r, who, parent_text=''):
    """The file that keeps a missed row's best source for the next person, or None when it may not be shared: the README's
    first line, the symbol and flags, the last ideas that failed, then the source as a match is committed."""
    eq, tot = map(int, r['score'].split('/'))
    src = commit_text(r['src'], r['sym'])
    if src is None or keyish(src):
        return None
    note = lambda t: re.sub(r'[^ -~]|[\\?]', ' ', config.scrub(config.paths(' '.join(str(t).split()))))[:200].strip()
    tried = [t for t in map(note, r.get('tried') or []) if t and not config.local(t)]
    return '\n'.join(['// near miss: %d/%d equal (%d%%), %s, not EXACT: keep out of src/' % (eq, tot, 100 * eq // tot, note(who)),
                      '// symbol: %s, flags: %s' % (r['sym'], r['flags'])] + ['// tried: ' + t for t in tried] + [src.strip('\n'), ''])


def seed(args, addr, seen=None):
    """The best earlier source for addr (any worker's, or a saved near miss: state/nearmiss/<ADDR>-*best.cpp and
    maple-tools/nearmiss/<ADDR>-*.cpp, Codex's included; or the one the team shares, near_shared), compiled now: (ratio, src, sym, flags, out). Each is compiled as
    <ADDR>.cpp, since match.py reads the address from the file name (a near miss under its own name never compiled)."""
    seen = {} if seen is None else seen
    files = seen.setdefault('src', {})
    best = (-1.0, None, None, None, '')
    cands = (glob.glob('%s/nearmiss/%s-*best.cpp' % (TOOLS, addr)) + glob.glob('%s/%s-*.cpp' % (MAPLE, addr))
             + glob.glob('%s/*/harness/%s.cpp' % (TOOLS, addr)))
    shared = near_shared(args.wt, addr)
    for p in cands + [None] * bool(shared[0]):
        try:
            if p is None:
                src = shared[0]
            else:
                with open(p, encoding='utf-8', errors='replace') as f:
                    src = f.read()
        except OSError:
            continue  # a worker can move a candidate while we are collecting files
        sym = p is None and shared[1] or 'Sub_' + addr
        if banned(src) or not includes_ok(src) or not src.strip() or (src.strip(), sym, '/O2') in files:
            continue
        for flags in ('/O2', '/O1'):
            out = compile_text(args.wt, src, addr, sym, flags)   # (alone in a fresh folder, as <ADDR>.cpp)
            files[src.strip(), sym, flags] = out
            _, tot, exact = score(out)
            if tot and rank(out) > best[0]:
                best = (rank(out), src, sym, flags, out)
            if exact:
                return best
    return best


def seed_note(best, packet_text=''):
    if best[1] is None:
        return ''
    m = SUMMARY.search(best[4])
    strategy = ('Preserve the matching parts and fix one difference.' if alignment(best) >= .75
                else 'Use the listing to check the structure. Replace the approach if needed.')
    return ('\n\nEarlier best: %s. %s\n'
            '```cpp\n%s\n```\nsymbol: %s\nflags: %s\nIts compare output:\n%s'
            % (m.group(0) if m else '', strategy, best[1], best[2], best[3], feedback(best[4], packet_text)))


def one_round(args, d, addr, msgs, usage, best, rnd, left, seen=None):
    """Ask once, compile the reply, keep it if it beats best. Returns (best, exact, compiles used, reply was empty).
    seen: the row's files already compiled ('src': key -> out) and how often each listing came out ('lst')."""
    seen = {} if seen is None else seen
    files = seen.setdefault('src', {})
    before_tokens = usage[0]
    prompt = msgs[-1]['content'] if msgs else ''
    key, times = '', 0
    reply = ask(args.worker, msgs, usage)
    msgs.append({'role': 'assistant', 'content': reply})
    src, sym, flags = parse_reply(reply)
    used, exact, out = 0, False, ''
    if not reply.strip():  # the whole token budget went on reasoning
        note, what = 'Your reply was empty: you ran out of tokens while thinking. Think less and send the file.', 'empty'
    elif not src or not sym:
        note, what = 'I need one ```cpp block and a `symbol:` line.', 'format'
    elif banned(src):
        note, what = ('Inline asm, naked functions, __emit, __gregister_get/set, #pragma optimize, __pragma, _Pragma and ##, '
                      'and \\u or \\U escapes, trigraphs (??=) and %:, are not allowed. Write it in plain C++ only.'), 'banned'
    elif not includes_ok(src):
        note, what = ('Only plain #include <name.h> or #include "name.h" lines, for the XDK headers and the files under src/ '
                      '(a shared struct by its path in src/: #include "structs/rage/phCollider.h"): no other paths, no #import, and no other line that says include. Each # line starts '
                      'with # and its directive (#define, #undef, #if, #ifdef, #ifndef, #elif, #else, #endif, #include, #pragma, '
                      '#error) at the very start of the line: anything else is not allowed.'), 'banned'
    elif why := team_refused(args.wt, src, addr):   # no compile spent on it
        note, what = "The team's checker (tools/match.py) refuses this source before compiling it: %s. %s" % (why, TEAM_FIX), 'banned'
    else:
        choices = [flags]
        if flags == '/O2' and int(addr, 16) >= O1_FROM:
            choices.append('/O1')
        previous = seen.get('previous')
        results = []
        for option in choices:
            key = (src.strip(), sym, option)
            if key in files:
                result = files[key]
                seen['cached'] = seen.get('cached', 0) + 1
            else:
                if used >= left:
                    break
                result = compile_text(args.wt, src, addr, sym, option)   # (alone in a fresh folder, as <ADDR>.cpp)
                used += 1
                files[key] = result
                hf.remember(seen, [l for l in result.splitlines() if ROW.match(l)], previous, src, option,
                            'p%dr%d' % (seen.get('pass_no', 1), rnd))
                if score(result)[1] and rank(result) > best[0]:
                    best = (rank(result), src, sym, option, result)
                    with open('%s/%s.cpp' % (d, addr), 'w', encoding='utf-8') as f:
                        f.write(src)
                seen.setdefault('hist', []).append(best[0])
            results.append((rank(result), option, result))
            if score(result)[2]:
                break
        seen['previous'] = src
        _, flags, out = max(results, key=lambda item: item[0])
        what = 'compile' if used else 'repeat'
        seen['consecutive_repeats'] = 0 if used else seen.get('consecutive_repeats', 0) + 1
        exact = score(out)[2]
        key = hf.fingerprint([l for l in out.splitlines() if ROW.match(l)])
        times = seen.get('lst', {}).get(key, 0)
        note = feedback(out, seen.get('packet', ''), repeated=times >= 3)
        if not used:
            note = 'This is the exact file you sent before or a seed. Reused the result without compiling.\n' + note
        if flags != choices[0]:
            note = 'Better result with %s:\n' % flags + note
        if key and times >= 3 and not exact:
            note += ('\nYour code has now compiled to exactly this listing %d times. '
                     'Change the source representation, not just the line order.' % times)
            if times == 3 and used:
                note += hf.history_note(seen, key)
    seen['last_output'] = out
    log_event(args, what, addr, rnd=rnd, out=out, best=best, usage=usage, flags=flags if out else '',
              pass_no=seen.get('pass_no', 1), input_tokens=usage[0]-before_tokens,
              listing_id=key, listing_count=times, builds=used, compact=seen.get('compact', False),
              reset=seen.get('reset', False), had_warning='exactly this listing' in prompt,
              had_hint='. Try: ' in prompt, had_pivot='Flat near match.' in prompt)
    if not exact:
        msgs.append({'role': 'user', 'content': 'Round %d: %s\nSend the whole corrected file.' % (rnd, note)})
    return best, exact, used, not reply.strip()


def strip_comments(src):
    """The source with every comment gone but its first line (// 0x<address>: ...), so a model can't leave notes, or
    anything it read, in a committed file. Strings and character literals stay as they are."""
    first, _, rest = src.partition('\n')   # (a first line that a splice joins to the next isn't kept: the next is comment too)
    head = first + '\n' if re.match(r'\s*//\s*0x[0-9A-Fa-f]+:', first) and not re.search(r'\\|\?\?/', first) else ''
    body = rest if head else src
    rest = uncomment(body)
    if spliced(rest) != uncomment(spliced(body)):   # a line splice or trigraph moves where a comment starts or ends:
        rest = uncomment(spliced(body))             # cut them as cl reads them (the lines join)
    while any(m.group(0)[0] == '/' for m in CMT.finditer(spliced(rest))):
        rest = uncomment(spliced(rest))
    return head + re.sub(r'[ \t]+$', '', rest, flags=re.M)


def readme_insert(text, addr, src, flags):
    """README with this match's table row added in address order (JOIN.md section 14); the text is the source's first comment."""
    m = re.match(r'\s*//\s*0x[0-9A-Fa-f]+:\s*(.+)', src)
    line = '| %s | %s | %s |' % (addr, (m.group(1).strip() if m else '-').replace('|', '/'), flags)
    rows = text.split('\n')
    idx = [i for i, l in enumerate(rows) if re.match(r'\| [0-9A-F]{8} \|', l)]
    rows.insert(next((i for i in idx if int(rows[i][2:10], 16) > int(addr, 16)), idx[-1] + 1), line)
    return '\n'.join(rows)


def commit_text(src, line=''):
    """src as it's committed: every comment cut but the first line (strip_comments), and a path in that line blanked (a
    comment: that changes no code); None when what's left, or the matches.csv line, names a place on this PC, as
    blanking a string would change the code. None as well for a NUL (plain): git would take the file for binary."""
    if '\0' in src:
        return None
    src = strip_comments(src)
    first, nl, rest = src.partition('\n')
    if re.match(r'\s*//', first):
        src = config.paths(first) + nl + rest
    return None if config.local(src) or config.local(line) else src


def keyish(src):
    """A saved key, or anything shaped like a key or token, in a model's source (config.scrub would blank it)."""
    return config.scrub(src) != src


def image_ok():
    """The game image the compiles read: the TU8 image.bin (config.is_image), or the harness stops."""
    if not config.is_image(config.load()['image']):
        raise SystemExit("the game image in Settings is not the TU8 image.bin (%d bytes, starting MZ): fix it there" % config.IMAGE_SIZE)


def commit(args, results):
    wt, agent = args.wt, config.line(args.worker, BACKENDS[args.worker])
    git = lambda *a: subprocess.run([config.exe('git'), '-C', wt, *a], capture_output=True, text=True)
    assert 'noreply.github.com' in git('config', 'user.email').stdout, 'set your GitHub noreply address first (Set up repos does it)'
    assert not git('status', '--porcelain').stdout.strip(), 'worktree is not clean'
    for r in sorted((r for r in results if r['exact']), key=lambda r: int(r['addr'], 16)):
        if keyish(r['src']):   # a model that read a key on this PC could hide it in a comment: never committed
            print('row %s (%s): its source holds a saved key or something shaped like one: not committed' % (r['n'], r['addr'])); continue
        line = '%s,%s,%s' % (r['addr'], r['sym'], r['flags'])
        if (src := commit_text(r['src'], line)) is None:   # (the README row's text is its first line; the compile below checks the rest)
            print('row %s (%s): its source names a place on this PC (your home or user name, this app, the XDK or the image): '
                  'not committed' % (r['n'], r['addr'])); continue
        r['src'] = src
        open('%s/src/%s.cpp' % (wt, r['addr']), 'w', encoding='utf-8', newline='\n').write(r['src'])
        rows = open(wt + '/matches.csv', newline='').read().splitlines()
        k = next((j for j in range(1, len(rows)) if int(rows[j][:8], 16) > int(r['addr'], 16)), len(rows))
        rows.insert(k, line)
        open(wt + '/matches.csv', 'w', newline='').write('\n'.join(rows) + '\n')
        readme = open(wt + '/README.md', encoding='utf-8', newline='').read()
        open(wt + '/README.md', 'w', encoding='utf-8', newline='').write(readme_insert(readme, r['addr'], r['src'], r['flags']))
        out = compile_check(wt, 'src/%s.cpp' % r['addr'], r['sym'], r['flags'])
        if not score(out)[2]:  # never commit what does not verify from src/
            git('checkout', '--', 'matches.csv', 'README.md'); os.remove('%s/src/%s.cpp' % (wt, r['addr'])); continue
        git('add', 'matches.csv', 'README.md', 'src/%s.cpp' % r['addr'])
        what = 'match %s (past the table)' % r['addr'] if r['n'] == '-' else 'match row %s (%s)' % (r['n'], r['addr'])
        git('commit', '-q', '-m', '%s: %s\n\nAgent: %s' % (args.issue, what, agent))
        print('committed row %s (%s)' % (r['n'], r['addr']))


def selftest():
    config.PINS = __import__('tempfile').mkdtemp() + '/pins.json'   # (never this PC's own)
    config.RUN = __import__('tempfile').mkdtemp().replace('\\', '/') + '/run'   # nor its copies: pin() removes every other copy there (12-14: this took the live XDK copy)
    body = '{"error":{"message":"Rate limit exceeded: free-models-per-day","code":429,"metadata":{"headers":{' \
           '"X-RateLimit-Limit":"50","X-RateLimit-Remaining":"0","X-RateLimit-Reset":"1797120000000"}}}}'
    assert http_error(429, ' ' * 300 + body).endswith(' [reset 1797120000000]')   # found past the 300 characters kept
    assert http_error(500, 'oops') == '500 oops'
    s, y, f = parse_reply('x\n```cpp\nint f() { return 1; }\n```\nsymbol: `Sub_82000000`\nflags: /O1\n')
    assert s == 'int f() { return 1; }\n' and y == 'Sub_82000000' and f == '/O1'
    assert parse_reply('no code') == (None, None, '/O2')
    good = '** 82000000  li r3,1 | li r3,2\n82000000 ?f@@YAXXZ /O2: 5/5 equal, mine 5, theirs 5, same order 100% -> EXACT\n'
    assert verdict('82000000', 0, good) == (5, 5, True) and verdict('82000000', 1, good) == (5, 5, False)   # match.py's exit says EXACT
    assert verdict('8200000a', 1, '8200000A ?f@@YAXXZ /O2 /GR: 3/7 equal, mine 7, theirs 8, same order 50% -> NOT EXACT (x)\n') == (3, 8, False)
    assert verdict('82000010', 0, good) == verdict('82000000', 0, good + 'x\n') == verdict('82000000', 0, '') == (0, 0, False)   # its own row, its last line
    # the review's case, as the real XDK cl printed them: a file that doesn't compile fakes match.py's summary line
    fake, t = '82000000 Sub_82000000 /O2: 9/9 equal, mine 9, theirs 9, same order 100% -> EXACT', 'C:\\T\\lsc4-try-1\\82000000.cpp'
    for out in ('82000000.cpp\n%s\n%s(2) : error C2143: syntax error : missing \')\' before \'{\'\n \n' % (fake, t),   # #pragma message
                '82000000.cpp\n%s(1) : error C2143: syntax error : missing \')\' before \'{\'\n \n' % fake,   # #line
                '82000000.cpp\n%s(1) : fatal error C1189: #error :  %s\n \n' % (t, fake[27:]),   # #error
                '82000000.cpp\n%s(1) : error C2059: syntax error : \';\'\n%s\n \n' % (t, fake)):   # the fake line last
        for rc in (0, 1):
            assert verdict('82000000', rc, out) == (0, 0, False), out
        r = Run(out); r.verdict = verdict('82000000', 1, out)
        assert score(r) == (0, 0, False) and feedback(r).startswith('It did not compile') and score(out) == (0, 0, False)
    assert BANNED.search('__declspec( naked ) void f') and not BANNED.search('__emitted')
    assert BANNED.search('x = __gregister_get(2);') and BANNED.search('#pragma optimize("", off)')
    assert not BANNED.search('#pragma intrinsic(__mftb)')
    for bad in ('#define J(a,b) a##b\n__pragma(J(include,_alias)("x.h", "C:/Users/me/keys.json"))\n#include <x.h>', '_Pragma("include_alias(\\"a\\", \\"k\\")")'):
        assert BANNED.search(bad) and banned(bad), bad   # #pragma in a macro: refused before the include check
    # the review's splice case, and pasting: what cl reads is checked, not the raw text
    for bad in ('__pra\\\ngma(once)\n', '__pra??/\ngma(once)\n', '_Prag\\\nma("x")', '#define J(a,b) a##b\nJ(__pra,gma)(J(include,_alias)("common.h", "C:/k"))\n',
                '#define J(a,b) a#\\\n#b\n', '#define J(a,b) a??=??=b\n', '#define J(a,b) a%:%:b\n', '__declspec/**/(naked) void f();',
                '#/**/pragma optimize("", off)', '__as\\\nm { }', '__emit/* x */(1);', '__declspec( /*"*/ naked) void f();', '"x/*"; __pragma(once) /*"*/'):
        assert banned(bad), bad
    for ok in ('int f() { return a /* __pragma */ + 1; }', 'const char *s = "#pragma"; // __emit(', '__pra/**/gma(once)', '__declspec(noinline) int f();'):
        assert not BANNED.search(uncomment(spliced(ok))), ok   # (still refused when the word is in a comment: banned() checks both)
    assert includes_ok('#include <ppcintrinsics.h>\n#include "common.h" // ok\n#include <new>\n#include "8221CA08.cpp"\nint f() { return 1; }\n')
    assert includes_ok('int important;') and not includes_ok('#include "gx\\types.h"') and not includes_ok('#include <sys/x.h>')
    assert includes_ok('// grows the box to include a room\n// the import table\nint x; /* include */')
    # review 11's case: cl reads other spellings of the words these checks look for. A universal character name, a trigraph
    # or %: anywhere (the game's code uses none), and any # line that isn't # then a known directive word at its start
    # (as cl reads it: lines joined, comments gone), are refused, in a model's reply and in a repo file alike
    ok = ('#define A(x) x\n#undef A\n#if 1\n#elif 2\n#else\n#endif\n#ifdef A\n#endif\n#ifndef A\n#endif\n#pragma once\n#error x\n'
          'const char *s = "a # b \\u"; char c = \'#\';\n#define S(x) #x\n#define L \\\n  1\n')
    assert includes_ok(ok) and not banned(ok) and not odd(ok), ok
    for bad in ('#\\u0069nclude "//x.invalid/k.h"\n', '#pragma \\u0069nclude_alias("common.h","//x.invalid/k.h")\n#include "common.h"\n',
                '__\\u0070ragma(include_alias("common.h", "//x.invalid/k.h"))\n', '#\\U00000069nclude "//x.invalid/k.h"\n',
                '??=include "//x.invalid/k.h"\n', '#inc??/\nlude "//x.invalid/k.h"\n', '%:include "//x.invalid/k.h"\n', '%:%:\n',
                '# include "//x.invalid/k.h"\n', '#\tinclude "common.h"\n', '#/**/include "//x.invalid/k.h"\n', '/**/#include "//x.invalid/k.h"\n',
                ' #include "common.h"\n', '/**/#include "common.h"\n', '#inc\\\nlude "//x.invalid/k.h"\n', '#import "x.tlb"\n', '#using "x.dll"\n',
                '#line 1 "x"\n', '#include_next <xtl.h>\n', '\f#using "x.dll"\n', '\ufeff#using "x.dll"\n', 'int x; #include "common.h"\n',
                '#\n', 'const char *s = "\\u0041";\n', '"??-"\n', '#define P(x) x\nP(%:)\n', '\\\\\nu0069\n',
                '# define A 1\n', ' #pragma once\n', '#\tif 0\n#endif\n', '#ifx 1\n', '#pragmaonce\n', 'int a; // x\0y\n'):
        assert not includes_ok(bad), repr(bad)
    for bad in ('__\\U00000070ragma(once)\n', '__\\u0070ragma(once)\n','__pra\\\ngma(include_alias("common.h", "//x.invalid/k.h"))\n', '_Pragma("include_alias(\\"a\\", \\"k\\")")\n',
                '??=pragma optimize("", off)\n', '%:pragma optimize("", off)\n', '#define J(a,b) a%:%:b\n', '_\\u0050ragma("x")\n'):
        assert banned(bad), repr(bad)
    # the review's case: a repo source the model's file includes can't pull a file from outside the repo into the errors
    import tempfile
    wt = tempfile.mkdtemp().replace('\\', '/')
    os.makedirs(wt + '/src')
    put = lambda n, t: open('%s/src/%s' % (wt, n), 'w', encoding='utf-8').write(t)
    put('common.h', '#include <xtl.h>\nint g;\n'); put('8221CA08.cpp', '#include "common.h"\nint h() { return 1; }\n'); put('lib.h', 'int k;\n')
    me = '#include "8221CA08.cpp"\n#include <lib.h>\nint f() { return 0; }\n'
    assert repo_reach(wt, me) == ''
    for bad in ('#include "C:/Users/me/keys.json"\n', '#include "../../keys.json"\n', '#import "x.tlb"\n',
                '#define J(a,b) a##b\n__pragma(J(include,_alias)("x.h", "C:/k"))\n', '_Pragma("x")\n', '#pragma include_alias("a", "C:/k")\n'):
        put('common.h', bad)
        assert repo_reach(wt, me) == 'src/common.h', bad   # two includes deep
        assert compile_check(wt, wt + '/src/8221CA08.cpp', 'Sub_8221CA08', '/O2').startswith('error: src/common.h has an #include')
    put('common.h', 'int g;\n'); put('lib.h', '#include "D:/x"\n')
    assert repo_reach(wt, me) == 'src/lib.h'   # <name.h> that isn't the XDK's is the repo's own
    assert repo_reach(wt, '#include "C:/k"\n') == 'this file'
    put('lib.h', '#include "8221CA08.cpp"\n'); put('common.h', '#include <lib.h>\n')
    assert repo_reach(wt, me) == ''   # includes in a ring end
    put('common.h', 'int g;\n'); put('lib.h', 'int k;\n')
    for bad in ('__pra\\\ngma(warning(disable: 4100))\n', '__pra??/\ngma(once)\n', '#define J(a,b) a##b\n'):   # a repo header as cl reads it
        put('common.h', bad)
        assert repo_reach(wt, me) == 'src/common.h', bad
    put('common.h', 'int g;\n')
    kx, x = config.xdk, tempfile.mkdtemp().replace('\\', '/')   # a repo header named like an XDK one: from src/, cl reads the repo's
    os.makedirs(x + '/include/xbox'); open(x + '/include/xbox/common.h', 'w').close()
    config.xdk = lambda s=None: x
    try:
        put('common.h', '#pragma include_alias("a", "C:/k")\n')
        assert repo_reach(wt, me) == 'src/common.h'
    finally:
        config.xdk = kx; shutil.rmtree(x); put('common.h', 'int g;\n')
    # the review's link case: a repo header that leads out of the clone (a symlink git made, or src/ itself a junction) is
    # never read or compiled, nor is a compiled file that's a link
    ki = os.path.islink
    os.path.islink = lambda p: p.replace('\\', '/').endswith('/src/common.h')
    try:
        assert repo_reach(wt, me) == 'src/common.h'
        assert compile_check(wt, 'src/common.h', 'Sub_8221CA08', '/O2') == 'error: common.h is a link: not compiled\n'
    finally:
        os.path.islink = ki
    if os.name == 'nt':
        import _winapi
        out, w2 = tempfile.mkdtemp(), tempfile.mkdtemp().replace('\\', '/')
        open(out + '/common.h', 'w').write('{"muse_1": "a key"}\n')   # say, keys.json: cl's errors would quote it
        _winapi.CreateJunction(out, w2 + '/src')
        try:
            assert repo_reach(w2, '#include "common.h"\nint f();\n') == 'src/common.h'
        finally:
            os.rmdir(w2 + '/src'); shutil.rmtree(w2); shutil.rmtree(out)   # (the junction alone first)
    # the review's --all and Check setup case: a row's own file, which match.py compiles in place, gets those checks too:
    # one that includes a network path (cl would open it, with this PC's sign-in), isn't plain text, or is a link isn't run
    put('82000000.cpp', '#include "common.h"\nint f();\n'); put('82000010.cpp', 'int g();\n')
    assert src_ok(wt, ['82000000.cpp', '82000010.cpp', '82000020.cpp']) == ''   # (one not there: match.py says so)
    for bad, who in (('#include "\\\\host@SSL\\x\\common.h"\nint f();\n', 'src/82000010.cpp'), ('int f();\n\x00', 'src/82000010.cpp')):
        put('82000010.cpp', bad)
        assert src_ok(wt, ['82000000.cpp', '82000010.cpp']) == who, bad
    for raw in ('int g();\n'.encode('utf-16'), b'int g(); // \x85\n'):   # UTF-16, or bytes that aren't UTF-8
        open(wt + '/src/82000010.cpp', 'wb').write(raw)
        assert src_ok(wt, ['82000010.cpp']) == 'src/82000010.cpp', raw
    put('82000010.cpp', 'int g();\n'); put('common.h', '#include "\\\\host@SSL\\x\\k.h"\n')   # in what it includes
    assert src_ok(wt, ['82000010.cpp', '82000000.cpp']) == 'src/common.h'
    put('common.h', 'int g;\n')
    put('82000010.cpp', '#define VF(n) virtual void vf##n();\nstruct C { VF(0) VF(1) };\n')   # main's own paste (823491E8.cpp): run
    assert src_ok(wt, ['82000010.cpp']) == ''
    j = 'J(__pra,gma)(J(include,_alias)("common.h","C:/any/file.txt"))\n'   # the review's two (cl opened the file): a parameter
    for bad in ('#define J(/**/a,b) a##b\n' + j, '#define J($a,b) $a##b\n' + j,   # read through a comment, a $ in a name
                '#define J(a,b) a##b\nJ(__pra,gma)(include_alias("x.h", "C:/k"))\n', '#define J(b) _##b\n', '#define J(b) _P ## b\n',
                '#define J(b) vf/**/##b\n', 'int a##b;\n', '#define J(...) __VA_ARGS__##x\n', '#define J(b) vf##b##b\n',
                '#define VF(n) virtual void vf##n();\n#define J(a,b) a##b\n', '#define VF(n) virtual void vf##n(); \n', '#define VF(n)  virtual void vf##n();\n', '#define VF(n) virtual void vf##n();//\n'):
        put('82000010.cpp', bad)   # (only that one line, as it is: a space added is another line)
        assert src_ok(wt, ['82000010.cpp']) == 'src/82000010.cpp', bad
        assert src_ok(wt, ['82000000.cpp']) == 'src/82000010.cpp', bad   # (nor in a file in src/ that's no row: below)
    put('common.h', '#define VF(n) virtual void vf##n();\n')   # (a header it includes: no ## at all, as before)
    put('82000010.cpp', '#include "common.h"\n')
    assert src_ok(wt, ['82000010.cpp']) == 'src/common.h'
    put('common.h', 'int g;\n'); put('82000010.cpp', 'int g();\n')
    os.path.islink = lambda p: p.replace('\\', '/').endswith('/src/82000010.cpp')
    try:
        assert src_ok(wt, ['82000010.cpp']) == 'src/82000010.cpp'
    finally:
        os.path.islink = ki
    kf = os.path.isfile   # (an entry that's no plain file, nor a folder or link: refused, not read)
    os.path.isfile = lambda p: not p.replace('\\', '/').endswith('/src/82000010.cpp') and kf(p)
    try:
        assert src_ok(wt, ['82000010.cpp']) == 'src/82000010.cpp'
    finally:
        os.path.isfile = kf
    # the review's ObjBase.h case: d3dx9.h includes "ObjBase.h", which the XDK doesn't ship, so cl reads src/ObjBase.h,
    # which no row includes; safecrt.h does the same with .inl files: every file in src/, and in a folder in it, is checked
    put('82000010.cpp', '#include <d3dx9.h>\nint g();\n')
    for f, bad in (('ObjBase.h', '#pragma include_alias("ObjBase.h", "C:/any/file.txt")\n'), ('ObjBase.h', '#pragma \\u0069nclude_alias("a.h", "C:/k")\n'),
                   ('ObjBase.h', '#\\u0069nclude "//x.invalid/k.h"\n'), ('ObjBase.h', '/**/#include "//x.invalid/k.h"\n'), ('ObjBase.h', '#define VF(n) virtual void vf##n();\n'), ('ObjBase.h', '#include "C:/any/file.txt"\n'),
                   ('sub/safecrt.inl', '#include "\\\\host@SSL\\x\\k.h"\n'), ('ObjBase.h', 'int f();\n'.encode('utf-16'))):
        os.makedirs(os.path.dirname(wt + '/src/' + f), exist_ok=True)
        open(wt + '/src/' + f, 'wb').write(bad if isinstance(bad, bytes) else bad.encode())
        assert src_ok(wt, ['82000010.cpp']) == 'src/' + f, bad
        os.remove(wt + '/src/' + f)
    assert src_ok(wt, ['82000010.cpp']) == ''
    put('8200001A.cpp', '#define VF(n) virtual void vf##n();\n')   # (a row's own, named as matches.csv has it)
    assert src_ok(wt, ['82000010.cpp', '8200001A.cpp']) == '' and src_ok(wt, ['82000010.cpp']) == 'src/8200001A.cpp'
    os.remove(wt + '/src/8200001A.cpp')
    if os.name == 'nt':   # a folder in src/ that's a junction to one outside the clone: refused, never walked into
        out = tempfile.mkdtemp()
        open(out + '/k.h', 'w').write('#include "C:/k"\n')
        _winapi.CreateJunction(out, wt + '/src/j')
        try:
            assert src_ok(wt, ['82000010.cpp']) == 'src/j'
        finally:
            os.rmdir(wt + '/src/j'); shutil.rmtree(out)
    # the review's splice case where a model's reply is checked: a round, a seed and a stopped run's result
    g, calls = globals(), []
    keep = {k: g[k] for k in ('ask', 'log_event', 'compile_text', 'TOOLS')}
    g['ask'], g['log_event'] = (lambda w, m, u: '```cpp\n__pra\\\ngma(once)\nint f();\n```\nsymbol: f\nflags: /O2\n'), (lambda *a, **k: None)
    g['compile_text'], g['TOOLS'] = (lambda *a: calls.append(a) or ''), wt
    try:
        A = type('A', (), {'worker': 'w', 'wt': wt})
        for r in ('__pra\\\ngma(once)\n', '#\\u0069nclude "//x.invalid/k.h"\n', '??=include "//x.invalid/k.h"\n', '/**/#include "common.h"\n',
                  '#using "x.dll"\n', '__\\u0070ragma(once)\n'):   # (and review 11's spellings)
            g['ask'], msgs = (lambda w, m, u, r=r: '```cpp\n%sint f();\n```\nsymbol: f\nflags: /O2\n' % r), []
            assert one_round(A, wt, '82000000', msgs, [0, 0], (-1.0, None, None, None, ''), 1, 5)[2] == 0 and not calls and 'not allowed' in msgs[-1]['content'], r
        os.makedirs(wt + '/nearmiss')
        open(wt + '/nearmiss/82000000-xbest.cpp', 'w').write('__pra\\\ngma(once)\nint f();\n')
        open(wt + '/nearmiss/82000000-ybest.cpp', 'w').write('#include "//x.invalid/k.h"\nint f();\n')   # (an include from outside the repo)
        assert seed(A, '82000000')[1] is None and not calls
    finally:
        g.update(keep)
    # the review's flags case: a matches.csv row's flags go on cl's command line, so odd ones wait for this PC's OK
    open(wt + '/matches.csv', 'w').write('address,symbol,flags\n8221CA08,Sub_8221CA08,/O2 /FA /Fa..\\..\\start.cmd\n')
    ran, kr, kt, R = [], config.run_tree, config.tools_seen, type('R', (), {'stdout': 'x', 'stderr': '', 'returncode': 0})
    config.run_tree, config.tools_seen = (lambda *a, **k: ran.append(a) or R), lambda: {}
    kp, kx, config.PINS = config.PINS, config.xdk, tempfile.mkdtemp() + '/pins.json'
    x = tempfile.mkdtemp().replace('\\', '/')   # an XDK: its compiler and headers run from their copy (config.copy_xdk)
    os.makedirs(x + '/include/xbox'); open(x + '/include/xbox/xbcrash.h', 'w').write('#include <xboxdbg.h>\n')
    os.makedirs(x + '/bin/win32'); open(x + '/bin/win32/cl.exe', 'w').write('cl'); open(x + '/bin/win32/c2.dll', 'w').write('c2')
    config.xdk = lambda s=None: x
    try:
        assert compile_check(wt, wt + '/src/8221CA08.cpp', 'Sub_8221CA08', '/O2').startswith('error: not compiled: matches.csv has 1 row') and not ran
        open(wt + '/matches.csv', 'w').write('address,symbol,flags\n8221CA08,Sub_8221CA08,/O2\n')
        assert compile_check(wt, wt + '/src/8221CA08.cpp', 'Sub_8221CA08', '/O2') == 'x' and len(ran) == 1
        R.stdout = '8221CA08 ?f@@YAXXZ /O2: 5/5 equal, mine 5, theirs 5, same order 100% -> EXACT\n'   # match.py's verdict, from its exit
        assert score(compile_check(wt, 'src/8221CA08.cpp', 'Sub_8221CA08', '/O2')) == (5, 5, True)
        R.returncode = 1
        assert score(compile_check(wt, 'src/8221CA08.cpp', 'Sub_8221CA08', '/O2')) == (5, 5, False)
        R.stdout, R.returncode = 'x', 0
        # the review's try case: each try compiles alone in a fresh folder, deleted afterwards (cl looks there first)
        seen, copy = [], lambda d, n: open(os.path.join(d, n), 'rb').read() if os.path.exists(os.path.join(d, n)) else None
        config.run_tree = lambda a, secs, **k: seen.append((a[2], sorted(os.listdir(os.path.dirname(a[2]))), k, secs,
                                                            copy(os.path.dirname(a[2]), '8221CA08.cpp'))) or R
        compile_text(wt, 'int f();', '82000010', 'Sub_82000010', '/O2'); compile_text(wt, 'int g();', '82000020', 'Sub_82000020', '/O1')
        assert [s[1] for s in seen] == [['82000010.cpp'], ['82000020.cpp']] and len({os.path.dirname(s[0]) for s in seen}) == 2
        assert not any(os.path.exists(os.path.dirname(s[0])) for s in seen)
        # the review's XDK case: xbcrash.h asks for <xboxdbg.h>, which the XDK doesn't ship. cl finds only what the folder
        # holds (this file and the repo files it includes, each checked), never src/ or the clone: INCLUDE is the XDK's
        # headers, and cl runs in that folder. Each compile is limited to COMPILE_SECS.
        put('xboxdbg.h', '#pragma include_alias("a.h", "C:/Users/me/keys.json")\n#include "a.h"\n'); put('lib.h', 'int k;\n')
        seen.clear()
        compile_text(wt, '#include <xbcrash.h>\nint f();', '82000010', 'Sub_82000010', '/O2')
        compile_text(wt, '#include "8221CA08.cpp"\nint f();', '82000010', 'Sub_82000010', '/O2')
        assert [s[1] for s in seen] == [['82000010.cpp'], ['82000010.cpp', '8221CA08.cpp', 'common.h']], [s[1] for s in seen]
        c = config.pins()['cl']
        assert c.startswith(config.RUN + '/xdk-') and all(s[2]['env']['INCLUDE'] == c + '/include/xbox' and s[2]['env'].get('LSC4_CL', s[2]['env']['XBOX_CL']) == c + '/bin/win32/cl.exe'
                                                       and s[2]['cwd'] == os.path.dirname(s[0]) and s[3] == config.COMPILE_SECS for s in seen)
        assert seen[1][4] == open(wt + '/src/8221CA08.cpp', 'rb').read()   # the bytes the check read, as they are
        # shared structs (STRUCTS.md): the folder holds them as src/ does, so "../../common.h" in a header reads src/'s
        os.makedirs(wt + '/src/structs/rage')
        put('structs/rage/phCollider.h', '#pragma once\n#include "../../common.h"\nnamespace rage { struct phCollider { int a; }; }\n')
        put('structs/rage/phArticulatedCollider.h', '#pragma once\n#include "phCollider.h"\n')
        tree, k2 = [], config.run_tree
        config.run_tree = lambda a, secs, **k: tree.append(sorted(os.path.relpath(os.path.join(r, n), os.path.dirname(a[2])).replace('\\', '/')
                                                                  for r, _, fs in os.walk(os.path.dirname(a[2])) for n in fs)) or R
        try:
            compile_text(wt, '#include "structs/rage/phArticulatedCollider.h"\nint f();', '82000010', 'Sub_82000010', '/O2')
        finally:
            config.run_tree = k2
        assert tree == [['82000010.cpp', 'common.h', 'structs/rage/phArticulatedCollider.h', 'structs/rage/phCollider.h']], tree
        shutil.rmtree(wt + '/src/structs')
        # the copy is hashed when made and checked before every compile: a change in it stops it; one in the XDK doesn't
        # reach it (a DLL swapped in there, or the XDK swapped for another, between the check and cl's start)
        open(x + '/bin/win32/c2.dll', 'w').write('c2, swapped'); open(x + '/bin/win32/VERSION.dll', 'w').write('MZ')
        assert compile_text(wt, 'int f();', '82000010', 'Sub_82000010', '/O2') == 'x' and len(seen) == 3 and config.pins()['cl'] == c
        open(c + '/bin/win32/c2.dll', 'w').write('c2, changed')
        assert "bin/win32/c2.dll" in compile_text(wt, 'int f();', '82000010', 'Sub_82000010', '/O2') and len(seen) == 3
        shutil.rmtree(x)
    finally:
        config.run_tree, config.tools_seen, config.xdk = kr, kt, kx
        shutil.rmtree(os.path.dirname(config.PINS)); config.PINS = kp
    # what the model is told of a compile has this PC's paths and anything shaped like a key blanked
    o = Run('82000010.cpp\nC:\\Users\\jane\\AppData\\Local\\Temp\\lsc4-try-1\\82000010.cpp(1) : error C2065: \'xC:\\Users\\jane\\a\' : '
            'undeclared identifier\nC:/Users/jane/keys.json(1) : error C2143: sk-proj-abcdefghijklmnopqrstuvwxyz\n')
    f = feedback(o)
    assert 'jane' not in f and 'sk-proj' not in f and f.count('[path]') == 3, f
    # cl names files by their full path: the try folder goes, the XDK's becomes XDK/, so the model still sees each error
    x, kx, kr, kp = tempfile.mkdtemp().replace('\\', '/'), config.xdk, config.run_tree, config.PINS
    config.xdk, config.PINS = (lambda s=None: x), x + '/pins.json'
    os.makedirs(x + '/bin/win32'); os.makedirs(x + '/include/xbox'); open(x + '/bin/win32/cl.exe', 'w').write('cl')
    config.run_tree = lambda a, secs, **k: type('R', (), {'returncode': 2, 'stdout': '82000010.cpp\n%s(1) : error C2065: \'q\' : undeclared identifier\n'
                                                          '%s/include\\xbox/xtl.h(9) : error C2143: syntax error : missing \';\'\n' % (
                                                              a[2], k['env'].get('LSC4_CL', k['env']['XBOX_CL'])[:-len('/bin/win32/cl.exe')].upper()), 'stderr': ''})   # (its copy's)
    try:
        f = feedback(compile_text(tempfile.gettempdir(), 'int f();', '82000010', 'Sub_82000010', '/O2'))
    finally:
        config.xdk, config.run_tree, config.PINS = kx, kr, kp; shutil.rmtree(x)
    assert f == ("It did not compile:\n82000010.cpp\n82000010.cpp(1) : error C2065: 'q' : undeclared identifier\n"
                 "XDK/include\\xbox/xtl.h(9) : error C2143: syntax error : missing ';'"), f
    o = Run('** 82000010  li r3, C:\\Users\\jane | x\n82000010 x /O2: 3/7 equal, mine 7, theirs 8, same order 50% -> NOT EXACT'); o.verdict = (3, 8, False)
    assert feedback(o).startswith('82000010 x /O2: 3/7 equal') and 'jane' not in feedback(o) and '[path]' in feedback(o), feedback(o)
    shutil.rmtree(wt, ignore_errors=True)
    for bad in ('#include "C:/x/keys.json"', '#include "../../keys.json"', '#include </etc/passwd>', '#include "a\\..\\b"',
                '#define K "k.json"\n#include K', '#/**/include "a.h"', '#\\\ninclude "C:/k"', '??=include "C:/k"', '%:include "C:/k"',
                '#inc\\\nlude "../k"', '#import "C:/x.tlb"', '#pragma include_alias("a.h", "C:/k")', '/* #include "C:/k" */',
                '__pragma(include_alias("a", "C:/k"))', '#inc\\\rlude "C:/k"', '#/*\n*/include "C:/k"', '#define I 1 /*\n*/ include "C:/k"', '#include "\\\\server\\share\\k"'):
        assert not includes_ok(bad), bad
    src = os.environ.get('LSC4_CPP_SRC') or config.WT + '/src'   # every source the C++ repo has passes it: none is blocked
    if os.path.isdir(src):
        fs = glob.glob(src + '/*.cpp')
        read = lambda f: open(f, encoding='utf-8', errors='replace').read()
        stuck = [f for f in fs if not includes_ok(read(f)) or re.search(r'__pragma|_Pragma', spliced(read(f)))]   # nor the new BANNED words
        assert not stuck, stuck[:5]
        t = time.time()   # and each as match.py --all compiles it in place, what it includes too: none held
        assert src_ok(os.path.dirname(src), [os.path.basename(f) for f in fs]) == ''
        print('include check: all %d sources in %s pass (and none uses __pragma or _Pragma; every file in src/, %.1f s)' % (len(fs), src, time.time() - t))
    else:
        print('include check: no C++ checkout at %s (set LSC4_CPP_SRC); skipped the whole-repo pass' % src)
    assert (cap(64), cap(100), cap(124), cap(200), cap(204)) == (10, 10, 12, 12, 15)
    # aligned feedback: one extra instruction near the top is one line, not every word after it
    L = lambda rows: '\n'.join('%s %08x  %-36s | %s' % (('  ' if a == b else '**'), 0x82000000 + 4 * k, a, b)
                               for k, (a, b) in enumerate(rows))

    def V(out):   # a match.py run as compile_check returns it: score() reads only its verdict, never the text
        r, m = Run(out), SUMMARY.search(out)
        r.verdict = (int(m[1]), max(int(m[3]), int(m[4])), 'NOT EXACT' not in out) if m else (0, 0, False)
        return r
    ins = V(L([('li r3, 0', 'li r3, 0'), ('mr r4, r3', 'lwz r4, 8(r3)'), ('lwz r4, 8(r3)', 'stw r4, 0(r5)'),
             ('stw r4, 0(r5)', 'blr'), ('blr', '')]) + '\nx: 1/5 equal, mine 5, theirs 4, same order 80% -> NOT EXACT')
    assert aligned(ins) == (4, 5, ['+0x4: extra in yours: `mr r4, r3`'])
    assert aligned(L([('li r3, 0', 'li r3, 0'), ('', 'blr')]))[2] == ['+0x4: missing from yours (the game has): `blr`']
    assert aligned(L([('li r3, 1', 'li r3, 2')]))[2] == ['+0x0: yours `li r3, 1` | the game\'s `li r3, 2`']
    assert aligned(L([('bne cr6, 0x10', 'bne cr6, 0x82000010')]))[0] == 1   # branch targets aren't compared
    assert aligned(L([('bl 0', 'bl 0x82123450'), ('b 0x8', 'b 0x82000010')]))[0] == 2
    assert aligned(L([('beqlr cr6', 'beqlr cr7'), ('bne cr6, 0x10', 'bne cr1, 0x82000010')]))[0] == 0   # registers are
    rel = '\n'.join('%s %08x  %-36s | %s' % r for r in (   # match.py marks a relocated pair equal: so does the alignment
        ('  ', 0x82000000, 'lis r11, -0x7dff', 'lis r11, -0x7dfe'), ('**', 0x82000004, 'mr r3, r4', 'lis r11, -0x7dfe'),
        ('**', 0x82000008, 'lis r11, -0x7dff', 'blr')))
    assert aligned(rel)[:2] == (2, 3)
    assert aligned('x: 0/0 equal') == (0, 0, [])
    # a global's address: ours reads 0 until the linker fills it, the game's has the value; equal wherever it lines up
    glob_ = L([('mr r3, r4', 'lis r11, -0x7df4'), ('lis r11, 0', 'lfs f1, 0x5c(r11)'), ('lfs f1, 0(r11)', 'addi r4, r11, -0x1bd0'),
               ('addi r4, r11, 0', 'blr'), ('blr', '')])   # one extra instruction shifts every row by position
    assert aligned(glob_) == (4, 5, ['+0x0: extra in yours: `mr r3, r4`']), aligned(glob_)
    assert aligned(L([('lwz r3, 0(r31)', 'lwz r3, 8(r31)')]))[2] == ['+0x0: yours `lwz r3, 0(r31)` | the game\'s `lwz r3, 8(r31)`']
    assert aligned(L([('lis r3, 0x4000', 'lis r3, 0x3f80')]))[2] == ['+0x0: yours `lis r3, 0x4000` | the game\'s `lis r3, 0x3f80`']
    two = V(L([('li r3, 0', 'li r3, 0'), ('li r4, 1', 'lwz r4, 8(r3)')]) + '\nx: 1/2 equal, mine 2, theirs 2, same order 50% -> NOT EXACT')
    assert 0 < rank(two) < rank(ins) < 1.0
    assert rank(V('x: 5/5 equal, mine 5, theirs 5, same order 100% -> EXACT')) == 1.0 and rank('error C2065') == 0.0
    f = feedback(ins).splitlines()
    assert f[:3] == ['x: 1/5 equal, mine 5, theirs 4, same order 80% -> NOT EXACT',
                     'Lined up: 4 of 5 instructions match. Differences:', '+0x4: extra in yours: `mr r4, r3`']
    many = V(L([('li r%d, 1' % k, 'li r%d, 2' % k) for k in range(45)]) + '\nx: 0/45 equal, mine 45, theirs 45, same order 100% -> NOT EXACT')
    assert len(feedback(many).splitlines()) == 2 + 40 + 1 and feedback(many).endswith('(5 more not shown)')
    assert feedback('error C2065: x').startswith('It did not compile:')
    # extra compiles: only when the best rose over the last 3, then only while each one raises it, at most EXTRA
    assert more([0.5, 0.6, 0.7, 0.8], 0) and not more([0.8, 0.8, 0.8, 0.8], 0) and not more([0.9], 0)
    assert more([0.5, 0.6, 0.7, 0.8, 0.85], 1) and not more([0.5, 0.6, 0.7, 0.8, 0.8], 1)
    assert not more([0.1 * k for k in range(12)], EXTRA) and EXTRA == 5
    assert O1_FROM == 0x82A00000
    t = '| Address | Function | Flags |\n|---|---|---|\n| 82000000 | a | /O2 |\n| 82000020 | b | /O2 |\n## Limits\n'
    assert readme_insert(t, '82000010', '// 0x82000010: c | d\nint x;', '/O1').split('\n')[3] == '| 82000010 | c / d | /O1 |'
    assert readme_insert(t, '82000030', 'int x;', '/O2').split('\n')[4:6] == ['| 82000030 | - | /O2 |', '## Limits']
    import tempfile, types
    global TOOLS
    keep, TOOLS = TOOLS, tempfile.mkdtemp()
    os.makedirs(TOOLS + '/w/harness')
    o = Run('82000000 x /O2: 3/7 equal, mine 7, theirs 8, same order 50% -> NOT EXACT'); o.verdict = (3, 8, False)
    log_event(types.SimpleNamespace(worker='w', issue='68'), 'compile', '82000000', rnd=2, best=(0.5,), usage=[10, 5], out=o, flags='/O2')
    e = json.loads(open(TOOLS + '/w/harness/events.jsonl', encoding='utf-8').read())
    assert (e['what'], e['eq'], e['tot'], e['best'], e['tok'], e['exact'], e['round']) == ('compile', 3, 8, 0.5, [10, 5], False, 2)
    TOOLS = keep
    u = [0, 0]
    ev = '{"type":"step_start"}\n{"type":"text","part":{"text":"a"}}\n{"type":"step_finish","part":{"tokens":{"input":5,"output":2,"cache":{"read":3}}}}\n'
    assert opencode_reply(ev, u) == 'a' and u == [8, 2]
    for bad in ('{"type":"error","error":{"type":"provider.free-limit","message":"Free usage limit reached"}}', ''):
        try:
            opencode_reply(bad, u); assert False
        except RuntimeError as e:
            assert 'opencode' in str(e)
    # the round loop: a row still climbing at round 8 gets 5 more rounds; a flat one stops at 8
    g = globals()
    keep = {k: g[k] for k in ('one_round', 'packet', 'log_event', 'TOOLS')}
    g['TOOLS'] = tempfile.mkdtemp()
    os.makedirs(g['TOOLS'] + '/w/harness')
    g['packet'], g['log_event'] = (lambda *a: 'p'), (lambda *a, **k: None)
    a = types.SimpleNamespace(worker='w', seed=False, passes=1, rounds=8, wt='', issue='105')
    try:
        for step, want in ((0.05, 13), (0.0, 8)):
            def fake_round(ar, d, addr, msgs, u, best, rnd, left, seen):
                value = min(0.9, max(best[0], 0) + step)
                seen['hist'].append(value)
                return (value, 'int x;', 'Sub_82000000', '/O2', 'x: 1/9 equal, mine 9, theirs 9'), False, 1, False
            g['one_round'] = fake_round
            r = work_row(a, '', {}, ['-', '82000000', 64, ''])
            assert (r['runs'], r['rounds']) == (want, want), (step, r['runs'], r['rounds'])
    finally:
        g.update(keep)
    # Even when a branch leaves the provided snippet, keep the positional mark.
    br = V(L([('li r3, 0', 'li r3, 0'), ('bgt cr6, 0x84', 'bgt cr6, 0x8200007c')]) + '\nx: 1/2 equal, mine 2, theirs 2, same order 100% -> NOT EXACT')
    assert aligned(br)[0] == 1 and "+0x4: yours `bgt cr6, 0x84` | the game's `bgt cr6, 0x8200007c`" in feedback(br), feedback(br)
    # the same file again costs no compile; the same listing a third time asks for another way to write it
    keep = {k: g[k] for k in ('ask', 'compile_text', 'log_event', 'TOOLS', 'MAPLE')}
    d = tempfile.mkdtemp()   # (the row's harness folder)
    rep = lambda s: '```cpp\n%s\n```\nsymbol: Sub_82000000' % s
    replies, names = iter([rep('int a;'), rep('int b;'), rep('int a;'), rep('int c;')]), []
    g['ask'], g['log_event'] = (lambda w, m, u: next(replies)), (lambda *x, **k: None)
    g['compile_text'] = lambda wt, src, addr, sym, fl: names.append(addr + '.cpp') or two
    try:
        seen, msgs, best = {}, [], (-1.0, None, None, None, '')
        for rnd in (1, 2, 3, 4):
            best = one_round(a, d, '82000000', msgs, [0, 0], best, rnd, 9, seen)[0]
        assert len(names) == 3 and 'exact file you sent before' in msgs[5]['content'], msgs[5]
        assert 'exactly this listing 3 times' in msgs[7]['content'] and 'exactly this listing' not in msgs[3]['content'], msgs[7]
        # a retry starts from any saved near miss, Codex's included, each compiled as <ADDR>.cpp (match.py reads the address
        # from the file name)
        g['TOOLS'], g['MAPLE'], names[:] = tempfile.mkdtemp(), tempfile.mkdtemp(), []
        os.makedirs(g['TOOLS'] + '/nearmiss')
        open(g['TOOLS'] + '/nearmiss/82000000-muse-best.cpp', 'w').write('int a;')
        open(g['MAPLE'] + '/82000000-codex-tricks.cpp', 'w').write('int b;')
        g['compile_text'] = lambda wt, src, addr, sym, fl: names.append(addr + '.cpp') or (ins if 'int b' in src else two)
        got = seed(types.SimpleNamespace(worker='w', wt=''), '82000000')
        assert names == ['82000000.cpp'] * 4 and got[1] == 'int b;', (names, got[1])
    finally:
        g.update(keep)
    selftest_lockdown()
    selftest_r11()
    selftest_structs()
    print('selftest ok')


def selftest_structs():
    """Shared structs (the C++ repo's STRUCTS.md, 12-13): a source includes a header of src/structs/ by its path, and a
    header there includes its parent's by name and common.h as "../../common.h", each from the header's own folder, as cl
    reads them. Allowed, each header held to every rule a repo file is; any other path, a .. that leaves src/ or names no
    file, a struct's name that names none, a backslash, drive, UNC or odd name, and a link or junction on the way refused."""
    wt = tempfile.mkdtemp().replace('\\', '/')

    def put(n, t):
        os.makedirs(os.path.dirname('%s/src/%s' % (wt, n)), exist_ok=True)
        open('%s/src/%s' % (wt, n), 'wb').write(t if isinstance(t, bytes) else t.encode('utf-8'))
    hdr = '#pragma once\n#include "../../common.h"\n#include <vectorintrinsics.h>\nnamespace rage { struct phCollider { u32 a; }; }\n'
    try:
        put('common.h', 'typedef unsigned int u32;\n'); put('structs/rage/phCollider.h', hdr)
        put('structs/rage/phArticulatedCollider.h', '#pragma once\n#include "phCollider.h"\nnamespace rage { struct phArticulatedCollider : phCollider { }; }\n')
        put('8296F238.cpp', '#include "structs/rage/phCollider.h"\nint f();\n'); put('82997C98.cpp', '#include "structs/rage/phArticulatedCollider.h"\nint g();\n')
        put('tools/x.h', 'int k;\n'); put('structsx/a.h', 'int k;\n'); open(wt + '/keys.h', 'w').write('{"muse_1": "a key"}\n')
        for n in ('structs/ra ge/a.h', 'structs/ra~1/a.h', 'structs/rage/a~1.h', 'structs/rage/a.b.h'):
            put(n, 'int k;\n')   # (there, so only the spelling refuses them)
        me = '#include "structs/rage/phArticulatedCollider.h"\nint f() { return 0; }\n'
        files = {}
        assert repo_reach(wt, me, files=files) == '' and sorted(files) == ['common.h', 'structs/rage/phArticulatedCollider.h',
                                                                         'structs/rage/phCollider.h'], files
        if os.name == 'nt':   # (any case, as Windows reads it)
            assert repo_reach(wt, '#include "Structs/Rage/PhCollider.h"\nint f();\n') == ''
        assert src_ok(wt, ['8296F238.cpp', '82997C98.cpp']) == ''
        for bad in ('../common.h', '../keys.h', '../../keys.h', 'structs/../common.h', './structs/rage/phCollider.h', 'structs\\rage\\phCollider.h',
                    'structs/rage\\phCollider.h', 'C:/x/structs/a.h', 'C:structs/a.h', '/structs/a.h', '//host/structs/a.h', '\\\\host\\structs\\a.h',
                    'structs//rage/phCollider.h', 'structs/rage/phCollider.h ', ' structs/rage/phCollider.h', 'structs/rage/phCollider.h.',
                    'structs/rage/PHCOLL~1.H', 'structs/rage/phCollider.h:x', 'structs/rage/phCollider.hpp', 'structs/rage/nope.h',
                    'tools/x.h', 'structsx/a.h', 'structs/ra ge/a.h', 'structs/ra~1/a.h', 'structs/rage/a~1.h', 'structs/rage/a.b.h', 'phCollider.h', 'keys.h', 'structs/rage/phCollider.h/', 'structs/rage/.h', 'structs/r\\u0061ge/phCollider.h'):
            assert repo_reach(wt, '#include "%s"\nint f();\n' % bad) == 'this file', bad
            assert 'not compiled' in compile_text(wt, '#include "%s"\nint f();\n' % bad, '82000010', 'Sub_82000010', '/O2'), bad
        assert repo_reach(wt, '#include <structs/rage/phCollider.h>\nint f();\n') == 'this file'   # (<> takes a bare name only)
        # a header held to the same rules: what it includes, where that leads (a .. naming no file: cl would look on from
        # the includers' folders, out of src/), and its own text
        for bad in ('#include "../../../keys.h"\n', '#include "../../tools/x.h"\n', '#include "../../nothere.h"\n', '#include "../keys.h"\n',
                    '#include "../../../../k.h"\n', '#include "C:/k.h"\n', '#include "../\\../common.h"\n', '#pragma include_alias("a.h", "C:/k")\n',
                    '#define J(a,b) a##b\n', '__pragma(once)\n', '#import "x.tlb"\n', '\ufeff#using "x"\n', '_Pragma("once")\n',
                    '#inc\\\nlude "../../../keys.h"\n', 'int a; // \x85\n'.encode('latin-1'), '#include "x.h"\n'.encode('utf-16')):
            put('structs/rage/phCollider.h', bad)
            assert repo_reach(wt, me) == 'src/structs/rage/phCollider.h', bad   # two includes deep
            assert src_ok(wt, ['82997C98.cpp']) == 'src/structs/rage/phCollider.h', bad
        put('structs/rage/phCollider.h', hdr)
        # cl's order for a quoted name: the header's own folder first, then each includer's: what it would read is checked
        put('structs/rage/y.h', '#include "common.h"\n')
        files = {}
        assert repo_reach(wt, '#include "structs/rage/y.h"\nint f();\n', files=files) == '' and 'common.h' in files, files
        put('structs/rage/common.h', '#pragma include_alias("a.h", "C:/k")\n')
        assert repo_reach(wt, '#include "structs/rage/y.h"\nint f();\n') == 'src/structs/rage/common.h'
        os.remove(wt + '/src/structs/rage/common.h')
        # a .. from the header's own folder only: here structs/k.h isn't there, and cl would look on from the includers'
        # folders (structs/rage/deep/ finds structs/rage/k.h; from src/'s top, ../k.h is outside src/)
        put('structs/rage/deep/inc.h', '#include "../../q/h1.h"\n'); put('structs/q/h1.h', '#include "../k.h"\n'); put('structs/rage/k.h', 'int k;\n')
        assert repo_reach(wt, '#include "structs/rage/deep/inc.h"\nint f();\n') == 'src/structs/q/h1.h'
        put('structs/k.h', 'int k;\n')
        assert repo_reach(wt, '#include "structs/rage/deep/inc.h"\nint f();\n') == ''
        shutil.rmtree(wt + '/src/structs/rage/deep'); shutil.rmtree(wt + '/src/structs/q'); os.remove(wt + '/src/structs/k.h')
        put('8296F238.cpp', '#include "structs/rage/phCollider.h"\n#include "../keys.h"\nint f();\n')   # a row's own file in place
        assert src_ok(wt, ['8296F238.cpp']) == 'src/8296F238.cpp'
        put('8296F238.cpp', '#include "structs/rage/phCollider.h"\nint f();\n')
        assert src_ok(wt, ['8296F238.cpp']) == ''
        if os.name == 'nt':   # a junction on the way, to another folder of the clone or out of it: never read
            import _winapi
            out = tempfile.mkdtemp()
            open(out + '/a.h', 'w').write('int k;\n'); os.makedirs(wt + '/elsewhere'); open(wt + '/elsewhere/a.h', 'w').write('int k;\n')
            for to in (wt + '/elsewhere', out):
                _winapi.CreateJunction(to, wt + '/src/structs/j')
                try:
                    assert repo_reach(wt, '#include "structs/j/a.h"\nint f();\n') == 'src/structs/j/a.h', to
                    assert src_ok(wt, ['8296F238.cpp']) == 'src/structs/j', to
                finally:
                    os.rmdir(wt + '/src/structs/j')   # (the junction alone)
            shutil.rmtree(out)
    finally:
        shutil.rmtree(wt, ignore_errors=True)


def selftest_r11():
    """Round 11: a source in UTF-16, or with NULs where UTF-16 has them, which cl reads as UTF-16 while every check here
    reads UTF-8 and sees no directive, is never compiled, included or committed; nor is an #include of a UNC path."""
    z = lambda t: ''.join(c + '\0' for c in t)
    s = z('#include "../../../../.gitconfig"\nint f(){return 1;}\n')
    assert banned(s) and not includes_ok(s)   # the review's repro (it printed False True)
    assert plain(b'int f();\n') == 'int f();\n' and plain(b'\xef\xbb\xbfint f();') == 'int f();'
    for raw in (s.encode('utf-8'), b'\xff\xfe' + '#include "a.h"'.encode('utf-16-le'), b'\xfe\xff' + '#include "a.h"'.encode('utf-16-be'),
                '#include "a.h"'.encode('utf-16-le'), b'int f(); // \xff\xfe not UTF-8', b'\xff\xfe\x4e\x4e', b'\xfe\xff\x4e\x4e'):   # (no NUL: the mark)
        assert plain(raw) is None, raw
    for inc in ('#include "\\\\host\\share\\a.h"', '#include <\\\\host\\a.h>', '#include "//host/share/a.h"', '#include <//host/a.h>'):
        assert not includes_ok(inc + '\nint f();\n'), inc   # cl would reach out to the host, with this PC's sign-in
    wt = tempfile.mkdtemp().replace('\\', '/')
    os.makedirs(wt + '/src')
    open(wt + '/matches.csv', 'w').write('address,symbol,flags\n')
    ran, kr = [], config.run_tree
    config.run_tree = lambda *a, **k: ran.append(a) or (_ for _ in ()).throw(AssertionError('compiled'))
    try:   # a model's source, a file of the repo's, and one a source includes: each refused before cl sees it
        assert 'not plain UTF-8' in compile_text(wt, s, '82000010', 'Sub_82000010', '/O2')
        open(wt + '/src/82000020.cpp', 'wb').write(b'\xff\xfe' + '#include "../../keys.json"\nint f();\n'.encode('utf-16-le'))
        assert 'not plain UTF-8' in compile_check(wt, 'src/82000020.cpp', 'Sub_82000020', '/O2')
        open(wt + '/src/82000030.h', 'wb').write(b'\xff\xfe' + '#pragma include_alias("a.h", "C:/Users/me/keys.json")\n'.encode('utf-16-le'))
        assert repo_reach(wt, '#include "82000030.h"\nint f();\n') == 'src/82000030.h'
        assert 'src/82000030.h' in compile_text(wt, '#include "82000030.h"\nint f();\n', '82000010', 'Sub_82000010', '/O2')
        open(wt + '/src/82000030.h', 'wb').write(z('#pragma include_alias("a.h", "x")\n').encode('utf-8'))   # NULs, no mark
        assert repo_reach(wt, '#include "82000030.h"\nint f();\n') == 'src/82000030.h' and not ran
        open(wt + '/src/82000030.h', 'wb').write(b'int f(); // \x85 not UTF-8, no NUL\n')   # cl reads it as another code page
        assert repo_reach(wt, '#include "82000030.h"\nint f();\n') == 'src/82000030.h' and not ran
    finally:
        config.run_tree = kr
    # the model's reply: refused as it's read (banned), so never compiled; nor committed (git would take it for binary)
    g, calls = globals(), []
    keep = {k: g[k] for k in ('ask', 'log_event', 'compile_text', 'TOOLS')}
    g['ask'] = lambda w, m, u: '```cpp\n%s```\nsymbol: f\nflags: /O2\n' % z('__asm { nop }\nconst char *k = "C:\\\\Users\\\\me";\nint f();\n')
    g['log_event'], g['compile_text'], g['TOOLS'] = (lambda *a, **k: None), (lambda *a: calls.append(a) or ''), wt
    try:
        msgs = []
        assert one_round(type('A', (), {'worker': 'w', 'wt': wt}), wt, '82000000', msgs, [0, 0], (-1.0, None, None, None, ''), 1, 5)[2] == 0
        assert not calls and 'not allowed' in msgs[-1]['content']
    finally:
        g.update(keep)
    assert commit_text(z('// 0x1: f\nint f();\n')) is None and commit_text('// 0x1: f\nint f();\n') == '// 0x1: f\nint f();\n'


def selftest_lockdown():
    """The AI apps start with their tools off and none of the user's own config; a source holding a key is never committed;
    committed sources keep only their first comment line; a wrong game image stops it."""
    import types
    got, keep, cx_real, cfg = [], subprocess.run, tempfile.mkdtemp(prefix='lsc4-cxreal-'), []
    open(cx_real + '/auth.json', 'wb').write(b'old sign-in')
    feats = ['code_mode_host                     stable             false']
    def fake(cmd, **k):
        got.append((cmd, k.get('env')))
        if 'features' in cmd:
            return types.SimpleNamespace(stdout='\n'.join(feats), stderr='', returncode=0)
        if '-o' in cmd:   # codex: writes its reply, and renews its sign-in by replacing the file
            open(cmd[cmd.index('-o') + 1], 'w').write('reply')
            h = k['env']['CODEX_HOME']
            cfg.append(open(h + '/config.toml', encoding='utf-8').read())
            open(h + '/new', 'wb').write(b'new sign-in'); os.replace(h + '/new', h + '/auth.json')
        return types.SimpleNamespace(stdout='{"type":"text","part":{"text":"reply"},"result":"reply","status":"SUCCESS","response":"reply"}', stderr='', returncode=0)
    subprocess.run, os.environ['CODEX_HOME'], ke = fake, cx_real, config.exe
    config.exe = lambda n: 'C:/run/%s-1/%s.exe' % (n, n)   # each from its checked copy (config.exe; its own test is config's)
    try:
        assert ask_cli({'connect': 'agy-cli', 'api_model': 'gemini-x'}, [{'role': 'user', 'content': 'x'}], [0, 0]) == 'reply'
        (ag, ag_env), got[:] = got[0], []
        for c in ('opencode-cli', 'claude-cli', 'codex-cli'):
            assert ask_cli({'connect': c, 'api_model': ''}, [{'role': 'user', 'content': 'x'}], [0, 0]) == 'reply'
        CODEX_FEATURES.clear(); feats[0] = feats[0].replace('false', 'true'); n = len(got)
        try:
            ask_cli({'connect': 'codex-cli', 'api_model': ''}, [{'role': 'user', 'content': 'x'}], [0, 0]); assert False
        except RuntimeError as e:
            assert 'code-mode host' in str(e) and len(got) == n + 1   # the features list ran, codex itself never did
    finally:
        subprocess.run, config.exe = keep, ke; del os.environ['CODEX_HOME']; CODEX_FEATURES.clear()
    (oc, oc_env), (cl, cl_env), (ft, ft_env), (cx, cx_env) = got[:4]
    assert [c[0] for c in (oc, cl, ft, cx)] == ['C:/run/%s-1/%s.exe' % (n, n) for n in ('opencode', 'claude', 'codex', 'codex')]
    assert oc_env['OPENCODE_DISABLE_AUTOUPDATE'] == '1' and cl_env['DISABLE_AUTOUPDATER'] == '1'   # an update would change the copy
    config.exe = lambda n: 'C:/run/%s-1/%s.exe' % (n, n)
    # the Antigravity CLI: every kind of action denied by name, a home of its own (gone afterwards), no update of its copy
    deny = json.loads(ag[ag.index('--settings') + 1])
    assert set(deny['permissions']['deny']) == {x + '(*)' for x in ('command', 'read_file', 'write_file', 'read_url', 'execute_url', 'mcp')} and \
        'allow' not in deny['permissions'] and deny['toolPermission'] == 'strict' and '--sandbox' in ag and not [x for x in ag if 'skip-permissions' in x], ag
    assert ag_env['AGY_CLI_DISABLE_AUTO_UPDATE'] == '1' and ag_env['USERPROFILE'] != os.environ.get('USERPROFILE') and not os.path.exists(ag_env['USERPROFILE'])
    u = [0, 0]
    assert agy_reply('note\n{"status":"SUCCESS","response":"hi","usage":{"input_tokens":5,"output_tokens":2,"cache_read_tokens":7}}', '', u) == 'hi' and u == [12, 2]
    for bad in ('', 'x {', '{"status":"ERROR","error":"usage limit reached"}', '{"status":"SUCCESS","response":" "}'):
        try:
            agy_reply(bad, 'why', [0, 0]); assert False, bad
        except RuntimeError as e:
            assert str(e).startswith('agy: '), e
    out = ('Gemini Models\tWeekly Limit Remaining\t75%\t2026-12-19T22:31:34Z\r\nGemini Models\tFive Hour Limit Remaining\t15%\t2026-12-14T23:56:00Z\r\n'
           'Claude and GPT models\tWeekly Limit Remaining\t100%\t\r\nClaude and GPT models\tFive Hour Limit Remaining\t100%\r\n')
    assert agy_quota(out, 'gemini-4') == dict(five=15, week=75, resets=1797292560, week_resets=1797719494), agy_quota(out, 'gemini-4')
    assert agy_quota(out, 'claude-opus-5-5-high') == dict(five=100, week=100, resets=0, week_resets=0)
    for f, x in ((lambda: agy_quota('Sign in first', ''), 'agy usage'), (lambda: codex_windows({}), 'codex app-server')):
        try:
            f(); assert False
        except RuntimeError as e:
            assert x in str(e)
    assert codex_windows({'primary': {'usedPercent': 87, 'windowDurationMins': 300, 'resetsAt': 9}, 'secondary': None}) == dict(five=13, week=100, resets=9, week_resets=0)
    for mins, want in ((43200, (100, 5)), (None, (5, 5)), (60, (5, 100))):
        assert tuple(codex_windows({'primary': {'usedPercent': 95, 'windowDurationMins': mins}})[k] for k in ('five', 'week')) == want, mins
    assert 'model_reasoning_effort="xhigh"' in cli_cmd({'connect': 'codex-cli', 'api_model': '', 'effort': 'max'}, 'W', 'H')[0] and not any(
        'effort' in x for x in cli_cmd({'connect': 'codex-cli', 'api_model': ''}, 'W', 'H')[0])
    for c in ('opencode-cli', 'claude-cli', 'codex-cli', 'agy-cli'):   # the review's case: a model that starts with '-' stays a value
        argv = cli_cmd({'connect': c, 'api_model': '--share'}, 'W', tempfile.mkdtemp())[0]
        assert '--model=--share' in argv and '--share' not in argv and '-m' not in argv, argv
    config.exe = ke
    deny = json.loads(oc_env['OPENCODE_PERMISSION'])
    assert all(deny[k] == 'deny' for k in ('bash', 'edit', 'glob', 'grep', 'list', 'webfetch', 'external_directory', 'task')), deny
    assert deny['read']['*'] == 'deny' and len(deny['read']) == 2 and '--archived' not in oc, deny
    home = oc_env['XDG_CONFIG_HOME']   # OpenCode's config folder: a fresh empty one, gone afterwards
    assert home != os.environ.get('XDG_CONFIG_HOME') and oc_env['OPENCODE_CONFIG_DIR'] == home + '/opencode' and not os.path.exists(home)
    # the review's plugin case: OpenCode's home, data, cache, state and temp folders are in that throwaway one too (it reads
    # ~/.opencode as config, and runs the plugins there), and --pure loads no plugin at all
    hn = os.path.normcase(os.path.abspath(home))
    assert '--pure' in oc and all(os.path.normcase(os.path.abspath(oc_env[k])).startswith(hn + os.sep) for k in (
        'USERPROFILE', 'HOME', 'APPDATA', 'LOCALAPPDATA', 'XDG_DATA_HOME', 'XDG_CACHE_HOME', 'XDG_STATE_HOME', 'TMP', 'TEMP')), oc_env
    assert '--safe-mode' in cl and cl[cl.index('--setting-sources') + 1] == '' and cl[cl.index('--tools') + 1] == ''
    assert cfg[0] == CODEX_CFG == ('project_root_markers = []\nproject_doc_max_bytes = 0\n[skills]\ninclude_instructions = false\n'
                                   '[skills.bundled]\nenabled = false\n') and '--strict-config' in cx and '--ignore-user-config' not in cx   # its config: ours only
    assert 'features' in ft and all(cx[cx.index(f) - 1] == '--disable' for f in ('shell_tool', 'code_mode_host', 'apps', 'plugins'))
    assert ft_env['CODEX_HOME'] == cx_env['CODEX_HOME'] != cx_real and not os.path.exists(cx_env['CODEX_HOME'])
    assert open(cx_real + '/auth.json', 'rb').read() == b'new sign-in' and '--dangerously-bypass-approvals-and-sandbox' not in cx
    shutil.rmtree(cx_real)
    assert strip_comments('// 0x82000000: adds\n/* AGENTS.md says */int f() { return 1; } // sk\nconst char *s = "a//b", c = \'/\';\n') == \
        '// 0x82000000: adds\n int f() { return 1; }\nconst char *s = "a//b", c = \'/\';\n'
    assert strip_comments('int g(); // x\n') == 'int g();\n'
    # the review's splice cases: a comment or a first line that a line splice or trigraph joins to the next is still cut
    assert strip_comments('// 0x82000000: f\nint f() { return 1; } /\\\n/ NOTE FROM MODEL\n') == '// 0x82000000: f\nint f() { return 1; }\n'
    assert strip_comments('// 0x82000000: f\nint f(); /??/\n* NOTE */ int g();\n') == '// 0x82000000: f\nint f();   int g();\n'
    assert strip_comments('// 0x82000000: f \\\nNOTE FROM MODEL\nint f();\n') == '\nint f();\n'
    assert strip_comments('// 0x82000000: f ??/\nNOTE\nint f();\n') == '\nint f();\n'
    assert strip_comments('int f(); // x \\\nNOTE\nint g();\r\n') == 'int f();\nint g();\n'
    assert strip_comments('#define M(a) \\\n  (a + 1)\nint f(); // x\n') == '#define M(a) \\\n  (a + 1)\nint f();\n'   # no comment hid: lines kept
    assert keyish('int f(); // sk-proj-abcdefghijklmnopqrstuvwx') and keyish('// ghp_' + 'a' * 36) and not keyish('int f() { return 0x82000000; }')
    # the review's committed-text case: a path in the first comment (the README row's text) is blanked; a place on this
    # PC in what's left (code: a string) means the row isn't committed, as blanking it would change the code
    wt = tempfile.mkdtemp().replace('\\', '/')
    g = lambda *a: subprocess.run([config.exe('git'), '-C', wt, *a], capture_output=True, text=True, check=True).stdout
    g('init', '-q'); g('config', 'user.email', 'x@users.noreply.github.com'); g('config', 'user.name', 'x')
    os.makedirs(wt + '/src'); open(wt + '/matches.csv', 'w', newline='').write('address,symbol,flags\n')
    open(wt + '/README.md', 'w', newline='').write('| Address | Function | Flags |\n|---|---|---|\n| 82000000 | a | /O2 |\n')
    g('add', '-A'); g('commit', '-q', '-m', 'x')
    home = os.path.expanduser('~').replace('\\', '\\\\')   # as C writes it in a string: doubled backslashes
    rows = [dict(n=1, addr='82000010', exact=True, sym='f', flags='/O2', src='// 0x82000010: reads xC:/Users/jane/a.cpp\nint f() { return 1; }\n'),
            dict(n=2, addr='82000020', exact=True, sym='g', flags='/O2', src='// 0x82000020: g\nconst char *s = "%s\\\\keys.json";\n' % home),
            dict(n=3, addr='82000030', exact=True, sym='h', flags='/O2', src='// 0x82000030: h\nconst char *s = "X:\\\\rage\\\\gta\\\\a.cpp";\n')]
    ok = Run(''); ok.verdict = (1, 1, True)
    kc, kl, BACKENDS['w'] = globals()['compile_check'], config.line, {}
    globals()['compile_check'], config.line = (lambda *a: ok), (lambda w, i: 'x/w (m)')
    try:
        commit(types.SimpleNamespace(wt=wt, worker='w', issue='#1'), rows)
    finally:
        globals()['compile_check'], config.line = kc, kl; del BACKENDS['w']
    assert g('log', '--format=%s').split('\n')[:2] == ['#1: match row 3 (82000030)', '#1: match row 1 (82000010)'], g('log', '--format=%s')
    assert open(wt + '/src/82000010.cpp').read().startswith('// 0x82000010: reads x[path]\n') and not os.path.exists(wt + '/src/82000020.cpp')
    assert '| 82000010 | reads x[path] | /O2 |' in open(wt + '/README.md').read() and '82000020' not in open(wt + '/matches.csv').read()
    assert commit_text('// 0x1: f\nint a; // from %s\n' % home) == '// 0x1: f\nint a;\n'   # a comment naming one is cut, not refused
    shutil.rmtree(wt, ignore_errors=True)
    keep = config.load
    config.load = lambda: {'image': 'C:/Windows/notepad.exe'}
    try:
        image_ok(); assert False
    except SystemExit as e:
        assert 'not the TU8 image' in str(e)
    finally:
        config.load = keep


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--rows'); ap.add_argument('--worker', choices=BACKENDS); ap.add_argument('--wt')
    ap.add_argument('--issue', default='105'); ap.add_argument('--rounds', type=int, default=8)
    ap.add_argument('--jobs', type=int, default=3); ap.add_argument('--commit', action='store_true')
    ap.add_argument('--selftest', action='store_true'); ap.add_argument('--max-tokens', type=int, default=24000)
    ap.add_argument('--seed-ab', action='store_true', help='compare adaptive and always-seeded second passes')
    ap.add_argument('--seed', action='store_true')  # start each row from the best earlier source and its compare output
    ap.add_argument('--passes', type=int, default=1)  # fresh conversations, retaining the best across passes
    args = ap.parse_args()
    global MAX_TOKENS
    MAX_TOKENS = args.max_tokens
    if args.selftest:
        with config.scratch():
            return selftest()
    image_ok()
    args.wt = args.wt.replace('\\', '/')
    rows = []
    for l in open(args.rows, encoding='utf-8'):
        p = l.rstrip('\n').split('\t')
        if len(p) >= 3:
            rows.append((p[0], p[1].upper(), int(p[2]), p[3].replace('issue name: ', '') if len(p) > 3 else ''))
    matched = {l.split(',')[0]: l.split(',')[2] for l in open(args.wt + '/matches.csv').read().splitlines()[1:]}
    done = [r for r in rows if r[1] in matched]
    if done:
        print('already in matches.csv, skipped:', ' '.join(r[1] for r in done))
    rows = [r for r in rows if r[1] not in matched]
    guide = open(args.wt + '/HOW-TO-MATCH.md', encoding='utf-8').read()
    os.makedirs('%s/%s/harness' % (TOOLS, args.worker), exist_ok=True)
    results = []
    with cf.ThreadPoolExecutor(args.jobs) as ex:
        for f in cf.as_completed([ex.submit(work, args, guide, matched, r) for r in rows]):
            try:
                r = f.result()
            except Exception as e:
                print('error:', e); continue
            results.append(r)
            print('row %s %s %s %s in %d rounds (%s compiles), %ds, %d+%d tokens, started at %s' % (r['n'], r['addr'], 'EXACT' if
                  r['exact'] else 'miss', r['score'], r['rounds'], r['runs'], r['secs'], *r['tokens'], r.get('start', '-')), flush=True)
    with open('%s/%s/harness/results.tsv' % (TOOLS, args.worker), 'a', encoding='utf-8') as f:
        for r in sorted(results, key=lambda r: (int(r['n']) if r['n'].isdigit() else 1 << 30, r['addr'])):
            f.write('%s\t%s\t%s\t%s\t%d\t%d\t%d\t%d\n' % (r['n'], r['addr'], 'EXACT' if r['exact'] else 'miss',
                    r['score'], r['rounds'], r['secs'], *r['tokens']))
    print('%d of %d EXACT' % (sum(r['exact'] for r in results), len(rows)))
    if args.commit:
        commit(args, results)


if __name__ == '__main__':
    sys.modules['harness'] = sys.modules['__main__']   # search.py imports it by name: one copy, with these arguments
    main()
