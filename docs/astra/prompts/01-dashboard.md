# Prompt: Local dashboard

~~~text
Add or update Fleet's read-only local dashboard for externally reported matching work. Keep it loopback-only and behind the existing Fleet authentication. Show a stable worker roster, latest report, actual phase if supplied, verified milestones, and separately reported project progress. Keep startup and reopen instructions simple, and make it obvious that the monitor does not start, pause, claim, or publish work.

Verify against a synthetic feed and an isolated authenticated local listener. Check that unauthenticated report reads and all writes are refused. Do not expose credentials, raw game data, private notes, or filesystem paths. Report what changed, how to launch it, and which checks passed.
~~~
