# Prompt: Verified helper facts

~~~text
Prepare a reusable note for [HELPER] that records only facts supported by the relevant title build and ABI. Confirm the executable extent, live argument or result locations, and any record offsets against native caller/callee evidence and accepted source revisions. Say whether the callee is itself exact or whether the evidence comes from exact callers. Leave disputed meanings out.

Use a small structured record with the image and source revision fingerprints, native call sites, and allowlisted facts. Withhold it when the source, image, or evidence conflicts or is stale. Show it automatically only for a relevant target or a reachable direct call, and offer a standalone lookup. Test relevance, wrong build/revision, ambiguous values, and rejection of untrusted prose. Keep all scoring and acceptance paths unchanged.
~~~
