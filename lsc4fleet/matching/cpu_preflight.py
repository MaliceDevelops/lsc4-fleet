"""Bounded CPU-only candidates; no matching, provider calls, or fixture knowledge here."""
import re


MAX_BUILDS = 12
_NAME = r'[A-Za-z_]\w*'
_TYPE = r'(?:float|double|(?:unsigned |signed )?(?:char|short|int|long)|unsigned|signed)'
_INT = r'(?:0[xX][0-9A-Fa-f]+|\d+)[uUlL]{0,2}'
_NUM = rf'[+-]?(?:{_INT}|(?:\d+\.\d*|\.\d+)(?:[eE][+-]?\d+)?[fF]?)'
_VALUE = rf'(?:{_NUM}|{_NAME}(?:\s*(?:->|\.)\s*{_NAME}|\s*\[\s*{_INT}\s*\])?)'
_DECL = re.compile(rf'(?P<indent>[ \t]+)(?P<type>{_TYPE})[ \t]+(?P<name>{_NAME})[ \t]*=[ \t]*(?P<init>{_VALUE})[ \t]*;[ \t]*')
_NONCODE = re.compile(r'//[^\n]*|/\*.*?\*/|"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'', re.S)


def const_reference(source):
    """Only immediate function-body scalar copies; never edit multiple declarations per candidate."""
    if len(source) > 100_000 or '\\\n' in source or '\\\r\n' in source or 'R"' in source:
        return
    # Preserve offsets, including CRLF and non-ASCII comments.
    clean = _NONCODE.sub(lambda m: re.sub(r'[^\r\n]', ' ', m[0]), source)
    # Do not guess which side of a preprocessor branch declares or uses a local.
    if any(not re.fullmatch(r'[ \t]*#[ \t]*include\b[^\r\n]*', line)
           for line in clean.splitlines() if line.lstrip().startswith('#')):
        return
    depth = 0
    body = False
    previous = ''
    start = 0
    for line in clean.splitlines(keepends=True):
        code = line.rstrip('\r\n')
        if depth == 1 and body and (m := _DECL.fullmatch(code)):
            name, typ, init = m['name'], m['type'], m['init']
            # Values from one straightforward index/member/literal; leave possible spelling collisions,
            # mutation, explicit address/sizeof, and references alone.
            rest = clean[start+len(line):]
            if re.search(rf'\b{re.escape(name)}\b', init) or not re.search(rf'\b{re.escape(name)}\b', rest):
                start += len(line)
                continue
            n = re.escape(name)
            if re.search(rf'(?:\+\+|--|&|\bsizeof\s*\(?)\s*\b{n}\b|\b{n}\b\s*(?:\+\+|--|[+*/%&|^<>-]?=(?!=)|->|\.|\[)', rest):
                start += len(line)
                continue
            a, b = m.span('type')[0], m.span('init')[1]
            original = source[start+a:start+b]
            if original == clean[start+a:start+b]:
                yield source[:start+a] + f'const {typ}& {name} = ({typ})({init})' + source[start+b:], name
        for part in re.split(r'([{};])', code):
            if part == '{':
                if depth == 0:
                    # Function signature ends in a close paren; structs/arrays/namespaces/initializers do not.
                    body = bool(re.search(r'\)\s*(?:const\s*)?$', previous))
                depth += 1
                previous = ''
            elif part == '}':
                depth -= 1
                previous = ''
            elif part == ';':
                previous = ''
            elif part.strip():
                previous = (previous + ' ' + part.strip())[-500:]
        start += len(line)
