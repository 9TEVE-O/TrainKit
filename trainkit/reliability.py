"""Optional repeated-run evaluator for TrainKit's existing script runner.

Combinatorial estimators adapted from the LAB ADK experiment; no ADK dependency.
Reference: google/adk-python@5b3096eb30ee3da950feb78e9a296bcdfa892a25.
A trusted caller must freeze the manifest digest before collecting outcomes.
"""
import argparse
import hashlib
import json
import math
import sys
from itertools import product
from pathlib import Path


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON key: {key}")
        result[key] = value
    return result


def _invalid_constant(value):
    raise ValueError(f"invalid JSON constant: {value}")


def _decode(data):
    return json.loads(data.decode("utf-8"), object_pairs_hook=_unique_object,
                      parse_constant=_invalid_constant)


def _ids(values):
    if (not isinstance(values, list) or not values
            or any(type(x) is not str or not x.strip() or x != x.strip()
                   for x in values) or len(set(values)) != len(values)):
        raise ValueError("expected unique nonempty string IDs")
    return values


def evaluate(manifest, observations):
    """Validate the complete case/run matrix before emitting any metrics."""
    if type(manifest) is not dict or set(manifest) != {"cases", "runs", "k"}:
        raise ValueError("manifest must contain exactly cases, runs and k")
    cases, runs = _ids(manifest["cases"]), _ids(manifest["runs"])
    k = manifest["k"]
    if type(k) is not int or not 1 <= k <= len(runs):
        raise ValueError("invalid k")
    if type(observations) is not list:
        raise ValueError("outcomes must be a JSON array")
    expected = set(product(cases, runs))
    observed = {}
    for row in observations:
        if type(row) is not dict or set(row) != {"case_id", "run_id", "passed"}:
            raise ValueError("outcome must contain exactly case_id, run_id, passed")
        if type(row["case_id"]) is not str or type(row["run_id"]) is not str:
            raise ValueError("invalid run identity")
        key = (row["case_id"], row["run_id"])
        if key not in expected or key in observed:
            raise ValueError("unexpected or duplicate outcome")
        if type(row["passed"]) is not bool:
            raise ValueError("outcome must be decided boolean")
        observed[key] = row["passed"]
    if set(observed) != expected:
        raise ValueError("incomplete evaluation matrix")
    n = len(runs)
    denominator = math.comb(n, k)
    result = []
    for case in cases:
        outcomes = [{"run_id": run, "passed": observed[case, run]} for run in runs]
        successes = sum(row["passed"] for row in outcomes)
        metadata = {"k": k, "scheduled_runs": n, "observed_runs": n,
                    "passes": successes, "run_outcomes": outcomes}
        metrics = {"pass_rate": successes / n,
                   f"pass_at_{k}": (denominator - math.comb(n - successes, k)) / denominator,
                   f"pass_all_{k}": math.comb(successes, k) / denominator,
                   "run_coverage": 1.0}
        for metric, value in metrics.items():
            result.append({"id": case, "metric": metric, "value": value,
                           "metadata": metadata.copy()})
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("outcomes", type=Path)
    parser.add_argument("--manifest-sha256", required=True)
    args = parser.parse_args(argv)
    try:
        manifest_bytes = args.manifest.read_bytes()
        digest = hashlib.sha256(manifest_bytes).hexdigest()
        if digest != args.manifest_sha256:
            raise ValueError("manifest SHA-256 mismatch")
        outcome_bytes = args.outcomes.read_bytes()
        rows = evaluate(_decode(manifest_bytes), _decode(outcome_bytes))
        outcome_digest = hashlib.sha256(outcome_bytes).hexdigest()
        for row in rows:
            row["metadata"].update(manifest_sha256=digest, outcomes_sha256=outcome_digest)
        output = "\n".join(json.dumps(row, allow_nan=False) for row in rows)
    except (OSError, UnicodeError, ValueError, TypeError, OverflowError) as exc:
        print(f"Evaluation rejected: {exc}", file=sys.stderr)
        return 2
    print(output)
    return 0


if __name__ == "__main__":
    sys.exit(main())
