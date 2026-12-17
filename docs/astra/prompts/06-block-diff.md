# Prompt: Block diff

~~~text
Compare [ORIGINAL] and [CANDIDATE] using retained verified local instruction and relocation evidence. Split reachable code at proved targets and terminators. Keep inline jump-table data out of instruction decoding. Label cases only when the dispatcher and table entries are proved. Pair blocks only by supported control-flow or call anchors, and label ambiguous pairings rather than guessing.

Report actual addresses and function offsets for the first opcode, normalized-word, and real rebound-word differences. Distinguish an insertion, a moved block, a changed operand, and a changed destination. Keep text and JSON outputs local. Any optional cache must cover full input hashes and the algorithm version, and must cache only the diagnostic report. Do not change matcher scores, exact eligibility, or source files.
~~~
