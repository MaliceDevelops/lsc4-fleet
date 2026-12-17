# Verified TU8 helper facts

Fleet adds a small advisory note only when the current local TU8 image's
reachable instructions directly call a verified helper (or the target itself
has a verified record). The normal listing, score, compiler, acceptance,
and claim workflows are unchanged. This is not issue #428 tips, local
near-miss folklore, a source rewrite, or evidence that the caller matches.

Direct-agent lookup, from lsc4-fleet (set GTA4_IMAGE or pass --image):

    python -I -B scripts/helper_notes.py --cpp ../large-steal-car-4-cpp --target 821E7A40

For a solver example use 82978138. Add --format json for structured records,
fixed evidence reasons, and native call site addresses. Use the same worktree
as the matcher. A missing image, authoritative ancestor, exact row, closed
boundary, or direct call produces no speculative note.

## Initial six records

| Address | Fact | Original check |
|---|---|---|
| 821E4C90 | Effective source/destination in r3/r4, cursor result in r3 | Both 821E7A40 calls, 30-word closed native leaf with exact object bytes, independent finite line fixtures |
| 821E4E00 | r3 record, 570 indexed words at +0xFA98 and typed state fields | Both parser calls, 56-word closed native leaf, exact C++ and checked load/store widths |
| 82975960 | r3 writer, r4 source pointer, linked/embedded counts, size and write cursor | Both 82978138 calls, 29-word .pdata extent, exact C++ and native copy callee reading r4 |
| 82986628 | Forwarded pointers, f1/f2/f3 scalar homes | Original 82991270 call, 25-word .pdata extent, exact source and explicit scalar stores |
| 8298EC68 | Separate f1/f2 scalars and true ninth pointer/tenth byte flag | Two 82991270 calls, matched 361-word source, .pdata and native argument loads |
| 8299B768 | Caller-proved ten-argument contact record ABI and three field widths | Two independently stock-EXACT caller sources, native head/load/store sites and a closed indexed leaf. **No matched callee claim.** |

The title fingerprint is for the local decrypted mapped TU8 executable.
The leaf rows have no .pdata; lengths come from the official index, a
checked final return, and a closed native instruction walk. The native
call slots are effective inputs and accesses, not claims about original
C++ names or unseen fields. In particular, caller register setup does not
necessarily prove an unused register is an argument.

## Evidence format

The local registry lives in lsc4fleet/matching/tu8_helper_registry.json.
There is no network refresh, note generation, source ingestion, or
compiler-output cache. A reviewed record specifies:

- Address, image SHA-256 and ABI scope, native extent and body SHA-256, and
  the function-index revision the extent was checked against.
- Accepted caller or callee source address, revision, SHA-256 and matched
  row SHA-256. The source commit must be an ancestor of both this worktree
  and the locally known origin/main. Its committed bytes and current file
  must both match; newline normalization only handles Git CRLF conversion.
- Native call witnesses as [caller address, exact call PC]. The read-only
  PPC CFG (shared with the block diagnostic) must find a direct call there.
- Bounded typed facts covering arguments, results, entry-SP homes, fields,
  and arrays. Roles, types, and locations are allowlisted. There is no
  free-form prompt field or embedded C++.

Only entries relevant to reachable native calls are rendered. Conflicting
records or field placements are withheld; known branches to inline table data
are not treated as calls. The prompt is capped at four entries and 2,600
characters. Source, image, or metadata changes never silently carry a
previous note forward. Registry issues are optional: a Fleet row can
continue without notes.

Test without game files:

    python -B -m unittest discover -s tests -p test_helper_notes.py -v
