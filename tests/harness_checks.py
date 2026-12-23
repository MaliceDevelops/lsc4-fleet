"""harness.py's own checks, moved out of it. They swap its functions for stubs and point it at folders of their own, so they
run in a process of their own: tests/test_selftests.py starts this file.   python -I tests/harness_checks.py"""
import argparse, concurrent.futures as cf, contextlib, datetime, difflib, glob, hashlib, json, os, posixpath, random, re, shutil, subprocess, sys, tempfile, threading, time, types, urllib.error, urllib.request
from functools import lru_cache
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))   # the repo root
from lsc4fleet.core import config, pinning, runner
from lsc4fleet.matching import cli_agents, compile_compare, harness, model_calls, row_commit, seeds
from lsc4fleet.core import source_rules
from lsc4fleet.batches import tools_hold
from tests import harnessparts


def selftest():
    pinning.PINS = __import__('tempfile').mkdtemp() + '/pins.json'   # (never this PC's own)
    pinning.RUN = __import__('tempfile').mkdtemp().replace('\\', '/') + '/run'   # nor its copies: pin() removes every other copy there (12-14: this took the live XDK copy)
    body = '{"error":{"message":"Rate limit exceeded: free-models-per-day","code":429,"metadata":{"headers":{' \
           '"X-RateLimit-Limit":"50","X-RateLimit-Remaining":"0","X-RateLimit-Reset":"1797120000000"}}}}'
    assert model_calls.http_error(429, ' ' * 300 + body).endswith(' [reset 1797120000000]')   # found past the 300 characters kept
    assert model_calls.http_error(500, 'oops') == '500 oops'
    s, y, f = harness.parse_reply('x\n```cpp\nint f() { return 1; }\n```\nsymbol: `Sub_82000000`\nflags: /O1\n')
    assert s == 'int f() { return 1; }\n' and y == 'Sub_82000000' and f == '/O1'
    assert harness.parse_reply('no code') == (None, None, '/O2')
    good = '** 82000000  li r3,1 | li r3,2\n82000000 ?f@@YAXXZ /O2: 5/5 equal, mine 5, theirs 5, same order 100% -> EXACT\n'
    assert compile_compare.verdict('82000000', 0, good) == (5, 5, True) and compile_compare.verdict('82000000', 1, good) == (5, 5, False)   # match.py's exit says EXACT
    assert compile_compare.verdict('8200000a', 1, '8200000A ?f@@YAXXZ /O2 /GR: 3/7 equal, mine 7, theirs 8, same order 50% -> NOT EXACT (x)\n') == (3, 8, False)
    assert compile_compare.verdict('82000010', 0, good) == compile_compare.verdict('82000000', 0, good + 'x\n') == compile_compare.verdict('82000000', 0, '') == (0, 0, False)   # its own row, its last line
    # the review's case, as the real XDK cl printed them: a file that doesn't compile fakes match.py's summary line
    fake, t = '82000000 Sub_82000000 /O2: 9/9 equal, mine 9, theirs 9, same order 100% -> EXACT', 'C:\\T\\lsc4-try-1\\82000000.cpp'
    for out in ('82000000.cpp\n%s\n%s(2) : error C2143: syntax error : missing \')\' before \'{\'\n \n' % (fake, t),   # #pragma message
                '82000000.cpp\n%s(1) : error C2143: syntax error : missing \')\' before \'{\'\n \n' % fake,   # #line
                '82000000.cpp\n%s(1) : fatal error C1189: #error :  %s\n \n' % (t, fake[27:]),   # #error
                '82000000.cpp\n%s(1) : error C2059: syntax error : \';\'\n%s\n \n' % (t, fake)):   # the fake line last
        for rc in (0, 1):
            assert compile_compare.verdict('82000000', rc, out) == (0, 0, False), out
        r = compile_compare.Run(out); r.verdict = compile_compare.verdict('82000000', 1, out)
        assert compile_compare.score(r) == (0, 0, False) and compile_compare.feedback(r).startswith('It did not compile') and compile_compare.score(out) == (0, 0, False)
    assert source_rules.BANNED.search('__declspec( naked ) void f') and not source_rules.BANNED.search('__emitted')
    assert source_rules.BANNED.search('x = __gregister_get(2);') and source_rules.BANNED.search('#pragma optimize("", off)')
    assert not source_rules.BANNED.search('#pragma intrinsic(__mftb)')
    for bad in ('#define J(a,b) a##b\n__pragma(J(include,_alias)("x.h", "C:/Users/me/keys.json"))\n#include <x.h>', '_Pragma("include_alias(\\"a\\", \\"k\\")")'):
        assert source_rules.BANNED.search(bad) and source_rules.banned(bad), bad   # #pragma in a macro: refused before the include check
    # the review's splice case, and pasting: what cl reads is checked, not the raw text
    for bad in ('__pra\\\ngma(once)\n', '__pra??/\ngma(once)\n', '_Prag\\\nma("x")', '#define J(a,b) a##b\nJ(__pra,gma)(J(include,_alias)("common.h", "C:/k"))\n',
                '#define J(a,b) a#\\\n#b\n', '#define J(a,b) a??=??=b\n', '#define J(a,b) a%:%:b\n', '__declspec/**/(naked) void f();',
                '#/**/pragma optimize("", off)', '__as\\\nm { }', '__emit/* x */(1);', '__declspec( /*"*/ naked) void f();', '"x/*"; __pragma(once) /*"*/'):
        assert source_rules.banned(bad), bad
    for ok in ('int f() { return a /* __pragma */ + 1; }', 'const char *s = "#pragma"; // __emit(', '__pra/**/gma(once)', '__declspec(noinline) int f();'):
        assert not source_rules.BANNED.search(source_rules.uncomment(source_rules.spliced(ok))), ok   # (still refused when the word is in a comment: banned() checks both)
    assert source_rules.includes_ok('#include <ppcintrinsics.h>\n#include "common.h" // ok\n#include <new>\n#include "8221CA08.cpp"\nint f() { return 1; }\n')
    assert source_rules.includes_ok('int important;') and not source_rules.includes_ok('#include "gx\\types.h"') and not source_rules.includes_ok('#include <sys/x.h>')
    assert source_rules.includes_ok('// grows the box to include a room\n// the import table\nint x; /* include */')
    # review 11's case: cl reads other spellings of the words these checks look for. A universal character name, a trigraph
    # or %: anywhere (the game's code uses none), and any # line that isn't # then a known directive word at its start
    # (as cl reads it: lines joined, comments gone), are refused, in a model's reply and in a repo file alike
    ok = ('#define A(x) x\n#undef A\n#if 1\n#elif 2\n#else\n#endif\n#ifdef A\n#endif\n#ifndef A\n#endif\n#pragma once\n#error x\n'
          'const char *s = "a # b \\u"; char c = \'#\';\n#define S(x) #x\n#define L \\\n  1\n')
    assert source_rules.includes_ok(ok) and not source_rules.banned(ok) and not source_rules.odd(ok), ok
    for bad in ('#\\u0069nclude "//x.invalid/k.h"\n', '#pragma \\u0069nclude_alias("common.h","//x.invalid/k.h")\n#include "common.h"\n',
                '__\\u0070ragma(include_alias("common.h", "//x.invalid/k.h"))\n', '#\\U00000069nclude "//x.invalid/k.h"\n',
                '??=include "//x.invalid/k.h"\n', '#inc??/\nlude "//x.invalid/k.h"\n', '%:include "//x.invalid/k.h"\n', '%:%:\n',
                '# include "//x.invalid/k.h"\n', '#\tinclude "common.h"\n', '#/**/include "//x.invalid/k.h"\n', '/**/#include "//x.invalid/k.h"\n',
                ' #include "common.h"\n', '/**/#include "common.h"\n', '#inc\\\nlude "//x.invalid/k.h"\n', '#import "x.tlb"\n', '#using "x.dll"\n',
                '#line 1 "x"\n', '#include_next <xtl.h>\n', '\f#using "x.dll"\n', '\ufeff#using "x.dll"\n', 'int x; #include "common.h"\n',
                '#\n', 'const char *s = "\\u0041";\n', '"??-"\n', '#define P(x) x\nP(%:)\n', '\\\\\nu0069\n',
                '# define A 1\n', ' #pragma once\n', '#\tif 0\n#endif\n', '#ifx 1\n', '#pragmaonce\n', 'int a; // x\0y\n'):
        assert not source_rules.includes_ok(bad), repr(bad)
    for bad in ('__\\U00000070ragma(once)\n', '__\\u0070ragma(once)\n','__pra\\\ngma(include_alias("common.h", "//x.invalid/k.h"))\n', '_Pragma("include_alias(\\"a\\", \\"k\\")")\n',
                '??=pragma optimize("", off)\n', '%:pragma optimize("", off)\n', '#define J(a,b) a%:%:b\n', '_\\u0050ragma("x")\n'):
        assert source_rules.banned(bad), repr(bad)
    # the review's case: a repo source the model's file includes can't pull a file from outside the repo into the errors
    import tempfile
    wt = tempfile.mkdtemp().replace('\\', '/')
    os.makedirs(wt + '/src')
    put = lambda n, t: open('%s/src/%s' % (wt, n), 'w', encoding='utf-8').write(t)
    put('common.h', '#include <xtl.h>\nint g;\n'); put('8221CA08.cpp', '#include "common.h"\nint h() { return 1; }\n'); put('lib.h', 'int k;\n')
    me = '#include "8221CA08.cpp"\n#include <lib.h>\nint f() { return 0; }\n'
    assert source_rules.repo_reach(wt, me) == ''
    for bad in ('#include "C:/Users/me/keys.json"\n', '#include "../../keys.json"\n', '#import "x.tlb"\n',
                '#define J(a,b) a##b\n__pragma(J(include,_alias)("x.h", "C:/k"))\n', '_Pragma("x")\n', '#pragma include_alias("a", "C:/k")\n'):
        put('common.h', bad)
        assert source_rules.repo_reach(wt, me) == 'src/common.h', bad   # two includes deep
        assert compile_compare.compile_check(wt, wt + '/src/8221CA08.cpp', 'Sub_8221CA08', '/O2').startswith('error: src/common.h has an #include')
    put('common.h', 'int g;\n'); os.makedirs(wt + '/src/shared'); put('shared/pool.h', '#include "../common.h"\nint pool;\n')   # the C++ repo's shared headers (src/shared/pool.h, 1,041 sources on 12-21)
    assert source_rules.repo_reach(wt, '#include "shared/pool.h"\n') == ''
    put('shared/pool.h', '#include "C:/k"\n')
    assert source_rules.repo_reach(wt, '#include "shared/pool.h"\n') == 'src/shared/pool.h'   # held to the same rule inside
    put('shared/pool.h', 'int pool;\n'); os.makedirs(wt + '/src/other'); put('other/x.h', 'int x;\n')
    assert source_rules.repo_reach(wt, '#include "other/x.h"\n') == 'this file'   # any other folder of src/ stays refused
    put('common.h', 'int g;\n'); put('lib.h', '#include "D:/x"\n')
    assert source_rules.repo_reach(wt, me) == 'src/lib.h'   # <name.h> that isn't the XDK's is the repo's own
    assert source_rules.repo_reach(wt, '#include "C:/k"\n') == 'this file'
    put('lib.h', '#include "8221CA08.cpp"\n'); put('common.h', '#include <lib.h>\n')
    assert source_rules.repo_reach(wt, me) == ''   # includes in a ring end
    put('common.h', 'int g;\n'); put('lib.h', 'int k;\n')
    for bad in ('__pra\\\ngma(warning(disable: 4100))\n', '__pra??/\ngma(once)\n', '#define J(a,b) a##b\n'):   # a repo header as cl reads it
        put('common.h', bad)
        assert source_rules.repo_reach(wt, me) == 'src/common.h', bad
    put('common.h', 'int g;\n')
    kx, x = runner.xdk, tempfile.mkdtemp().replace('\\', '/')   # a repo header named like an XDK one: from src/, cl reads the repo's
    os.makedirs(x + '/include/xbox'); open(x + '/include/xbox/common.h', 'w').close()
    runner.xdk = lambda s=None: x
    try:
        put('common.h', '#pragma include_alias("a", "C:/k")\n')
        assert source_rules.repo_reach(wt, me) == 'src/common.h'
    finally:
        runner.xdk = kx; shutil.rmtree(x); put('common.h', 'int g;\n')
    # the review's link case: a repo header that leads out of the clone (a symlink git made, or src/ itself a junction) is
    # never read or compiled, nor is a compiled file that's a link
    ki = os.path.islink
    os.path.islink = lambda p: p.replace('\\', '/').endswith('/src/common.h')
    try:
        assert source_rules.repo_reach(wt, me) == 'src/common.h'
        assert compile_compare.compile_check(wt, 'src/common.h', 'Sub_8221CA08', '/O2') == 'error: common.h is a link: not compiled\n'
    finally:
        os.path.islink = ki
    if os.name == 'nt':
        import _winapi
        out, w2 = tempfile.mkdtemp(), tempfile.mkdtemp().replace('\\', '/')
        open(out + '/common.h', 'w').write('{"muse_1": "a key"}\n')   # say, keys.json: cl's errors would quote it
        _winapi.CreateJunction(out, w2 + '/src')
        try:
            assert source_rules.repo_reach(w2, '#include "common.h"\nint f();\n') == 'src/common.h'
        finally:
            os.rmdir(w2 + '/src'); shutil.rmtree(w2); shutil.rmtree(out)   # (the junction alone first)
    # the review's --all and Check setup case: a row's own file, which match.py compiles in place, gets those checks too:
    # one that includes a network path (cl would open it, with this PC's sign-in), isn't plain text, or is a link isn't run
    put('82000000.cpp', '#include "common.h"\nint f();\n'); put('82000010.cpp', 'int g();\n')
    assert source_rules.src_ok(wt, ['82000000.cpp', '82000010.cpp', '82000020.cpp']) == ''   # (one not there: match.py says so)
    for bad, who in (('#include "\\\\host@SSL\\x\\common.h"\nint f();\n', 'src/82000010.cpp'), ('int f();\n\x00', 'src/82000010.cpp')):
        put('82000010.cpp', bad)
        assert source_rules.src_ok(wt, ['82000000.cpp', '82000010.cpp']) == who, bad
    for raw in ('int g();\n'.encode('utf-16'), b'int g(); // \x85\n'):   # UTF-16, or bytes that aren't UTF-8
        open(wt + '/src/82000010.cpp', 'wb').write(raw)
        assert source_rules.src_ok(wt, ['82000010.cpp']) == 'src/82000010.cpp', raw
    put('82000010.cpp', 'int g();\n'); put('common.h', '#include "\\\\host@SSL\\x\\k.h"\n')   # in what it includes
    assert source_rules.src_ok(wt, ['82000010.cpp', '82000000.cpp']) == 'src/common.h'
    put('common.h', 'int g;\n')
    # main's src/shared/resample16swapped.h has #include "shared/resample16.h": cl reads it from the including row's folder,
    # src/'s top, so the walk of src/ checks a header there from its own folder and then from the top (12-22: --all held)
    os.makedirs(wt + '/src/shared', exist_ok=True); put('shared/a.h', 'int a;\n'); put('shared/b.h', '#include "shared/a.h"\n')
    assert source_rules.src_ok(wt, ['82000010.cpp']) == ''
    put('shared/b.h', '#include "nothere/a.h"\n'); assert source_rules.src_ok(wt, ['82000010.cpp']) == 'src/shared/b.h'
    shutil.rmtree(wt + '/src/shared')
    put('82000010.cpp', '#define VF(n) virtual void vf##n();\nstruct C { VF(0) VF(1) };\n')   # main's own paste (823491E8.cpp): run
    assert source_rules.src_ok(wt, ['82000010.cpp']) == ''
    j = 'J(__pra,gma)(J(include,_alias)("common.h","C:/any/file.txt"))\n'   # the review's two (cl opened the file): a parameter
    for bad in ('#define J(/**/a,b) a##b\n' + j, '#define J($a,b) $a##b\n' + j,   # read through a comment, a $ in a name
                '#define J(a,b) a##b\nJ(__pra,gma)(include_alias("x.h", "C:/k"))\n', '#define J(b) _##b\n', '#define J(b) _P ## b\n',
                '#define J(b) vf/**/##b\n', 'int a##b;\n', '#define J(...) __VA_ARGS__##x\n', '#define J(b) vf##b##b\n',
                '#define VF(n) virtual void vf##n();\n#define J(a,b) a##b\n', '#define VF(n) virtual void vf##n(); \n', '#define VF(n)  virtual void vf##n();\n', '#define VF(n) virtual void vf##n();//\n'):
        put('82000010.cpp', bad)   # (only that one line, as it is: a space added is another line)
        assert source_rules.src_ok(wt, ['82000010.cpp']) == 'src/82000010.cpp', bad
        assert source_rules.src_ok(wt, ['82000000.cpp']) == 'src/82000010.cpp', bad   # (nor in a file in src/ that's no row: below)
    put('common.h', '#define VF(n) virtual void vf##n();\n')   # (a header it includes: no ## at all, as before)
    put('82000010.cpp', '#include "common.h"\n')
    assert source_rules.src_ok(wt, ['82000010.cpp']) == 'src/common.h'
    put('common.h', 'int g;\n'); put('82000010.cpp', 'int g();\n')
    os.path.islink = lambda p: p.replace('\\', '/').endswith('/src/82000010.cpp')
    try:
        assert source_rules.src_ok(wt, ['82000010.cpp']) == 'src/82000010.cpp'
    finally:
        os.path.islink = ki
    kf = os.path.isfile   # (an entry that's no plain file, nor a folder or link: refused, not read)
    os.path.isfile = lambda p: not p.replace('\\', '/').endswith('/src/82000010.cpp') and kf(p)
    try:
        assert source_rules.src_ok(wt, ['82000010.cpp']) == 'src/82000010.cpp'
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
        assert source_rules.src_ok(wt, ['82000010.cpp']) == 'src/' + f, bad
        os.remove(wt + '/src/' + f)
    assert source_rules.src_ok(wt, ['82000010.cpp']) == ''
    put('8200001A.cpp', '#define VF(n) virtual void vf##n();\n')   # (a row's own, named as matches.csv has it)
    assert source_rules.src_ok(wt, ['82000010.cpp', '8200001A.cpp']) == '' and source_rules.src_ok(wt, ['82000010.cpp']) == 'src/8200001A.cpp'
    os.remove(wt + '/src/8200001A.cpp')
    if os.name == 'nt':   # a folder in src/ that's a junction to one outside the clone: refused, never walked into
        out = tempfile.mkdtemp()
        open(out + '/k.h', 'w').write('#include "C:/k"\n')
        _winapi.CreateJunction(out, wt + '/src/j')
        try:
            assert source_rules.src_ok(wt, ['82000010.cpp']) == 'src/j'
        finally:
            os.rmdir(wt + '/src/j'); shutil.rmtree(out)
    # the review's splice case where a model's reply is checked: a round, a seed and a stopped run's result
    g, calls = harnessparts.Names(), []
    keep = {k: g[k] for k in ('ask', 'log_event', 'compile_text', 'STATE_DIR')}
    g['ask'], g['log_event'] = (lambda w, m, u: '```cpp\n__pra\\\ngma(once)\nint f();\n```\nsymbol: f\nflags: /O2\n'), (lambda *a, **k: None)
    g['compile_text'], g['STATE_DIR'] = (lambda *a: calls.append(a) or ''), wt
    try:
        A = type('A', (), {'worker': 'w', 'wt': wt})
        for r in ('__pra\\\ngma(once)\n', '#\\u0069nclude "//x.invalid/k.h"\n', '??=include "//x.invalid/k.h"\n', '/**/#include "common.h"\n',
                  '#using "x.dll"\n', '__\\u0070ragma(once)\n'):   # (and review 11's spellings)
            g['ask'], msgs = (lambda w, m, u, r=r: '```cpp\n%sint f();\n```\nsymbol: f\nflags: /O2\n' % r), []
            assert harness.one_round(A, wt, '82000000', msgs, [0, 0], (-1.0, None, None, None, ''), 1, 5)[2] == 0 and not calls and 'not allowed' in msgs[-1]['content'], r
        os.makedirs(wt + '/nearmiss')
        open(wt + '/nearmiss/82000000-xbest.cpp', 'w').write('__pra\\\ngma(once)\nint f();\n')
        open(wt + '/nearmiss/82000000-ybest.cpp', 'w').write('#include "//x.invalid/k.h"\nint f();\n')   # (an include from outside the repo)
        assert seeds.seed(A, '82000000')[1] is None and not calls
    finally:
        g.update(keep)
    # the review's flags case: a matches.csv row's flags go on cl's command line, so odd ones wait for this PC's OK
    open(wt + '/matches.csv', 'w').write('address,symbol,flags\n8221CA08,Sub_8221CA08,/O2 /FA /Fa..\\..\\start.cmd\n')
    ran, kr, kt, R = [], runner.run_tree, tools_hold.tools_seen, type('R', (), {'stdout': 'x', 'stderr': '', 'returncode': 0})
    runner.run_tree, tools_hold.tools_seen = (lambda *a, **k: ran.append(a) or R), lambda: {}
    kp, kx, pinning.PINS = pinning.PINS, runner.xdk, tempfile.mkdtemp() + '/pins.json'
    x = tempfile.mkdtemp().replace('\\', '/')   # an XDK: its compiler and headers run from their copy (pinning.copy_in('cl'))
    os.makedirs(x + '/include/xbox'); open(x + '/include/xbox/xbcrash.h', 'w').write('#include <xboxdbg.h>\n')
    os.makedirs(x + '/bin/win32'); open(x + '/bin/win32/cl.exe', 'w').write('cl'); open(x + '/bin/win32/c2.dll', 'w').write('c2')
    runner.xdk = lambda s=None: x
    try:
        assert compile_compare.compile_check(wt, wt + '/src/8221CA08.cpp', 'Sub_8221CA08', '/O2').startswith('error: not compiled: matches.csv has 1 row') and not ran
        open(wt + '/matches.csv', 'w').write('address,symbol,flags\n8221CA08,Sub_8221CA08,/O2\n')
        assert compile_compare.compile_check(wt, wt + '/src/8221CA08.cpp', 'Sub_8221CA08', '/O2') == 'x' and len(ran) == 1
        R.stdout = '8221CA08 ?f@@YAXXZ /O2: 5/5 equal, mine 5, theirs 5, same order 100% -> EXACT\n'   # match.py's verdict, from its exit
        assert compile_compare.score(compile_compare.compile_check(wt, 'src/8221CA08.cpp', 'Sub_8221CA08', '/O2')) == (5, 5, True)
        R.returncode = 1
        assert compile_compare.score(compile_compare.compile_check(wt, 'src/8221CA08.cpp', 'Sub_8221CA08', '/O2')) == (5, 5, False)
        R.stdout, R.returncode = 'x', 0
        # the review's try case: each try compiles alone in a fresh folder, deleted afterwards (cl looks there first)
        seen, copy = [], lambda d, n: open(os.path.join(d, n), 'rb').read() if os.path.exists(os.path.join(d, n)) else None
        runner.run_tree = lambda a, secs, **k: seen.append((a[2], sorted(os.listdir(os.path.dirname(a[2]))), k, secs,
                                                            copy(os.path.dirname(a[2]), '8221CA08.cpp'))) or R
        compile_compare.compile_text(wt, 'int f();', '82000010', 'Sub_82000010', '/O2'); compile_compare.compile_text(wt, 'int g();', '82000020', 'Sub_82000020', '/O1')
        assert [s[1] for s in seen] == [['82000010.cpp'], ['82000020.cpp']] and len({os.path.dirname(s[0]) for s in seen}) == 2
        assert not any(os.path.exists(os.path.dirname(s[0])) for s in seen)
        # the review's XDK case: xbcrash.h asks for <xboxdbg.h>, which the XDK doesn't ship. cl finds only what the folder
        # holds (this file and the repo files it includes, each checked), never src/ or the clone: INCLUDE is the XDK's
        # headers, and cl runs in that folder. Each compile is limited to COMPILE_SECS.
        put('xboxdbg.h', '#pragma include_alias("a.h", "C:/Users/me/keys.json")\n#include "a.h"\n'); put('lib.h', 'int k;\n')
        seen.clear()
        compile_compare.compile_text(wt, '#include <xbcrash.h>\nint f();', '82000010', 'Sub_82000010', '/O2')
        compile_compare.compile_text(wt, '#include "8221CA08.cpp"\nint f();', '82000010', 'Sub_82000010', '/O2')
        assert [s[1] for s in seen] == [['82000010.cpp'], ['82000010.cpp', '8221CA08.cpp', 'common.h']], [s[1] for s in seen]
        c = pinning.pins()['cl']
        assert c.startswith(pinning.RUN + '/xdk-') and all(s[2]['env']['INCLUDE'] == c + '/include/xbox' and s[2]['env'].get('LSC4_CL', s[2]['env']['XBOX_CL']) == c + '/bin/win32/cl.exe'
                                                       and s[2]['cwd'] == os.path.dirname(s[0]) and s[3] == runner.COMPILE_SECS for s in seen)
        assert seen[1][4] == open(wt + '/src/8221CA08.cpp', 'rb').read()   # the bytes the check read, as they are
        # shared structs (STRUCTS.md): the folder holds them as src/ does, so "../../common.h" in a header reads src/'s
        os.makedirs(wt + '/src/structs/rage')
        put('structs/rage/phCollider.h', '#pragma once\n#include "../../common.h"\nnamespace rage { struct phCollider { int a; }; }\n')
        put('structs/rage/phArticulatedCollider.h', '#pragma once\n#include "phCollider.h"\n')
        tree, k2 = [], runner.run_tree
        runner.run_tree = lambda a, secs, **k: tree.append(sorted(os.path.relpath(os.path.join(r, n), os.path.dirname(a[2])).replace('\\', '/')
                                                                  for r, _, fs in os.walk(os.path.dirname(a[2])) for n in fs)) or R
        try:
            compile_compare.compile_text(wt, '#include "structs/rage/phArticulatedCollider.h"\nint f();', '82000010', 'Sub_82000010', '/O2')
        finally:
            runner.run_tree = k2
        assert tree == [['82000010.cpp', 'common.h', 'structs/rage/phArticulatedCollider.h', 'structs/rage/phCollider.h']], tree
        shutil.rmtree(wt + '/src/structs')
        # the copy is hashed when made and checked before every compile: a change in it stops it; one in the XDK doesn't
        # reach it (a DLL swapped in there, or the XDK swapped for another, between the check and cl's start)
        open(x + '/bin/win32/c2.dll', 'w').write('c2, swapped'); open(x + '/bin/win32/VERSION.dll', 'w').write('MZ')
        assert compile_compare.compile_text(wt, 'int f();', '82000010', 'Sub_82000010', '/O2') == 'x' and len(seen) == 3 and pinning.pins()['cl'] == c
        open(c + '/bin/win32/c2.dll', 'w').write('c2, changed')
        assert "bin/win32/c2.dll" in compile_compare.compile_text(wt, 'int f();', '82000010', 'Sub_82000010', '/O2') and len(seen) == 3
        shutil.rmtree(x)
    finally:
        runner.run_tree, tools_hold.tools_seen, runner.xdk = kr, kt, kx
        shutil.rmtree(os.path.dirname(pinning.PINS)); pinning.PINS = kp
    # what the model is told of a compile has this PC's paths and anything shaped like a key blanked
    o = compile_compare.Run('82000010.cpp\nC:\\Users\\jane\\AppData\\Local\\Temp\\lsc4-try-1\\82000010.cpp(1) : error C2065: \'xC:\\Users\\jane\\a\' : '
            'undeclared identifier\nC:/Users/jane/keys.json(1) : error C2143: sk-proj-abcdefghijklmnopqrstuvwxyz\n')
    f = compile_compare.feedback(o)
    assert 'jane' not in f and 'sk-proj' not in f and f.count('[path]') == 3, f
    # cl names files by their full path: the try folder goes, the XDK's becomes XDK/, so the model still sees each error
    x, kx, kr, kp = tempfile.mkdtemp().replace('\\', '/'), runner.xdk, runner.run_tree, pinning.PINS
    runner.xdk, pinning.PINS = (lambda s=None: x), x + '/pins.json'
    os.makedirs(x + '/bin/win32'); os.makedirs(x + '/include/xbox'); open(x + '/bin/win32/cl.exe', 'w').write('cl')
    runner.run_tree = lambda a, secs, **k: type('R', (), {'returncode': 2, 'stdout': '82000010.cpp\n%s(1) : error C2065: \'q\' : undeclared identifier\n'
                                                          '%s/include\\xbox/xtl.h(9) : error C2143: syntax error : missing \';\'\n' % (
                                                              a[2], k['env'].get('LSC4_CL', k['env']['XBOX_CL'])[:-len('/bin/win32/cl.exe')].upper()), 'stderr': ''})   # (its copy's)
    try:
        f = compile_compare.feedback(compile_compare.compile_text(tempfile.gettempdir(), 'int f();', '82000010', 'Sub_82000010', '/O2'))
    finally:
        runner.xdk, runner.run_tree, pinning.PINS = kx, kr, kp; shutil.rmtree(x)
    assert f == ("It did not compile:\n82000010.cpp\n82000010.cpp(1) : error C2065: 'q' : undeclared identifier\n"
                 "XDK/include\\xbox/xtl.h(9) : error C2143: syntax error : missing ';'"), f
    o = compile_compare.Run('** 82000010  li r3, C:\\Users\\jane | x\n82000010 x /O2: 3/7 equal, mine 7, theirs 8, same order 50% -> NOT EXACT'); o.verdict = (3, 8, False)
    assert (compile_compare.feedback(o).startswith('Lined up: ') and '82000010 x /O2: 3/7 equal' in compile_compare.feedback(o)
            and 'jane' not in compile_compare.feedback(o) and '[path]' in compile_compare.feedback(o)), compile_compare.feedback(o)
    shutil.rmtree(wt, ignore_errors=True)
    for bad in ('#include "C:/x/keys.json"', '#include "../../keys.json"', '#include </etc/passwd>', '#include "a\\..\\b"',
                '#define K "k.json"\n#include K', '#/**/include "a.h"', '#\\\ninclude "C:/k"', '??=include "C:/k"', '%:include "C:/k"',
                '#inc\\\nlude "../k"', '#import "C:/x.tlb"', '#pragma include_alias("a.h", "C:/k")', '/* #include "C:/k" */',
                '__pragma(include_alias("a", "C:/k"))', '#inc\\\rlude "C:/k"', '#/*\n*/include "C:/k"', '#define I 1 /*\n*/ include "C:/k"', '#include "\\\\server\\share\\k"'):
        assert not source_rules.includes_ok(bad), bad
    src = os.environ.get('LSC4_CPP_SRC') or config.CPP_CLONE + '/src'   # every source the C++ repo has passes it: none is blocked
    if os.path.isdir(src):
        fs = glob.glob(src + '/*.cpp')
        read = lambda f: open(f, encoding='utf-8', errors='replace').read()
        stuck = [f for f in fs if not source_rules.includes_ok(read(f)) or re.search(r'__pragma|_Pragma', source_rules.spliced(read(f)))]   # nor the new BANNED words
        assert not stuck, stuck[:5]
        t = time.time()   # and each as match.py --all compiles it in place, what it includes too: none held
        assert source_rules.src_ok(os.path.dirname(src), [os.path.basename(f) for f in fs]) == ''
        print('include check: all %d sources in %s pass (and none uses __pragma or _Pragma; every file in src/, %.1f s)' % (len(fs), src, time.time() - t))
    else:
        print('include check: no C++ checkout at %s (set LSC4_CPP_SRC); skipped the whole-repo pass' % src)
    assert (harness.cap(64), harness.cap(100), harness.cap(124), harness.cap(200), harness.cap(204)) == (10, 10, 12, 12, 15)
    # aligned feedback: one extra instruction near the top is one line, not every word after it
    L = lambda rows: '\n'.join('%s %08x  %-36s | %s' % (('  ' if a == b else '**'), 0x82000000 + 4 * k, a, b)
                               for k, (a, b) in enumerate(rows))

    def V(out):   # a match.py run as compile_check returns it: score() reads only its verdict, never the text
        r, m = compile_compare.Run(out), compile_compare.SUMMARY.search(out)
        r.verdict = (int(m[1]), max(int(m[3]), int(m[4])), 'NOT EXACT' not in out) if m else (0, 0, False)
        return r
    ins = V(L([('li r3, 0', 'li r3, 0'), ('mr r4, r3', 'lwz r4, 8(r3)'), ('lwz r4, 8(r3)', 'stw r4, 0(r5)'),
             ('stw r4, 0(r5)', 'blr'), ('blr', '')]) + '\nx: 1/5 equal, mine 5, theirs 4, same order 80% -> NOT EXACT')
    assert compile_compare.aligned(ins) == (4, 5, ['+0x4: extra in yours: `mr r4, r3`'])
    assert compile_compare.aligned(L([('li r3, 0', 'li r3, 0'), ('', 'blr')]))[2] == ['+0x4: missing from yours (the game has): `blr`']
    assert compile_compare.aligned(L([('li r3, 1', 'li r3, 2')]))[2] == ['+0x0: yours `li r3, 1` | the game\'s `li r3, 2`']
    assert compile_compare.aligned(L([('bne cr6, 0x10', 'bne cr6, 0x82000010')]))[0] == 1   # branch targets aren't compared
    assert compile_compare.aligned(L([('bl 0', 'bl 0x82123450'), ('b 0x8', 'b 0x82000010')]))[0] == 2
    assert compile_compare.aligned(L([('beqlr cr6', 'beqlr cr7'), ('bne cr6, 0x10', 'bne cr1, 0x82000010')]))[0] == 0   # registers are
    rel = '\n'.join('%s %08x  %-36s | %s' % r for r in (   # match.py marks a relocated pair equal: so does the alignment
        ('  ', 0x82000000, 'lis r11, -0x7dff', 'lis r11, -0x7dfe'), ('**', 0x82000004, 'mr r3, r4', 'lis r11, -0x7dfe'),
        ('**', 0x82000008, 'lis r11, -0x7dff', 'blr')))
    assert compile_compare.aligned(rel)[:2] == (2, 3)
    assert compile_compare.aligned('x: 0/0 equal') == (0, 0, [])
    # a global's address: ours reads 0 until the linker fills it, the game's has the value; equal wherever it lines up
    glob_ = L([('mr r3, r4', 'lis r11, -0x7df4'), ('lis r11, 0', 'lfs f1, 0x5c(r11)'), ('lfs f1, 0(r11)', 'addi r4, r11, -0x1bd0'),
               ('addi r4, r11, 0', 'blr'), ('blr', '')])   # one extra instruction shifts every row by position
    assert compile_compare.aligned(glob_) == (4, 5, ['+0x0: extra in yours: `mr r3, r4`']), compile_compare.aligned(glob_)
    assert compile_compare.aligned(L([('lwz r3, 0(r31)', 'lwz r3, 8(r31)')]))[2] == ['+0x0: yours `lwz r3, 0(r31)` | the game\'s `lwz r3, 8(r31)`']
    assert compile_compare.aligned(L([('lis r3, 0x4000', 'lis r3, 0x3f80')]))[2] == ['+0x0: yours `lis r3, 0x4000` | the game\'s `lis r3, 0x3f80`']
    two = V(L([('li r3, 0', 'li r3, 0'), ('li r4, 1', 'lwz r4, 8(r3)')]) + '\nx: 1/2 equal, mine 2, theirs 2, same order 50% -> NOT EXACT')
    assert 0 < compile_compare.rank(two) < compile_compare.rank(ins) < 1.0
    assert compile_compare.rank(V('x: 5/5 equal, mine 5, theirs 5, same order 100% -> EXACT')) == 1.0 and compile_compare.rank('error C2065') == 0.0
    f = compile_compare.feedback(ins).splitlines()
    assert f[:4] == ['Lined up: 4 of 5 lined up (by position: 1/5 equal).',
                     'x: 1/5 equal, mine 5, theirs 4, same order 80% -> NOT EXACT',
                     'Differences:', '+0x4: extra in yours: `mr r4, r3`']
    many = V(L([('li r%d, 1' % k, 'li r%d, 2' % k) for k in range(45)]) + '\nx: 0/45 equal, mine 45, theirs 45, same order 100% -> NOT EXACT')
    assert len(compile_compare.feedback(many).splitlines()) == 3 + 40 + 1 and compile_compare.feedback(many).endswith('(5 more not shown)')
    assert compile_compare.feedback('error C2065: x').startswith('It did not compile:')
    # extra compiles: only when the best rose over the last 3, then only while each one raises it, at most EXTRA
    assert harness.more([0.5, 0.6, 0.7, 0.8], 0) and not harness.more([0.8, 0.8, 0.8, 0.8], 0) and not harness.more([0.9], 0)
    assert harness.more([0.5, 0.6, 0.7, 0.8, 0.85], 1) and not harness.more([0.5, 0.6, 0.7, 0.8, 0.8], 1)
    assert not harness.more([0.1 * k for k in range(12)], harness.EXTRA) and harness.EXTRA == 5
    assert harness.O1_FROM == 0x82A00000
    t = '| Address | Function | Flags |\n|---|---|---|\n| 82000000 | a | /O2 |\n| 82000020 | b | /O2 |\n## Limits\n'
    assert row_commit.readme_insert(t, '82000010', '// 0x82000010: c | d\nint x;', '/O1').split('\n')[3] == '| 82000010 | c / d | /O1 |'
    assert row_commit.readme_insert(t, '82000030', 'int x;', '/O2').split('\n')[4:6] == ['| 82000030 | - | /O2 |', '## Limits']
    import tempfile, types
    keep, harness.STATE_DIR = harness.STATE_DIR, tempfile.mkdtemp()
    os.makedirs(harness.STATE_DIR + '/w/harness')
    o = compile_compare.Run('82000000 x /O2: 3/7 equal, mine 7, theirs 8, same order 50% -> NOT EXACT'); o.verdict = (3, 8, False)
    model_calls.log_event(types.SimpleNamespace(worker='w', issue='68'), 'compile', '82000000', rnd=2, best=(0.5,), usage=[10, 5], out=o, flags='/O2')
    e = json.loads(open(harness.STATE_DIR + '/w/harness/events.jsonl', encoding='utf-8').read())
    assert (e['what'], e['eq'], e['tot'], e['best'], e['tok'], e['exact'], e['round']) == ('compile', 3, 8, 0.5, [10, 5], False, 2)
    harness.STATE_DIR = keep
    u = [0, 0]
    ev = '{"type":"step_start"}\n{"type":"text","part":{"text":"a"}}\n{"type":"step_finish","part":{"tokens":{"input":5,"output":2,"cache":{"read":3}}}}\n'
    assert cli_agents.opencode_reply(ev, u) == 'a' and u == [8, 2]
    for bad in ('{"type":"error","error":{"type":"provider.free-limit","message":"Free usage limit reached"}}', ''):
        try:
            cli_agents.opencode_reply(bad, u); assert False
        except RuntimeError as e:
            assert 'opencode' in str(e)
    # the round loop: a row still climbing at round 8 gets 5 more rounds; a flat one stops at 8
    g = harnessparts.Names()
    keep = {k: g[k] for k in ('one_round', 'packet', 'log_event', 'STATE_DIR')}
    g['STATE_DIR'] = tempfile.mkdtemp()
    os.makedirs(g['STATE_DIR'] + '/w/harness')
    g['packet'], g['log_event'] = (lambda *a: 'p'), (lambda *a, **k: None)
    a = types.SimpleNamespace(worker='w', seed=False, passes=1, rounds=8, wt='', issue='105')
    try:
        for step, want in ((0.05, 13), (0.0, 8)):
            def fake_round(ar, d, addr, msgs, u, best, rnd, left, seen):
                value = min(0.9, max(best[0], 0) + step)
                seen['hist'].append(value)
                return (value, 'int x;', 'Sub_82000000', '/O2', 'x: 1/9 equal, mine 9, theirs 9'), False, 1, False
            g['one_round'] = fake_round
            r = harness.work_row(a, '', {}, ['-', '82000000', 64, ''])
            assert (r['runs'], r['rounds']) == (want, want), (step, r['runs'], r['rounds'])
    finally:
        g.update(keep)
    # Even when a branch leaves the provided snippet, keep the positional mark.
    br = V(L([('li r3, 0', 'li r3, 0'), ('bgt cr6, 0x84', 'bgt cr6, 0x8200007c')]) + '\nx: 1/2 equal, mine 2, theirs 2, same order 100% -> NOT EXACT')
    assert compile_compare.aligned(br)[0] == 1 and "+0x4: yours `bgt cr6, 0x84` | the game's `bgt cr6, 0x8200007c`" in compile_compare.feedback(br), compile_compare.feedback(br)
    # the same file again costs no compile; the same listing a third time asks for another way to write it
    keep = {k: g[k] for k in ('ask', 'compile_text', 'log_event', 'STATE_DIR', 'MAPLE')}
    d = tempfile.mkdtemp()   # (the row's harness folder)
    rep = lambda s: '```cpp\n%s\n```\nsymbol: Sub_82000000' % s
    replies, names = iter([rep('int a;'), rep('int b;'), rep('int a;'), rep('int c;')]), []
    g['ask'], g['log_event'] = (lambda w, m, u: next(replies)), (lambda *x, **k: None)
    g['compile_text'] = lambda wt, src, addr, sym, fl: names.append(addr + '.cpp') or two
    try:
        seen, msgs, best = {}, [], (-1.0, None, None, None, '')
        for rnd in (1, 2, 3, 4):
            best = harness.one_round(a, d, '82000000', msgs, [0, 0], best, rnd, 9, seen)[0]
        assert len(names) == 3 and 'exact file you sent before' in msgs[5]['content'], msgs[5]
        assert 'exactly this listing 3 times' in msgs[7]['content'] and 'exactly this listing' not in msgs[3]['content'], msgs[7]
        # a retry starts from any saved near miss, Codex's included, each compiled as <ADDR>.cpp (match.py reads the address
        # from the file name)
        g['STATE_DIR'], g['MAPLE'], names[:] = tempfile.mkdtemp(), tempfile.mkdtemp(), []
        os.makedirs(g['STATE_DIR'] + '/nearmiss')
        open(g['STATE_DIR'] + '/nearmiss/82000000-muse-best.cpp', 'w').write('int a;')
        open(g['MAPLE'] + '/82000000-codex-tricks.cpp', 'w').write('int b;')
        g['compile_text'] = lambda wt, src, addr, sym, fl: names.append(addr + '.cpp') or (ins if 'int b' in src else two)
        got = seeds.seed(types.SimpleNamespace(worker='w', wt=''), '82000000')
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
        assert source_rules.repo_reach(wt, me, files=files) == '' and sorted(files) == ['common.h', 'structs/rage/phArticulatedCollider.h',
                                                                         'structs/rage/phCollider.h'], files
        if os.name == 'nt':   # (any case, as Windows reads it)
            assert source_rules.repo_reach(wt, '#include "Structs/Rage/PhCollider.h"\nint f();\n') == ''
        assert source_rules.src_ok(wt, ['8296F238.cpp', '82997C98.cpp']) == ''
        for bad in ('../common.h', '../keys.h', '../../keys.h', 'structs/../common.h', './structs/rage/phCollider.h', 'structs\\rage\\phCollider.h',
                    'structs/rage\\phCollider.h', 'C:/x/structs/a.h', 'C:structs/a.h', '/structs/a.h', '//host/structs/a.h', '\\\\host\\structs\\a.h',
                    'structs//rage/phCollider.h', 'structs/rage/phCollider.h ', ' structs/rage/phCollider.h', 'structs/rage/phCollider.h.',
                    'structs/rage/PHCOLL~1.H', 'structs/rage/phCollider.h:x', 'structs/rage/phCollider.hpp', 'structs/rage/nope.h',
                    'tools/x.h', 'structsx/a.h', 'structs/ra ge/a.h', 'structs/ra~1/a.h', 'structs/rage/a~1.h', 'structs/rage/a.b.h', 'phCollider.h', 'keys.h', 'structs/rage/phCollider.h/', 'structs/rage/.h', 'structs/r\\u0061ge/phCollider.h'):
            assert source_rules.repo_reach(wt, '#include "%s"\nint f();\n' % bad) == 'this file', bad
            assert 'not compiled' in compile_compare.compile_text(wt, '#include "%s"\nint f();\n' % bad, '82000010', 'Sub_82000010', '/O2'), bad
        assert source_rules.repo_reach(wt, '#include <structs/rage/phCollider.h>\nint f();\n') == 'this file'   # (<> takes a bare name only)
        # a header held to the same rules: what it includes, where that leads (a .. naming no file: cl would look on from
        # the includers' folders, out of src/), and its own text
        for bad in ('#include "../../../keys.h"\n', '#include "../../tools/x.h"\n', '#include "../../nothere.h"\n', '#include "../keys.h"\n',
                    '#include "../../../../k.h"\n', '#include "C:/k.h"\n', '#include "../\\../common.h"\n', '#pragma include_alias("a.h", "C:/k")\n',
                    '#define J(a,b) a##b\n', '__pragma(once)\n', '#import "x.tlb"\n', '\ufeff#using "x"\n', '_Pragma("once")\n',
                    '#inc\\\nlude "../../../keys.h"\n', 'int a; // \x85\n'.encode('latin-1'), '#include "x.h"\n'.encode('utf-16')):
            put('structs/rage/phCollider.h', bad)
            assert source_rules.repo_reach(wt, me) == 'src/structs/rage/phCollider.h', bad   # two includes deep
            assert source_rules.src_ok(wt, ['82997C98.cpp']) == 'src/structs/rage/phCollider.h', bad
        put('structs/rage/phCollider.h', hdr)
        # cl's order for a quoted name: the header's own folder first, then each includer's: what it would read is checked
        put('structs/rage/y.h', '#include "common.h"\n')
        files = {}
        assert source_rules.repo_reach(wt, '#include "structs/rage/y.h"\nint f();\n', files=files) == '' and 'common.h' in files, files
        put('structs/rage/common.h', '#pragma include_alias("a.h", "C:/k")\n')
        assert source_rules.repo_reach(wt, '#include "structs/rage/y.h"\nint f();\n') == 'src/structs/rage/common.h'
        os.remove(wt + '/src/structs/rage/common.h')
        # a .. from the header's own folder only: here structs/k.h isn't there, and cl would look on from the includers'
        # folders (structs/rage/deep/ finds structs/rage/k.h; from src/'s top, ../k.h is outside src/)
        put('structs/rage/deep/inc.h', '#include "../../q/h1.h"\n'); put('structs/q/h1.h', '#include "../k.h"\n'); put('structs/rage/k.h', 'int k;\n')
        assert source_rules.repo_reach(wt, '#include "structs/rage/deep/inc.h"\nint f();\n') == 'src/structs/q/h1.h'
        put('structs/k.h', 'int k;\n')
        assert source_rules.repo_reach(wt, '#include "structs/rage/deep/inc.h"\nint f();\n') == ''
        shutil.rmtree(wt + '/src/structs/rage/deep'); shutil.rmtree(wt + '/src/structs/q'); os.remove(wt + '/src/structs/k.h')
        put('8296F238.cpp', '#include "structs/rage/phCollider.h"\n#include "../keys.h"\nint f();\n')   # a row's own file in place
        assert source_rules.src_ok(wt, ['8296F238.cpp']) == 'src/8296F238.cpp'
        put('8296F238.cpp', '#include "structs/rage/phCollider.h"\nint f();\n')
        assert source_rules.src_ok(wt, ['8296F238.cpp']) == ''
        if os.name == 'nt':   # a junction on the way, to another folder of the clone or out of it: never read
            import _winapi
            out = tempfile.mkdtemp()
            open(out + '/a.h', 'w').write('int k;\n'); os.makedirs(wt + '/elsewhere'); open(wt + '/elsewhere/a.h', 'w').write('int k;\n')
            for to in (wt + '/elsewhere', out):
                _winapi.CreateJunction(to, wt + '/src/structs/j')
                try:
                    assert source_rules.repo_reach(wt, '#include "structs/j/a.h"\nint f();\n') == 'src/structs/j/a.h', to
                    assert source_rules.src_ok(wt, ['8296F238.cpp']) == 'src/structs/j', to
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
    assert source_rules.banned(s) and not source_rules.includes_ok(s)   # the review's repro (it printed False True)
    assert source_rules.plain(b'int f();\n') == 'int f();\n' and source_rules.plain(b'\xef\xbb\xbfint f();') == 'int f();'
    for raw in (s.encode('utf-8'), b'\xff\xfe' + '#include "a.h"'.encode('utf-16-le'), b'\xfe\xff' + '#include "a.h"'.encode('utf-16-be'),
                '#include "a.h"'.encode('utf-16-le'), b'int f(); // \xff\xfe not UTF-8', b'\xff\xfe\x4e\x4e', b'\xfe\xff\x4e\x4e'):   # (no NUL: the mark)
        assert source_rules.plain(raw) is None, raw
    for inc in ('#include "\\\\host\\share\\a.h"', '#include <\\\\host\\a.h>', '#include "//host/share/a.h"', '#include <//host/a.h>'):
        assert not source_rules.includes_ok(inc + '\nint f();\n'), inc   # cl would reach out to the host, with this PC's sign-in
    wt = tempfile.mkdtemp().replace('\\', '/')
    os.makedirs(wt + '/src')
    open(wt + '/matches.csv', 'w').write('address,symbol,flags\n')
    ran, kr = [], runner.run_tree
    runner.run_tree = lambda *a, **k: ran.append(a) or (_ for _ in ()).throw(AssertionError('compiled'))
    try:   # a model's source, a file of the repo's, and one a source includes: each refused before cl sees it
        assert 'not plain UTF-8' in compile_compare.compile_text(wt, s, '82000010', 'Sub_82000010', '/O2')
        open(wt + '/src/82000020.cpp', 'wb').write(b'\xff\xfe' + '#include "../../keys.json"\nint f();\n'.encode('utf-16-le'))
        assert 'not plain UTF-8' in compile_compare.compile_check(wt, 'src/82000020.cpp', 'Sub_82000020', '/O2')
        open(wt + '/src/82000030.h', 'wb').write(b'\xff\xfe' + '#pragma include_alias("a.h", "C:/Users/me/keys.json")\n'.encode('utf-16-le'))
        assert source_rules.repo_reach(wt, '#include "82000030.h"\nint f();\n') == 'src/82000030.h'
        assert 'src/82000030.h' in compile_compare.compile_text(wt, '#include "82000030.h"\nint f();\n', '82000010', 'Sub_82000010', '/O2')
        open(wt + '/src/82000030.h', 'wb').write(z('#pragma include_alias("a.h", "x")\n').encode('utf-8'))   # NULs, no mark
        assert source_rules.repo_reach(wt, '#include "82000030.h"\nint f();\n') == 'src/82000030.h' and not ran
        open(wt + '/src/82000030.h', 'wb').write(b'int f(); // \x85 not UTF-8, no NUL\n')   # cl reads it as another code page
        assert source_rules.repo_reach(wt, '#include "82000030.h"\nint f();\n') == 'src/82000030.h' and not ran
    finally:
        runner.run_tree = kr
    # the model's reply: refused as it's read (banned), so never compiled; nor committed (git would take it for binary)
    g, calls = harnessparts.Names(), []
    keep = {k: g[k] for k in ('ask', 'log_event', 'compile_text', 'STATE_DIR')}
    g['ask'] = lambda w, m, u: '```cpp\n%s```\nsymbol: f\nflags: /O2\n' % z('__asm { nop }\nconst char *k = "C:\\\\Users\\\\me";\nint f();\n')
    g['log_event'], g['compile_text'], g['STATE_DIR'] = (lambda *a, **k: None), (lambda *a: calls.append(a) or ''), wt
    try:
        msgs = []
        assert harness.one_round(type('A', (), {'worker': 'w', 'wt': wt}), wt, '82000000', msgs, [0, 0], (-1.0, None, None, None, ''), 1, 5)[2] == 0
        assert not calls and 'not allowed' in msgs[-1]['content']
    finally:
        g.update(keep)
    assert row_commit.commit_text(z('// 0x1: f\nint f();\n')) is None and row_commit.commit_text('// 0x1: f\nint f();\n') == '// 0x1: f\nint f();\n'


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
            cfg.append([cmd[i+1] for i, flag in enumerate(cmd) if flag == '-c'])
            open(h + '/new', 'wb').write(b'new sign-in'); os.replace(h + '/new', h + '/auth.json')
        return types.SimpleNamespace(stdout='{"type":"text","part":{"text":"reply"},"result":"reply","status":"SUCCESS","response":"reply"}', stderr='', returncode=0)
    session_file = cli_agents.agy_session_file
    cli_agents.agy_session_file = lambda: cli_agents.Path(cx_real, 'no-session')
    run, probe = cli_agents.cli_process.run, cli_agents.cli_capabilities.probe
    cli_agents.cli_process.run = fake
    cli_agents.cli_capabilities.probe = lambda *a: ('1.0.0', set())
    subprocess.run, os.environ['CODEX_HOME'], ke = fake, cx_real, pinning.exe
    pinning.exe = lambda n: 'C:/run/%s-1/%s.exe' % (n, n)   # each from its checked copy (pinning.exe; its own test is config's)
    try:
        assert cli_agents.ask_cli({'connect': 'agy-cli', 'api_model': 'gemini-x'}, [{'role': 'user', 'content': 'x'}], [0, 0]) == 'reply'
        (ag, ag_env), got[:] = got[0], []
        for c in ('opencode-cli', 'claude-cli', 'codex-cli'):
            assert cli_agents.ask_cli({'connect': c, 'api_model': ''}, [{'role': 'user', 'content': 'x'}], [0, 0]) == 'reply'
        cli_agents.CODEX_FEATURES.clear(); feats[0] = feats[0].replace('false', 'true'); n = len(got)
        try:
            cli_agents.ask_cli({'connect': 'codex-cli', 'api_model': ''}, [{'role': 'user', 'content': 'x'}], [0, 0]); assert False
        except RuntimeError as e:
            assert 'code-mode host' in str(e) and len(got) == n + 1   # the features list ran, codex itself never did
    finally:
        cli_agents.agy_session_file = session_file
        cli_agents.cli_process.run, cli_agents.cli_capabilities.probe = run, probe
        subprocess.run, pinning.exe = keep, ke; del os.environ['CODEX_HOME']; cli_agents.CODEX_FEATURES.clear()
    (oc, oc_env), (cl, cl_env), (ft, ft_env), (cx, cx_env) = got[:4]
    assert [c[0] for c in (oc, cl, ft, cx)] == ['C:/run/%s-1/%s.exe' % (n, n) for n in ('opencode', 'claude', 'codex', 'codex')]
    assert oc_env['OPENCODE_DISABLE_AUTOUPDATE'] == '1' and cl_env['DISABLE_AUTOUPDATER'] == '1'   # an update would change the copy
    pinning.exe = lambda n: 'C:/run/%s-1/%s.exe' % (n, n)
    # the Antigravity CLI: every kind of action denied by name, a home of its own (gone afterwards), no update of its copy
    deny = json.loads(ag[ag.index('--settings') + 1])
    assert set(deny['permissions']['deny']) == {x + '(*)' for x in ('command', 'read_file', 'write_file', 'read_url', 'execute_url', 'mcp')} and \
        'allow' not in deny['permissions'] and deny['toolPermission'] == 'strict' and '--sandbox' in ag and not [x for x in ag if 'skip-permissions' in x], ag
    assert ag_env['AGY_CLI_DISABLE_AUTO_UPDATE'] == 'true'
    assert ag_env['USERPROFILE'] != os.environ.get('USERPROFILE') and not os.path.exists(ag_env['USERPROFILE'])
    u = [0, 0]
    assert cli_agents.agy_reply('note\n{"status":"SUCCESS","response":"hi","usage":{"input_tokens":5,"output_tokens":2,"cache_read_tokens":7}}', '', u) == 'hi' and u == [12, 2]
    for bad in ('', 'x {', '{"status":"ERROR","error":"usage limit reached"}', '{"status":"SUCCESS","response":" "}'):
        try:
            cli_agents.agy_reply(bad, 'why', [0, 0]); assert False, bad
        except RuntimeError as e:
            assert str(e).startswith('agy: '), e
    out = ('Gemini Models\tWeekly Limit Remaining\t75%\t2026-12-19T22:31:34Z\r\nGemini Models\tFive Hour Limit Remaining\t15%\t2026-12-14T23:56:00Z\r\n'
           'Claude and GPT models\tWeekly Limit Remaining\t100%\t\r\nClaude and GPT models\tFive Hour Limit Remaining\t100%\r\n')
    assert cli_agents.agy_quota(out, 'gemini-4') == dict(five=15, week=75, resets=1797292560, week_resets=1797719494), cli_agents.agy_quota(out, 'gemini-4')
    # agy's Claude and GPT budgets are ignored: only its Gemini Models limits are read.
    assert cli_agents.agy_quota(out, 'claude-opus-5-5-high') == cli_agents.agy_quota(out, 'gemini-4')
    for f, x in ((lambda: cli_agents.agy_quota('Sign in first', ''), 'agy usage'), (lambda: cli_agents.codex_windows({}), 'codex app-server')):
        try:
            f(); assert False
        except RuntimeError as e:
            assert x in str(e)
    assert cli_agents.codex_windows({'primary': {'usedPercent': 87, 'windowDurationMins': 300, 'resetsAt': 9}, 'secondary': None}) == dict(five=13, week=100, resets=9, week_resets=0)
    for mins, want in ((43200, (100, 5)), (None, (5, 5)), (60, (5, 100))):
        assert tuple(cli_agents.codex_windows({'primary': {'usedPercent': 95, 'windowDurationMins': mins}})[k] for k in ('five', 'week')) == want, mins
    with tempfile.TemporaryDirectory() as home:
        argv = cli_agents.cli_cmd({'connect': 'codex-cli', 'api_model': '', 'effort': 'max'}, 'W', home)[0]
        assert 'model_reasoning_effort="xhigh"' in argv
        assert not any('effort' in x for x in cli_agents.cli_cmd({'connect': 'codex-cli', 'api_model': ''}, 'W', home)[0])
    assert cli_agents.cli_cmd({'connect': 'claude-cli', 'api_model': '', 'effort': 'xhigh'}, 'W', 'H')[0][-2:] == ['--effort', 'xhigh'] and \
        '--effort' not in cli_agents.cli_cmd({'connect': 'claude-cli', 'api_model': ''}, 'W', 'H')[0]
    for c in ('opencode-cli', 'claude-cli', 'codex-cli', 'agy-cli'):   # the review's case: a model that starts with '-' stays a value
        argv = cli_agents.cli_cmd({'connect': c, 'api_model': '--share'}, 'W', tempfile.mkdtemp())[0]
        assert '--model=--share' in argv and '--share' not in argv and '-m' not in argv, argv
    pinning.exe = ke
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
    assert cfg[0] == list(cli_agents.CODEX_CFG) and '--strict-config' in cx and '--ignore-user-config' in cx
    assert 'project_doc_max_bytes=0' in cfg[0] and 'skills.include_instructions=false' in cfg[0]
    assert 'features' in ft and all(cx[cx.index(f) - 1] == '--disable' for f in ('shell_tool', 'code_mode_host', 'apps', 'plugins'))
    assert ft_env['CODEX_HOME'] != cx_real and not os.path.exists(ft_env['CODEX_HOME'])
    assert cx_env['CODEX_HOME'] == cx_real and not os.path.exists(cx_env['HOME'])
    assert open(cx_real + '/auth.json', 'rb').read() == b'new sign-in' and '--dangerously-bypass-approvals-and-sandbox' not in cx
    shutil.rmtree(cx_real)
    assert row_commit.strip_comments('// 0x82000000: adds\n/* AGENTS.md says */int f() { return 1; } // sk\nconst char *s = "a//b", c = \'/\';\n') == \
        '// 0x82000000: adds\n int f() { return 1; }\nconst char *s = "a//b", c = \'/\';\n'
    assert row_commit.strip_comments('int g(); // x\n') == 'int g();\n'
    # the review's splice cases: a comment or a first line that a line splice or trigraph joins to the next is still cut
    assert row_commit.strip_comments('// 0x82000000: f\nint f() { return 1; } /\\\n/ NOTE FROM MODEL\n') == '// 0x82000000: f\nint f() { return 1; }\n'
    assert row_commit.strip_comments('// 0x82000000: f\nint f(); /??/\n* NOTE */ int g();\n') == '// 0x82000000: f\nint f();   int g();\n'
    assert row_commit.strip_comments('// 0x82000000: f \\\nNOTE FROM MODEL\nint f();\n') == '\nint f();\n'
    assert row_commit.strip_comments('// 0x82000000: f ??/\nNOTE\nint f();\n') == '\nint f();\n'
    assert row_commit.strip_comments('int f(); // x \\\nNOTE\nint g();\r\n') == 'int f();\nint g();\n'
    assert row_commit.strip_comments('#define M(a) \\\n  (a + 1)\nint f(); // x\n') == '#define M(a) \\\n  (a + 1)\nint f();\n'   # no comment hid: lines kept
    assert row_commit.keyish('int f(); // sk-proj-abcdefghijklmnopqrstuvwx') and row_commit.keyish('// ghp_' + 'a' * 36) and not row_commit.keyish('int f() { return 0x82000000; }')
    # the review's committed-text case: a path in the first comment (the README row's text) is blanked; a place on this
    # PC in what's left (code: a string) means the row isn't committed, as blanking it would change the code
    wt = tempfile.mkdtemp().replace('\\', '/')
    g = lambda *a: subprocess.run([pinning.exe('git'), '-C', wt, *a], capture_output=True, text=True, check=True).stdout
    g('init', '-q'); g('config', 'user.email', 'x@users.noreply.github.com'); g('config', 'user.name', 'x')
    os.makedirs(wt + '/src'); open(wt + '/matches.csv', 'w', newline='').write('address,symbol,flags\n')
    open(wt + '/README.md', 'w', newline='').write('| Address | Function | Flags |\n|---|---|---|\n| 82000000 | a | /O2 |\n')
    g('add', '-A'); g('commit', '-q', '-m', 'x')
    home = os.path.expanduser('~').replace('\\', '\\\\')   # as C writes it in a string: doubled backslashes
    rows = [dict(n=1, addr='82000010', exact=True, sym='f', flags='/O2', src='// 0x82000010: reads xC:/Users/jane/a.cpp\nint f() { return 1; }\n'),
            dict(n=2, addr='82000020', exact=True, sym='g', flags='/O2', src='// 0x82000020: g\nconst char *s = "%s\\\\keys.json";\n' % home),
            dict(n=3, addr='82000030', exact=True, sym='h', flags='/O2', src='// 0x82000030: h\nconst char *s = "X:\\\\rage\\\\gta\\\\a.cpp";\n')]
    ok = compile_compare.Run(''); ok.verdict = (1, 1, True)
    kc, kl, harness.BACKENDS['w'] = compile_compare.compile_check, config.line, {}
    compile_compare.compile_check, config.line = (lambda *a: ok), (lambda w, i: 'x/w (m)')
    try:
        row_commit.commit(types.SimpleNamespace(wt=wt, worker='w', issue='#1'), rows)
    finally:
        compile_compare.compile_check, config.line = kc, kl; del harness.BACKENDS['w']
    assert g('log', '--format=%s').split('\n')[:2] == ['#1: match row 3 (82000030)', '#1: match row 1 (82000010)'], g('log', '--format=%s')
    assert open(wt + '/src/82000010.cpp').read().startswith('// 0x82000010: reads x[path]\n') and not os.path.exists(wt + '/src/82000020.cpp')
    assert '| 82000010 | reads x[path] | /O2 |' in open(wt + '/README.md').read() and '82000020' not in open(wt + '/matches.csv').read()
    assert row_commit.commit_text('// 0x1: f\nint a; // from %s\n' % home) == '// 0x1: f\nint a;\n'   # a comment naming one is cut, not refused
    shutil.rmtree(wt, ignore_errors=True)
    keep = config.load
    config.load = lambda: {'image': 'C:/Windows/notepad.exe'}
    try:
        row_commit.image_ok(); assert False
    except SystemExit as e:
        assert 'not the TU8 image' in str(e)
    finally:
        config.load = keep


if __name__ == '__main__':
    with config.scratch():
        selftest()
