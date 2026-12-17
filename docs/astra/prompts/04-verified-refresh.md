# Prompt: Verified upstream refresh

~~~text
Refresh the local project's upstream snapshot from the authorized C++ and Rust repositories without changing them. Check the current main revisions using the existing approved sign-in. Fetch only the needed tables pinned to those commits; validate counts, sizes, exclusions, and any author totals before accepting a snapshot.

Keep a separate successful-check time and snapshot time. An unchanged revision must not fabricate a new snapshot; a failure must retain the last good display and be visible without being treated as zero. Support a one-time check and an explicitly started watcher. Test changed, unchanged, failed, and incomplete reads. Do not create branches, claims, commits, or PRs.
~~~
