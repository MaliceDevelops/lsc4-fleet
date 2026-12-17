# Prompt: Phases and structure notes

~~~text
Make the local matching roster easier to follow. Show the last explicitly reported worker state and phase, with a legend and a clear stale-message explanation. Distinguish a saved pause, a blocker, a done assignment, and an exact match. Do not infer a phase, synthesize a heartbeat, or mark a worker active from an authored note.

Add a compact structure-note checklist for Map, Input, Rebuild, Compare, and Verify. Require bounded plain text and one concrete next test. A note may document partial evidence, but only a verified worker result can complete the verification step. Test stale reports, old reports with no phase, invalid notes, and the exact gate.
~~~
