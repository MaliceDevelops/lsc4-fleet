# PPC block diff (local preview)

Run from this Fleet checkout. This separate diagnostic never compiles, changes
the existing matcher/ranking, touches claims, or makes any function eligible
for a PR. Run the normal stock matcher and independent byte/relocation check
before accepting any source.

    python -I -B scripts/harness.py --block-diff path/to/manifest.json --at 0x82001230

Use several --at addresses to see several original blocks (absolute address
or +function offset), --format json to retain all evidence in a local file,
and --cache-dir path/to/local/cache if repeating a diagnostic. A relocated
branch can have different real bytes even where opcodes and blocks align.
Unpaired or ambiguous blocks do not prove code is missing. Unknown indirect
branches are not guessed; their unclassified regions are not disassembled.

## Manifest (schema 1)

    {
      "schema": 1,
      "original": {
        "kind": "tu8-image",
        "path": "../game/your-mapped-tu8-image",
        "base": "0x82001000"
      },
      "candidate": {
        "kind": "coff-rebound",
        "path": "saved-attempt/candidate.obj",
        "sites": "saved-attempt/rebound-sites.csv",
        "base": "0x82001000"
      },
      "dependencies": ["saved-attempt/821E7A40.cpp", "saved-attempt/official.log"]
    }

Paths are relative to the manifest (or absolute). The original TU8 body is
checked against the mapped image's .pdata. In the candidate object, the
address-named symbol and function extent are checked; optional "symbol"
overrides the name. The site report comes from your existing independent
relocation verification. CSV columns: pc, kind, symbol, address, relocated_word
and optional tu8_word. The JSON audit variant uses "relocations" rows with
offset, kind (numeric COFF type), symbol, address, candidate and target;
"stats.object_sha256", if present, is checked. The preview re-applies every
provided symbol address to the actual object bits, checks site coverage and
branch/PAIR details, and refuses unknown or inconsistent relocation types.
It does not discover external symbol addresses or replace the verifier.
For held jobs that only have already-rebound big-endian word dumps, set
"kind": "be32" with a body path; no COFF claims are made about supplied bytes.

Optional upper-exclusive "noncode" ranges such as [["0x82001044",
"0x82001054"]] explicitly exclude known data. Internal text-pointer COFF
relocations are data too. The decoder recognizes the guarded XDK indexed
absolute switch table pattern, validates bounds and targets, and for COFF
requires every inferred table entry to have a checked text ADDR32 relocation.
One proved same-offset dispatch on each side can pair automatically. To
pair moved or multiple proved dispatches, provide root-level "switch_pairs":
[["0x82001040", "0x82001048"]]. This never labels unproved dispatches.

The report distinguishes the first same-position word difference, the first
known opcode difference and the first normalized and actual word differences
in each supported pairing. Jump displacement normalization is diagnostic.
External targets are retained; real words are never masked. Repeated blocks
remain ambiguous absent a supported one-to-one pairing. Raw code and reports
are local artifacts, not material to post to issue threads.

The optional advisory cache has 16 slots. Entries are content-addressed by
full SHA-256 of the manifest and all read artifacts/dependencies, schema,
decoder version, and implementation. It never caches compiler results or
uses timestamps for validity. Omit --cache-dir to write no local cache.

Tests, with no XDK or game files needed:

    python -B -m unittest discover -s tests -p test_block_diff.py -v
