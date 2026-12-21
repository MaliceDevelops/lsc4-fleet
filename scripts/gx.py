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


# Mnemonic prefixes that do NOT write a GPR as their first operand (stores, branches, compares,
# move-to-SPR, traps, barriers, FP ops and FP loads/stores). Anything else with r\d+ first is
# treated as a GPR write. Biased to false negatives (we may miss a write and leak a stale hi[rd]
# into one more instruction, matching the pre-fix behaviour), not to false positives (which
# would drop a valid lis+lo pair).
_NO_GPR_WRITE = ('st', 'b', 'cmp', 'mt', 'tr', 'tw', 'td', 'sync', 'isync', 'eieio',
                 'nop', 'dcb', 'icb', 'fcmp', 'lf', 'stf', 'f')
# PowerPC Xbox 360 ABI volatiles clobbered by any call: r0 (scratch) and r3-r12 (args, returns).
_VOLATILES = (0, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12)
# D-form loads/stores whose opcode encodes "update ra" (ra := ra + d): lwzu/lbzu/stwu/stbu/
# lhzu/lhau/sthu/lfsu/lfdu/stfsu/stfdu. ldu and stdu live in op 58/62 with (w & 3) == 1.
_DFORM_UPDATE = (33, 35, 37, 39, 41, 43, 45, 49, 51, 53, 55)
# Op 19 XL-form extended opcodes that are calls when LK=1: bclrl (=blrl) and bcctrl (=bctrl).
_CALL_XL_XO = (16, 528)


def _dest_gpr(mnemonic, op_str):
    """If this instruction writes a GPR as its first operand, return that GPR index; else None."""
    m = mnemonic.rstrip('.')
    if any(m.startswith(p) for p in _NO_GPR_WRITE):
        return None
    first = op_str.split(',', 1)[0].strip()
    if first.startswith('r') and first[1:].isdigit():
        idx = int(first[1:])
        if 0 <= idx <= 31:
            return idx
    return None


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
        ra_field = (w >> 16) & 31
        if op == 18:  # b / bl
            d = w & 0x3fffffc
            if d & 0x2000000:
                d -= 0x4000000
            t = (d if w & 2 else a + d) & 0xffffffff
            if not (addr <= t < addr + n):
                note = nm.get(t, '?')
        elif op in (14, 32, 34, 36, 38, 40, 44, 48, 50, 52, 54, 58, 62):  # uses ra as base: addi, lwz, lbz, stw, stb, lhz, sth, lfs, lfd, stfs, stfd, ld, std
            if ra_field in hi:
                lo = w & 0xffff
                if op in (58, 62):
                    lo &= 0xfffc
                v = (hi[ra_field] + (lo - 0x10000 if lo & 0x8000 else lo)) & 0xffffffff
                note = '-> %08X %s' % (v, nm.get(v, ''))
        # Invalidate hi[rd] on any instruction that writes a GPR as its first operand. hi
        # tracking is flow-insensitive, so popping across branch arms is a correct over-
        # approximation (may drop a valid annotation in a sibling arm, never add a wrong one).
        if txt and not txt.startswith('.long'):
            parts = txt.split(None, 1)
            rd_written = _dest_gpr(parts[0], parts[1] if len(parts) > 1 else '')
            if rd_written is not None:
                hi.pop(rd_written, None)
        # Update-form loads/stores also write ra back (lwzu/lbzu/stwu/stbu/lhzu/lhau/sthu
        # /lfsu/lfdu/stfsu/stfdu in op 33..55 odd, plus ldu/stdu in op 58/62 with low 2 bits = 1).
        # The text check above only sees the first operand, so pop ra here.
        if op in _DFORM_UPDATE or (op in (58, 62) and (w & 3) == 1):
            hi.pop(ra_field, None)
        # ABI volatiles are clobbered by any call: bl/bcl (op 16/18 LK=1), blrl (op 19 XO=16
        # LK=1), bctrl (op 19 XO=528 LK=1). Returns (blr, bctr with LK=0) are not calls.
        if (w & 1) and (op in (16, 18) or (op == 19 and ((w >> 1) & 0x3ff) in _CALL_XL_XO)):
            for r in _VOLATILES:
                hi.pop(r, None)
        # Record lis's new hi[rd] AFTER invalidation so our own write isn't wiped out.
        if op == 15 and ra_field == 0:
            hi[(w >> 21) & 31] = (w & 0xffff) << 16
        print('%08X  %08x  %-34s %s' % (a, w, txt, note))
        if txt.startswith(('blr', 'bctr')) and k + 4 >= n:
            break


main()
