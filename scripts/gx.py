"""Look at one game function before matching it: create it in Ghidra (headless ghidra-mcp on :8089) and print its
decompile, then the game's words from image.bin (.pdata length) with call targets named from LSC4's functions.csv
and the C++ repo's matches.csv, and lis+lo pairs resolved to absolute addresses. Paths come from config.py.

  python -I scripts/gx.py <addr> [--no-ghidra] [--size BYTES]
"""
import csv, json, os, struct, sys, urllib.request
import capstone
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))   # the app's folder
from lsc4fleet.core import config
from lsc4fleet.batches import tools_hold
import types

if '--row-pin' in sys.argv:
    pos=sys.argv.index('--row-pin')
    decoder,index=sys.argv[pos+1:pos+3]
else:
    decoder,index=tools_hold.pin_rows()
vmx128dis=types.ModuleType('vmx128dis')
exec(compile(tools_hold.pinned_bytes(decoder),'vmx128dis.py','exec'),vmx128dis.__dict__)

with open(config.load()['image'], 'rb') as image:
    IMG = image.read()
B = 0x82000000
md = capstone.Cs(capstone.CS_ARCH_PPC, capstone.CS_MODE_BIG_ENDIAN | capstone.CS_MODE_64)


def fnlen(addr):
    pe = struct.unpack_from('<I', IMG, 0x3c)[0]
    count, opt = struct.unpack_from('<H', IMG, pe + 6)[0], struct.unpack_from('<H', IMG, pe + 20)[0]
    for i in range(count):
        s = pe + 24 + opt + i * 40
        if IMG[s:s + 8].rstrip(b'\0') == b'.pdata':
            size, va = struct.unpack_from('<II', IMG, s + 8)
            for o in range(va, va + size, 8):
                a, x = struct.unpack_from('>II', IMG, o)
                if a == addr:
                    return ((x >> 8) & 0x3fffff) * 4
    return None


def names():
    n = {}
    with tools_hold.batch_index([decoder,index]) as f:
        for r in csv.DictReader(f):
            n[int(r['address'], 16)] = (r['name'] or '-') + ' [' + r['system'] + ']'
    with open(config.CPP_CLONE + '/matches.csv', newline='') as f:
        for r in csv.DictReader(f):
            a = int(r['address'], 16)
            n[a] = n.get(a, '') + ' {cpp ' + r['symbol'] + '}'
    return n


def ghidra(addr):
    def req(path, data=None):
        r = urllib.request.Request('http://127.0.0.1:8089' + path, data=json.dumps(data).encode() if data else None,
                                   headers={'Content-Type': 'application/json'})
        return json.loads(urllib.request.urlopen(r, timeout=120).read())
    try:
        req('/create_function', {'address': '0x%08X' % addr, 'disassemble_first': True})
        g = req('/get_functions?function=0x%08X' % addr)
        print(g.get('decompiled_code', '').replace('\r', '').strip())
    except Exception as e:
        print('ghidra:', e)


def main():
    addr = int(sys.argv[1], 16)
    nm = names()
    if '--no-ghidra' not in sys.argv:
        ghidra(addr)
    n = fnlen(addr)
    print('---- %08X %s  pdata length: %s' % (addr, nm.get(addr, '?'), n))
    # Leaf functions have no .pdata. Use the batch's estimate so a long leaf includes its tail and a
    # short one's outgoing branches aren't mistaken for local jumps. Standalone calls may lack a size.
    if not n:
        n = int(sys.argv[sys.argv.index('--size') + 1]) if '--size' in sys.argv else 512
    if addr < B or addr % 4 or n <= 0 or n % 4 or addr - B + n > len(IMG):
        sys.exit('Invalid listing range for %08X (%d bytes)' % (addr, n))
    hi = {}
    for k in range(0, n, 4):
        a = addr + k
        w = struct.unpack_from('>I', IMG, a - B)[0]
        # VMX128 before capstone: capstone reads a few of these words as later PowerPC instructions the console
        # doesn't have (lvx128 v32 and up as vcmpequd, stvlx128 as vcmpnezb., vsldoi128 as maddhd: 194 in TU8).
        txt = vmx128dis.decode(w)
        if not txt:
            ins = list(md.disasm(struct.pack('>I', w), a))
            txt = (ins[0].mnemonic + ' ' + ins[0].op_str) if ins else '.long 0x%08x' % w
        note = ''
        op = w >> 26
        if op == 18:  # b / bl
            d = w & 0x3fffffc
            if d & 0x2000000:
                d -= 0x4000000
            t = (d if w & 2 else a + d) & 0xffffffff
            if not (addr <= t < addr + n):
                note = nm.get(t, '?')
        elif op == 15:  # addis / lis
            rd, ra = (w >> 21) & 31, (w >> 16) & 31
            if ra == 0:
                hi[rd] = (w & 0xffff) << 16
        elif op in (14, 32, 34, 36, 38, 40, 44, 48, 50, 52, 54, 58, 62):  # addi, lwz, lbz, stw, stb, lhz, sth, lfs, lfd, stfs, stfd, ld, std
            ra = (w >> 16) & 31
            if ra in hi:
                lo = w & 0xffff
                if op in (58, 62):
                    lo &= 0xfffc
                v = (hi[ra] + (lo - 0x10000 if lo & 0x8000 else lo)) & 0xffffffff
                note = '-> %08X %s' % (v, nm.get(v, ''))
        print('%08X  %08x  %-34s %s' % (a, w, txt, note))
        if txt.startswith(('blr', 'bctr')) and k + 4 >= n:
            break


main()
