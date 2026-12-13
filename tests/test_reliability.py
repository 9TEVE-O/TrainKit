"""Instrument tests, not measurements of live agents."""
import hashlib
import itertools
import json
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import unittest

from trainkit.reliability import evaluate

SCRIPT = Path(__file__).resolve().parents[1] / "trainkit" / "reliability.py"


def fixture(patterns, k):
    cases = [f"c{i}" for i in range(len(patterns))]
    runs = [f"r{i}" for i in range(len(patterns[0]))]
    return {"cases": cases, "runs": runs, "k": k}, [
        {"case_id": case, "run_id": run, "passed": bool(value)}
        for case, pattern in zip(cases, patterns) for run, value in zip(runs, pattern)]


def files(directory, manifest, outcomes):
    manifest_file = directory / "manifest.json"
    outcome_file = directory / "outcomes.json"
    manifest_file.write_text(json.dumps(manifest), encoding="utf-8")
    outcome_file.write_text(json.dumps(outcomes), encoding="utf-8")
    return [str(manifest_file), str(outcome_file), "--manifest-sha256",
            hashlib.sha256(manifest_file.read_bytes()).hexdigest()]


class TestReliability(unittest.TestCase):
    def test_exhaustive(self):
        count = 0
        for n in range(1, 9):
            for pattern in itertools.product((False, True), repeat=n):
                for k in range(1, n + 1):
                    rows = {r["metric"]: r["value"] for r in evaluate(*fixture([pattern], k))}
                    samples = list(itertools.combinations(pattern, k))
                    self.assertAlmostEqual(rows[f"pass_at_{k}"], sum(map(any, samples)) / len(samples))
                    self.assertAlmostEqual(rows[f"pass_all_{k}"], sum(map(all, samples)) / len(samples))
                    self.assertAlmostEqual(rows["pass_rate"], sum(pattern) / n)
                    self.assertEqual(rows["run_coverage"], 1.0)
                    count += 1
        self.assertEqual(count, 3586)

    def test_equal_mean_different_reliability(self):
        a = evaluate(*fixture([[1,1,1,1],[0,0,0,0]], 4))
        b = evaluate(*fixture([[1,1,0,0],[1,1,0,0]], 4))
        def means(rows):
            return {metric: sum(r["value"] for r in rows if r["metric"] == metric) / 2
                    for metric in ("pass_rate", "pass_at_4", "pass_all_4")}
        self.assertEqual(means(a), {"pass_rate": .5, "pass_at_4": .5, "pass_all_4": .5})
        self.assertEqual(means(b), {"pass_rate": .5, "pass_at_4": 1., "pass_all_4": 0.})

    def test_fail_closed_matrix(self):
        m, rows = fixture([[1,0],[0,1]], 2)
        for bad in (rows[:-1], rows + [rows[0]], rows[1:],
                    [dict(rows[0], passed=None)] + rows[1:],
                    [dict(rows[0], passed=1)] + rows[1:],
                    [dict(rows[0], passed="timeout")] + rows[1:],
                    [dict(rows[0], run_id="unknown")] + rows[1:],
                    [dict(rows[0], run_id=[])] + rows[1:]):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                evaluate(m, bad)
        for bad in (dict(m, k=True), dict(m, k=3), dict(m, runs=["r0","r0"]),
                    dict(m, cases=[]), dict(m, runs=[" r0", "r1"])):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                evaluate(bad, rows)

    def test_cli_integrity_and_no_partial_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            m, rows = fixture([[1,0]], 2)
            args = files(directory, m, rows)
            cmd = [sys.executable, str(SCRIPT), *args]
            proc = subprocess.run(cmd, capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            emitted = [json.loads(line) for line in proc.stdout.splitlines()]
            self.assertEqual(len(emitted), 4)
            self.assertEqual(emitted[0]["metadata"]["manifest_sha256"], args[-1])
            self.assertEqual(emitted[0]["metadata"]["outcomes_sha256"],
                             hashlib.sha256(Path(args[1]).read_bytes()).hexdigest())
            for invalid in ('[]', '[{"case_id":"c0","case_id":"c0"}]', '[NaN]',
                            json.dumps(rows[:-1]), json.dumps(rows + [rows[0]])):
                Path(args[1]).write_text(invalid, encoding="utf-8")
                proc = subprocess.run(cmd, capture_output=True, text=True)
                self.assertEqual((proc.returncode, proc.stdout), (2, ""))
            Path(args[0]).write_text(json.dumps(dict(m, runs=["r0"])), encoding="utf-8")
            proc = subprocess.run(cmd, capture_output=True, text=True)
            self.assertEqual((proc.returncode, proc.stdout), (2, ""))

    def test_trainkit_runner_and_artifacts(self):
        from click.testing import CliRunner
        from trainkit.cli import main
        from trainkit.artifacts import list_runs, load_summary, run_dir
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            base = directory / "runs"
            runner = CliRunner()
            for patterns, expected_code in (([[1,1,1,1],[0,0,0,0]], 0),
                                            ([[1,1,0,0],[1,1,0,0]], 1)):
                args = files(directory, *fixture(patterns, 4))
                common = ["run", "--script", str(SCRIPT), "--args", shlex.join(args),
                          "--strict", "--output-dir", str(base)]
                result = runner.invoke(main, common + ["--threshold", "pass_rate:0.5"])
                self.assertEqual(result.exit_code, 0, result.output)
                result = runner.invoke(main, common + ["--threshold", "pass_all_4:0.5"])
                self.assertEqual(result.exit_code, expected_code, result.output)
                rid = list_runs(base)[-1]
                summary = load_summary(rid, base)
                self.assertEqual(summary["metrics"]["pass_rate"]["mean"], .5)
                self.assertEqual(summary["metrics"]["run_coverage"]["mean"], 1.)
                self.assertEqual(len((run_dir(rid, base) / "results.jsonl").read_text().splitlines()), 8)
            Path(args[1]).write_text("[]", encoding="utf-8")
            result = runner.invoke(main, common + ["--threshold", "pass_all_4:0"])
            self.assertEqual(result.exit_code, 2, result.output)
            self.assertEqual(load_summary(list_runs(base)[-1], base)["metrics"], {})

    def test_trainkit_crash_timeout_and_invalid_metric(self):
        from trainkit.runner import run_evaluation
        with tempfile.TemporaryDirectory() as tmp:
            script = Path(tmp) / "fault.py"
            for code in ("raise RuntimeError('crash')", "import time; time.sleep(2)",
                         "print('{\"id\":\"c\",\"metric\":\"pass_rate\",\"value\":NaN}')"):
                script.write_text(code, encoding="utf-8")
                result = run_evaluation(script=str(script), timeout=.5, strict=True,
                                        thresholds={"pass_rate": 0.0})
                self.assertEqual(result[0], 2)
                self.assertEqual(result[1], [])
