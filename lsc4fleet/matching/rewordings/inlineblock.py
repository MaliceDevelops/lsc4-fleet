"""inlineblock: an if, a loop or a run of 2-6 statements moved into a `static __forceinline` helper (inlinehelper's block form).

    inlineblock block@N / blockK@N    free locals become parameters, by reference when the block assigns them or they are not
                                      scalars; skipped when the block returns, gotos, breaks or continues out, or declares a
                                      name used after it.
    Gap work: a block declaring ONE name used after it returns that name (`T x = IhBlockK(..);`); blocks that use the fields
    of the method they sit in become a `__forceinline` member of the struct; a repeated block (same text up to renaming) is
    one helper for all its sites (`block all@N`); a name assigned but not read after (outside loops) goes by value; reference
    locals (`T*& r = x;`) become reference parameters; a whole compound body up to 300 nodes is allowed.
In ALL_KINDS since the gap work: on 293 held-out past near misses it closes 5 that no other kind closes, and 1 open near miss
(825225E8), at about 17-20 edits per function (6% do not compile).

Copied from the C++ repo's tools/rewordings/inlineblock.py.
"""
from lsc4fleet.matching.rewordings import inlinehelper as _ih


def edits(text, addr, sym=None):
    return [(label.replace("inlinehelper block", "inlineblock block", 1), new) for label, new in _ih.edits(text, addr, sym, ("block",))]
