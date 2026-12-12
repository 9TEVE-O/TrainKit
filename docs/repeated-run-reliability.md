# Experimental repeated-run reliability evaluator

This optional script uses the existing TrainKit runner, JSONL parser, artifact store and mean thresholds. It imports no ADK code and changes no existing interfaces. Not a live-agent execution engine.

Freeze a UTF-8 manifest before running a trusted evaluator, for example:

    {"cases":["c0"],"runs":["r0","r1"],"k":2}

Compute and preserve its SHA-256 before collecting outcomes. The outcomes file is a separate JSON array:

    [{"case_id":"c0","run_id":"r0","passed":true},{"case_id":"c0","run_id":"r1","passed":false}]

From the checkout, substitute the original frozen digest:

    trainkit run --script trainkit/reliability.py --args "manifest.json outcomes.json --manifest-sha256 DIGEST" --strict --threshold pass_all_2:0.5

Metrics per case: pass_rate, pass_at_k, pass_all_k and run_coverage. Pass@k is the fraction of k-subsets of recorded runs containing at least one pass; pass^k is the fraction containing only passes. At k=n these are binary per case. Complete equal run coverage is mandatory. Invalid evidence exits 2 without metrics; a valid metric below threshold exits 1 through TrainKit. Artifact metadata includes each recorded verdict and both input digests. Preserve the original input files and independent workload/scoring configuration as evidence. A digest verifies identity, not authenticity or when it was frozen. A crash/timeout counts as false only if a predeclared trusted evaluator produces a decided failure; unresolved outcomes invalidate the matrix. The aggregation layer cannot detect invented outcomes, a manipulated manifest/digest pair, changed scoring or unrepresentative workloads. Do not apply live-agent conclusions to instrument fixtures.

Tests: python -m pytest -v tests/test_reliability.py; full regression: python -m pytest -v. No new dependencies. Rollback: stop invoking the optional script, or revert the isolated feature commit; no data migration.
