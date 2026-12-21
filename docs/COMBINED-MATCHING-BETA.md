# Combined matching beta

In **Settings → Agents → Harness profile**, choose **Combined matching (beta)** for an agent, confirm, save, and restart Fleet. No startup command or environment variable is required. Other agents keep their own profiles. To turn the experiment off, choose the previous profile and restart.

The beta uses Extended context without Rust retrieval. Both matching loops get its evidence and diagnostics; for candidate combinations and narrow local alternatives, also select **Run settings → Search mode → Multiple variants per reply**. The existing `LSC4_COMBINED_BETA=1` override remains available for benchmark runs using either existing Extended context profile. The default fleet path remains the control. The combined treatment only offers additional evidence or tightly bounded alternatives; canonical matching remains the target C++ repository's original `tools/match.py`, with the original source/include/flag restrictions and compiler environment.

## Repeated disassembly feedback in Search

Combined matching beta can shorten a repeated comparison when the identical full comparison is still visible
in the current conversation. It keeps the compiler score and a short mismatch excerpt, and points back to
the full comparison. A new result or one whose earlier comparison is no longer in view gets normal feedback,
as do compile errors. This does not shorten the starting listing or matching guide, change scoring or the
compile budget, or alter the Standard and Extended context defaults.

## Stalled rows in Search

When a row's best score stops rising, Search takes stall steps instead of restarting after a third of the budget:
Fleet's own rewordings of the best source and the C++ repo's `REGALLOC-STUDY.md` sections for the difference left,
then the kinds of change not tried yet, then a new conversation from the best source (with `max` effort for the rest of
a big row whose difference is structural). The effort otherwise stays as the agent sets it. See
[the search loop](SEARCH-LOOP.md#when-a-row-stalls-combined-matching-beta).

## Reference crosswalk and exclusions

The 20 local audits represent several overlapping ideas, not 20 interchangeable codebases. The beta uses compatible techniques rather than copying reference source, toolchains or assets. The individual report remains the source for evidence paths and alternatives.

| Reference | Transferable contribution | Not copied or kept for later |
|---|---|---|
| ALBW | Whole-function, equal-extent, direct-callee substitution as a compiler-checked seed | ARM masks, uncertain donor identity or partial similarity as proof |
| CMR2 | Repeated one-to-one PowerPC stack offsets; bounded independent source alternatives | x86/x87 register naming and arbitrary declaration reordering |
| DC3 | Separate direct stack evidence from unknown receiver provenance; keep residual shape descriptive | Frame aliases and fields inferred from a register name alone |
| DecompDecomp | Narrow semantic candidate generation within the ordinary budget; input fingerprinting | Broad source mutation and unrestricted store shuffles |
| Fallout 3 | Verified span labels, paired manifest and relocation evidence with explicit unknowns | x86 relocation semantics or accepting an unbound symbol |
| FaceShip | Strict PPC switch dispatch evidence | Wii table offsets, guessed case destinations |
| Fallout: New Vegas | Frozen image/target, known-good and wrong-target controls; confidence-ranked context | Alternate layout guesses or a new verdict gate |
| FSA | First divergence and signed residual inventory; stable calls guide sibling/context evidence | Register-renaming across unproven branches; training on test cases |
| Gagarin | Local argument and structural observations; narrow source experiments and referent diagnostics | VC6 overlays and whole-image linking |
| GTA San Andreas | Existing stock listing as a diagnostic and address-evidenced branch warnings | Patched compiler, unvalidated debug flags and x86-only heuristics |
| Halo 2 | Bounded mnemonic inventory and paired regression panels | Treating a scheduling similarity or graph readiness as matching proof |
| HoMM3 | Unique, disjoint, bounded same-response variants; switch evidence | A different compiler's flags, speculative debug source attribution |
| LEGO Island | Provenance-tagged type/virtual dispatch evidence, unmatched/unknown accounting | Donor binary repairs and cross-build layout guesses |
| MWCC Debugger | Pinned compiler, isolated positive and changed-source probes, diagnostic comparisons | Internal compiler tracing, compiler or debugger patching |
| RB3 Xenon | Direct r1 slot evidence, comparable hyperparameters and pinned image/compiler | RB3's compiler release and flags, unsupported layout hypotheses |
| Redivivus | Evidence-tagged ABI/address/prototype context and known negatives | x86 oracle and a new hard ABI gate |
| SHH | First structural/call mismatch, conservative helper/sibling hypotheses | Assuming call counts establish equivalence |
| TH10 | Explicit unresolved relocation state and known-good vs wrong-source canaries | Verdict caching or object caching without complete include/toolchain identity |
| Theme Hospital | Narrow safe variant search; bounded local operand provenance | Watcom assumptions, propagation across unresolved registers/joins |
| Zword | Capped confidence-labelled evidence and paired attempt coverage | System V/Cell ABI assumptions, comparing timed-out cases as misses |

A complete typed data-relocation resolver with verified symbol/addend/section evidence is a **separate verification project**. The beta diagnostics do not certify unknown bindings. Likewise, compiler listing/debug flags and persistent compile caching require their own byte-level and determinism validation before being used in an exact-match path.

## Benchmark design

- **Alpha:** current fleet checkout at the frozen commit. **Beta:** isolated combined worktree on that commit with the feature gate enabled. Do not change either mid-run.
- Ten independently selected **known solved hard functions** are replayed from committed source through each arm's compiler/checker. They are regression controls, not blind solves. Separate wrong-source controls must remain rejected.
- Ten **unsolved hard functions** have the same pinned image/index, shared seed, permitted flags, per-function compile budget, and independent agent contexts in both arms. Record any actual activation of seed, search, or evidence changes; a feature not exercised by the cohort is not measured.
- Report observed EXACT and independently verify any new winner, score similarity separately, and count failed or missing attempts separately from valid non-exacts. Measure prompt bytes where possible, without inferring tokens. Track lost solved controls. One small paired trial can inform follow-up; it is not proof that every included feature helps.