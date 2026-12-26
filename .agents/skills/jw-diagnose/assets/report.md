# Investigation report outline

Render in the selected language. Translate section titles and narrative, preserve evidence IDs, technical identifiers and units. Omit irrelevant sections. For a bilingual request present both versions against the same evidence and confidence.

## Impact and conclusion

State the observed symptom, affected workload, earliest proven failing boundary and confidence. Use confirmed, likely, unresolved or insufficient evidence. Distinguish contributing load, direct cause, downstream symptoms and any independent failures.

## Scope and coverage

Identify the time window and zone, run and session IDs, relevant process births and Worker generation, OS, Python and running versions. State which versions or settings were only inferred. Include collection limits, missing evidence and profiling impact.

## Critical sequence

| Time | Role and identity | Event or measurement | Evidence |
|---|---|---|---|

Name the last normal step, first deviation and final result. Distinguish send, receipt, consumption, persistence and rendering. Include a compact trend table for repeated measurements when useful.

## Explanation and alternatives

Connect each claim to an evidence ID and the running code path. Cite the source file and function or line. Explain which alternative explanations the evidence excludes and which could still fit.

## Next verification

Identify the smallest discriminating check, expected outcome, owner and any side effects. Indicate what requires a future controlled reproduction. Record what has and has not been tested. Never imply a fix was performed by generating this report.

## Evidence index

For each ID give a local source label, time and line, byte offset, span or sample reference. Redact private paths and payloads before sharing.
