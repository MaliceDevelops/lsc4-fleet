"""What a reply's C++ may hold before it is compiled or committed: no inline asm, odd escapes, trigraphs or
line splices that hide code, #includes only of the repo's own headers inside it (never a path out of it), no ## pasting but
main's one known line."""
import hashlib, os, posixpath, re
from functools import lru_cache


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


# A model's #include is one of what the C++ repo's own sources use: an XDK header by bare name in <>, "common.h",
# another source by its address ("8221CA08.cpp"), or a shared struct's header in src/structs/ (STRUCTS.md:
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
    A quoted name other than TOP's, or a path, must lead to a file in src/structs/ or src/shared/ (or, with .., to one of TOP's at
    src/'s top): a shared struct's header (STRUCTS.md). One with .. must lead from src's own folder to a file that's
    there: else cl would look for it from the includers' folders next, and from src/'s top that's outside src/."""
    seen, files = set() if seen is None else seen, {} if files is None else files
    s = spliced(src)
    # ##: a macro of the repo's could paste __pragma together
    if not includes_ok(src) or re.search(r'__pragma|_Pragma' + '|##' * (not own), s) or own and not pastes_ok(s):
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
        if m.group(2) and not (rel.lower().startswith(('structs/', 'shared/')) or TOP.fullmatch(rel)):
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


REPO_BAD = ("has an #include the fleet doesn't allow (a path outside src/structs or src/shared, #import or include_alias), __pragma, _Pragma "
            "or a ## paste that could make one, or isn't plain UTF-8 text")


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
            # its own folder, then src/'s top, where cl looks next: every row's .cpp is there
            dirs = tuple(dict.fromkeys((posixpath.dirname(rel[4:]), '')))
            if bad := repo_reach(wt, text, rel, seen, own=rel.lower() in own, dirs=dirs):
                return bad
    return ''


def real(wt, rel):
    """Whether wt/rel, followed through every link and junction, is wt/rel itself: none on its way down from wt (a
    junction in src/ to another folder of the clone included, which neither os.path.islink nor being inside wt shows)."""
    return os.path.normcase(os.path.realpath(wt + '/' + rel)) == os.path.normcase(os.path.join(real_root(wt), *rel.split('/')))


@lru_cache(maxsize=64)
def real_root(wt):
    return os.path.realpath(wt)
