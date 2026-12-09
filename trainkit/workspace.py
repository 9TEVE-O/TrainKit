"""Local-only graphical workspace for the existing TrainKit CLI.

Run with python -m trainkit.workspace --help. Only operator-approved scripts
are selectable. This is not a sandbox for hostile Python code.
"""
from __future__ import annotations

import argparse
import html
try:
    import fcntl
except ImportError:  # Windows: launch rejects unsupported execution explicitly
    fcntl = None
import io
import json
import math
import os
from pathlib import Path
import re
import secrets
import signal
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit
import zipfile

from trainkit.artifacts import load_summary, list_runs
from trainkit.diff import diff_runs
from trainkit.runner import hash_script

FILES = ("summary.json", "results.jsonl", "stdout.log", "stderr.log")
RUN_ID = re.compile(r"\d{8}T\d{6}Z_[a-f0-9]{8}(?:-\d{3,})?")
JOB_ID = re.compile(r"[a-f0-9]{32}")


def esc(value):
    return html.escape(str(value), quote=True)


def formatted(value):
    return esc(json.dumps(value, indent=2, ensure_ascii=False))


def metric_meter(name, value):
    """Use a 0–1 scale only for metrics with that documented range."""
    if name not in ("accuracy", "f1", "precision", "recall", "bleu", "rouge"):
        return ""
    if not isinstance(value, (float, int)) or not math.isfinite(value) or not 0 <= value <= 1:
        return ""
    return '<meter min="0" max="1" value="%.12g" aria-label="%s"></meter>' % (value, esc(name))


class Workspace:
    def __init__(self, root, scripts):
        if os.name != "posix":
            raise RuntimeError("This preview requires POSIX process groups (Linux/macOS).")
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        storage = self.root / ".trainkit"
        self.base = storage / "workspace"
        self.jobs = self.base / "jobs"
        self.runs = self.base / "runs"
        for path in (storage, self.base, self.jobs, self.runs):
            if path.is_symlink():
                raise ValueError("Workspace data directories must not be symlinks.")
            path.mkdir(mode=0o700, exist_ok=True)
        if not self.base.resolve().is_relative_to(self.root):
            raise ValueError("Workspace directory escapes project.")
        self.scripts = {}
        for name, (path, args) in scripts.items():
            path = Path(path).resolve(strict=True)
            if not path.is_file() or path.suffix != ".py":
                raise ValueError("Approved script must be a Python file.")
            self.scripts[name] = (path, args, hash_script(path))
        if not self.scripts:
            raise ValueError("No approved scripts.")
        self.lock = threading.RLock()
        self.active = None
        self.proc = None
        self.thread = None
        self.cancelled = False
        self.closed = False
        self.token = secrets.token_urlsafe(32)
        lock_path = self.base / "instance.lock"
        fd = os.open(lock_path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        self.instance_lock = os.fdopen(fd, "r+")
        try:
            fcntl.flock(self.instance_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self.instance_lock.close()
            raise ValueError("This project already has an open workspace.")
        for job in self.history():
            if job["status"] == "running":
                job["status"] = "interrupted"
                self.save(job)

    def close(self):
        with self.lock:
            self.closed = True
            if self.active:
                self.cancel()
            thread = self.thread
        if thread:
            thread.join()
        with self.lock:
            self.instance_lock.close()

    def save(self, job):
        path = self.jobs / (job["id"] + ".json")
        temp = path.with_suffix(".tmp")
        temp.write_text(json.dumps(job, indent=2), encoding="utf-8")
        os.replace(temp, path)

    def get(self, job_id):
        if not JOB_ID.fullmatch(job_id):
            raise ValueError("Invalid job ID.")
        path = self.jobs / (job_id + ".json")
        if path.is_symlink() or not path.is_file():
            raise ValueError("Unknown job.")
        job = json.loads(path.read_text(encoding="utf-8"))
        if job.get("id") != job_id:
            raise ValueError("Invalid job record.")
        return job

    def history(self):
        items = []
        for path in self.jobs.glob("*.json"):
            try:
                items.append(self.get(path.stem))
            except (ValueError, OSError):
                continue
        return sorted(items, key=lambda j: j["started"], reverse=True)

    def start(self, choice, timeout, metric="", minimum=""):
        with self.lock:
            if self.closed:
                raise ValueError("Workspace is closed.")
            if self.active:
                raise ValueError("An evaluation is already running.")
            if choice not in self.scripts:
                raise ValueError("Choose an approved evaluation.")
            path, args, approved_hash = self.scripts[choice]
            if hash_script(path) != approved_hash:
                raise ValueError("Approved script changed; restart and approve it again.")
            timeout = int(timeout)
            if not 1 <= timeout <= 300:
                raise ValueError("Timeout must be 1–300 seconds.")
            threshold = None
            if metric or minimum:
                if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_.-]{0,63}", metric):
                    raise ValueError("Invalid threshold metric.")
                value = float(minimum)
                if not math.isfinite(value):
                    raise ValueError("Threshold must be finite.")
                threshold = [metric, value]
            job = dict(id=secrets.token_hex(16), choice=choice, script=str(path),
                       script_hash=approved_hash, args=args, timeout=timeout,
                       threshold=threshold, started=time.time(), status="running")
            self.save(job)
            self.active = job["id"]
            self.cancelled = False
            self.thread = threading.Thread(target=self._execute, args=(job,))
            self.thread.start()
            return job["id"]

    def _execute(self, job):
        cmd = [sys.executable, "-c",
               "import sys; sys.path.pop(0); from trainkit.cli import main; main()",
               "run", "--script", job["script"], "--strict",
               "--timeout", str(job["timeout"]), "--output-dir", str(self.runs)]
        if job["args"]:
            cmd.extend(["--args=" + job["args"]])
        if job["threshold"]:
            metric, value = job["threshold"]
            cmd.extend(["--threshold", "%s:%s" % (metric, value)])
        # Do not forward ambient API tokens and other environment variables.
        # This does NOT prevent trusted scripts reading files as the local user.
        env = {k: os.environ[k] for k in ("PATH", "LANG", "LC_ALL", "TMPDIR")
               if k in os.environ}
        out = self.jobs / (job["id"] + ".stdout")
        err = self.jobs / (job["id"] + ".stderr")
        try:
            with out.open("xb") as stdout, err.open("xb") as stderr:
                with self.lock:
                    if self.cancelled:
                        job["status"] = "cancelled"
                        return
                    self.proc = subprocess.Popen(cmd, cwd=self.root, env=env,
                                                 stdout=stdout, stderr=stderr,
                                                 start_new_session=True)
                    proc = self.proc
                try:
                    proc.wait(timeout=job["timeout"] + 10)
                except subprocess.TimeoutExpired:
                    job["status"] = "timeout"
                finally:
                    self._kill(proc)
                    proc.wait()
                with self.lock:
                    if self.cancelled:
                        job["status"] = "cancelled"
                    elif job["status"] == "running":
                        job["exit_code"] = proc.returncode
                        if out.stat().st_size > 2_000_000:
                            raise ValueError("CLI summary too large.")
                        summary = json.loads(out.read_text(encoding="utf-8"))
                        rid = summary["run_id"]
                        directory = self.run_path(rid)
                        if not all((directory / f).is_file() for f in FILES):
                            raise ValueError("Incomplete engine artefacts.")
                        persisted = load_summary(rid, self.runs)
                        if persisted != summary or summary["exit_code"] != proc.returncode:
                            raise ValueError("CLI output and stored summary disagree.")
                        if summary.get("model_hash") != job["script_hash"]:
                            raise ValueError("Script identity differs from approval.")
                        job["run_id"] = rid
                        job["status"] = {0: "completed", 1: "threshold_failed",
                                         2: "evaluation_error"}.get(proc.returncode, "error")
                        if proc.returncode in (0, 1) and not summary.get("metrics"):
                            job["status"] = "inconclusive"
        except Exception as exc:
            job["status"] = "cancelled" if self.cancelled else "error"
            job["error"] = str(exc)
        finally:
            with self.lock:
                job["finished"] = time.time()
                try:
                    self.save(job)
                finally:
                    self.proc = None
                    self.active = None

    @staticmethod
    def _kill(proc):
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass

    def cancel(self):
        with self.lock:
            if not self.active:
                raise ValueError("No active evaluation.")
            self.cancelled = True
            if self.proc:
                self._kill(self.proc)

    def run_path(self, rid):
        if not RUN_ID.fullmatch(rid):
            raise ValueError("Invalid engine run ID.")
        path = self.runs / rid
        if path.is_symlink() or not path.is_dir() or path.resolve().parent != self.runs.resolve():
            raise ValueError("Unknown run directory.")
        for f in FILES:
            if (path / f).is_symlink():
                raise ValueError("Symlink artefacts are not allowed.")
        return path

    def summary(self, job):
        rid = job.get("run_id")
        if not rid:
            raise ValueError("No completed engine artefacts.")
        self.run_path(rid)
        return load_summary(rid, self.runs)

    def compare(self, a, b):
        ja, jb = self.get(a), self.get(b)
        if a == b or any(j["status"] not in ("completed", "threshold_failed") for j in (ja, jb)):
            raise ValueError("Choose two distinct measured runs.")
        sa, sb = self.summary(ja), self.summary(jb)
        if not sa.get("metrics") or not sb.get("metrics"):
            raise ValueError("Comparison requires measured metrics in both runs.")
        if sa.get("model_hash") != sb.get("model_hash"):
            raise ValueError("Different evaluation script identities; comparison blocked.")
        def sample_keys(j):
            path = self.run_path(j["run_id"]) / "results.jsonl"
            if path.stat().st_size > 20_000_000:
                raise ValueError("Sample file exceeds preview comparison limit.")
            with path.open(encoding="utf-8") as stream:
                return sorted((str(row["id"]), str(row["metric"]), str(row.get("split", "")),
                               str(row.get("label", ""))) for row in map(json.loads, stream))
        if sample_keys(ja) != sample_keys(jb):
            raise ValueError("Sample identities, labels or metric coverage differ.")
        # Full undiscriminated IDs are ambiguous prefixes after a same-second
        # collision. Resolve exact IDs to native indices, then verify the pair.
        ids = list_runs(self.runs)
        result = diff_runs(str(ids.index(ja["run_id"])), str(ids.index(jb["run_id"])), self.runs)
        if (result["base_run"], result["compare_run"]) != (ja["run_id"], jb["run_id"]):
            raise ValueError("Run identities changed during comparison.")
        return dict(result, methodology="Matched script hash and sample/metric/label keys; "
                    "dataset bytes and model weights are not independently verified.",
                    base_config=ja, compare_config=jb)

    def export(self, job):
        self.summary(job)
        directory = self.run_path(job["run_id"])
        if sum((directory / f).stat().st_size for f in FILES) > 32_000_000:
            raise ValueError("Export exceeds preview size limit.")
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as archive:
            for name in FILES:
                archive.write(directory / name, name)
            archive.writestr("workspace.json", json.dumps(job, indent=2))
        return buf.getvalue()


CSS = """
:root{color-scheme:light dark;font:16px system-ui,sans-serif}
body{max-width:1050px;margin:auto;padding:24px;line-height:1.55}
header{border-bottom:1px solid #888;padding-bottom:16px;margin-bottom:24px}
h1,h2,h3{line-height:1.2} h1{margin:0;font-size:2.2rem}
small,.muted{opacity:.8} section{border:1px solid #8885;border-radius:12px;padding:20px;margin:16px 0}
form{display:flex;flex-wrap:wrap;align-items:end;gap:12px}
label{display:grid;gap:5px} input,select,button{font:inherit;padding:9px;border:1px solid #888;border-radius:6px;max-width:100%}
button{cursor:pointer;background:#176b61;color:white;border:0}
a{color:inherit;text-decoration:underline} table{width:100%;border-collapse:collapse}
th,td{text-align:left;padding:10px;border-bottom:1px solid #8885}
pre{white-space:pre-wrap;overflow-wrap:anywhere;font-size:.85rem;max-height:360px;overflow:auto}
.scroll{overflow:auto}.status{font-weight:650}.error{border-left:4px solid #c64d38;padding:12px}
meter{display:block;width:100%;min-width:65px;height:14px;margin-top:6px}
.stats{display:grid;grid-template-columns:repeat(auto-fit,minmax(125px,1fr));gap:12px;margin-bottom:14px}
.stat{border:1px solid #8885;border-radius:8px;padding:12px}.stat strong{display:block;font-size:1.5rem}
.status-note{padding:10px;border-left:3px solid #176b61;background:#8881}
select,input{box-sizing:border-box;width:100%} label{min-width:0;max-width:100%}
@media(max-width:650px){body{padding:12px}section{padding:12px}label{width:100%}table{font-size:.85rem}}
"""


class Handler(BaseHTTPRequestHandler):
    @property
    def ws(self):
        return self.server.workspace

    def permitted(self):
        return self.headers.get("Host") == self.server.host_header

    def send(self, data, status=200, kind="text/html; charset=utf-8", filename=None):
        if isinstance(data, str):
            data = data.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "same-origin")
        self.send_header("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'")
        if filename:
            self.send_header("Content-Disposition", 'attachment; filename="%s"' % filename)
        self.end_headers()
        self.wfile.write(data)

    def page(self, content, status=200, refresh=False):
        meta = '<meta http-equiv="refresh" content="2">' if refresh else ""
        self.send('<!doctype html><html lang="en"><meta charset="utf-8">'
                  '<meta name="viewport" content="width=device-width, initial-scale=1">'
                  '<title>TrainKit workspace</title>' + meta + '<style>' + CSS +
                  '</style><header><small>LAB AI &amp; Tech Solutions · Local preview</small>'
                  '<h1><a href="/">TrainKit</a></h1><p>Evaluation workspace · ' +
                  esc(self.ws.root.name) + '</p></header>' + content + '</html>', status)

    def error(self, exc, status=400):
        self.page('<p class="error">' + esc(exc) + '</p><a href="/">Return to workspace</a>', status)

    def hidden(self):
        return '<input type="hidden" name="token" value="' + esc(self.ws.token) + '">'

    def dashboard(self):
        with self.ws.lock:
            jobs = self.ws.history()
            active = self.ws.active
        counts = (("Stored jobs", len(jobs)), ("Measured", sum(j["status"] in ("completed", "threshold_failed") for j in jobs)),
                  ("Threshold failed", sum(j["status"] == "threshold_failed" for j in jobs)),
                  ("Active", int(bool(active))))
        stats = '<div class="stats">' + "".join(
            '<div class="stat"><small>%s</small><strong>%s</strong></div>' % (esc(label), value)
            for label, value in counts) + '</div>'
        options = "".join('<option value="%s">%s</option>' % (esc(name), esc(name))
                          for name in self.ws.scripts)
        run_options = "".join('<option value="%s">%s · %s</option>' %
                              (j["id"], esc(j["choice"]), esc(j["run_id"]))
                              for j in jobs if j.get("run_id") and
                              j["status"] in ("completed", "threshold_failed"))
        rows = []
        for j in jobs:
            accuracy = "—"
            if j.get("run_id"):
                try:
                    value = self.ws.summary(j).get("metrics", {}).get("accuracy", {}).get("mean")
                    if value is not None:
                        accuracy = esc("%.6g" % value) + metric_meter("accuracy", value)
                except (ValueError, OSError, TypeError, KeyError):
                    accuracy = "Unavailable"
            rows.append('<tr><td><a href="/run?id=%s">%s</a></td><td>%s</td><td>%s</td><td>%s</td></tr>' %
                        (j["id"], esc(j["choice"]), esc(j["status"]), accuracy,
                         esc(time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(j["started"])))))
        rows = "".join(rows)
        if active:
            execution = '<p class="status">Running — waiting for actual engine output.</p><form action="/cancel" method="post">' + self.hidden() + '<button>Cancel evaluation</button></form>'
        else:
            execution = '<form action="/start" method="post">' + self.hidden() + \
                '<label>Approved evaluation<select name="choice">' + options + '</select></label>' \
                '<label>Timeout (seconds)<input type="number" name="timeout" min="1" max="300" value="60" required></label>' \
                '<label>Minimum-mean metric (optional)<input name="metric" placeholder="accuracy"></label>' \
                '<label>Minimum value<input name="minimum" type="number" step="any"></label><button>Run evaluation</button></form>'
        self.page(stats + '<section><h2>Evaluation</h2>' + execution +
                  '<p class="muted">Only scripts approved at launch can run. Engine output is buffered; no estimated progress.</p></section>'
                  '<section><h2>Run history</h2><div class="scroll"><table><thead><tr><th>Evaluation</th><th>Status</th><th>Accuracy</th><th>Started (local)</th></tr></thead><tbody>' +
                  (rows or '<tr><td colspan="4">No evaluations yet.</td></tr>') +
                  '</tbody></table></div></section><section><h2>Compare measured runs</h2>'
                  '<form action="/compare" method="get"><label>Baseline<select required name="a">' +
                  run_options + '</select></label><label>Candidate<select required name="b">' +
                  run_options + '</select></label><button>Compare</button></form></section>', refresh=bool(active))

    def show_run(self, jid):
        job = self.ws.get(jid)
        content = '<section><h2>' + esc(job["choice"]) + '</h2><p class="status">' + esc(job["status"]) + '</p>'
        if job.get("run_id"):
            summary = self.ws.summary(job)
            threshold = job.get("threshold")
            if threshold:
                name, minimum = threshold
                actual = summary["metrics"].get(name, {}).get("mean")
                if job["status"] == "evaluation_error":
                    decision = "Evaluation error; acceptance not established."
                elif actual is None:
                    decision = "Threshold metric missing; acceptance failed."
                else:
                    decision = ("Minimum-mean threshold met." if actual >= minimum else "Minimum-mean threshold breached.")
                content += '<p class="status-note">' + esc("%s Required %s ≥ %.6g; measured %s." %
                    (decision, name, minimum, "unavailable" if actual is None else "%.6g" % actual)) + '</p>'
            else:
                content += '<p class="status-note">No acceptance threshold configured.</p>'
            if summary.get("warnings"):
                content += '<p class="error">Engine warnings are present. Review them before interpreting the result.</p>'
            rows = "".join('<tr><td>%s</td><td>%.6g%s</td><td>%.6g</td><td>%.6g</td><td>%s</td></tr>' %
                           (esc(name), m["mean"], metric_meter(name, m["mean"]), m["min"], m["max"], esc(m["count"]))
                           for name, m in summary["metrics"].items())
            content += '<div class="scroll"><table><tr><th>Metric</th><th>Mean</th><th>Min</th><th>Max</th><th>Samples</th></tr>' + rows + '</table></div>'
            content += '<p><a href="/export?id=' + jid + '">Download evidence ZIP</a></p>'
            content += '<details><summary>Engine metadata and warnings</summary><pre>' + formatted(summary) + '</pre></details>'
            directory = self.ws.run_path(job["run_id"])
            for name in ("results.jsonl", "stdout.log", "stderr.log"):
                with (directory / name).open("rb") as stream:
                    preview = stream.read(65537)
                content += '<details><summary>' + esc(name) + ' (first 64 KiB)</summary><pre>' + esc(preview[:65536].decode("utf-8", "replace")) + '</pre></details>'
        else:
            for suffix in (".stdout", ".stderr"):
                path = self.ws.jobs / (jid + suffix)
                if path.is_file() and not path.is_symlink():
                    with path.open("rb") as stream:
                        preview = stream.read(65536)
                    content += '<details><summary>CLI ' + esc(suffix[1:]) + '</summary><pre>' + esc(preview.decode("utf-8", "replace")) + '</pre></details>'
        content += '<details><summary>Execution configuration</summary><pre>' + formatted(job) + '</pre></details></section>'
        self.page(content, refresh=job["status"] == "running")

    def do_GET(self):
        if not self.permitted():
            self.send("Invalid host", 403, "text/plain")
            return
        try:
            url = urlsplit(self.path)
            query = parse_qs(url.query, max_num_fields=4)
            if url.path == "/":
                self.dashboard()
            elif url.path == "/run":
                self.show_run(query["id"][0])
            elif url.path == "/compare":
                result = self.ws.compare(query["a"][0], query["b"][0])
                rows = "".join('<tr><td>%s</td><td>%s%s</td><td>%s%s</td><td>%s</td></tr>' %
                               (esc(name), esc(m["base"]), metric_meter(name, m["base"]),
                                esc(m["compare"]), metric_meter(name, m["compare"]), esc(m["delta"]))
                               for name, m in result["deltas"].items())
                self.page('<section><h2>Comparison</h2><p>' + esc(result["methodology"]) +
                          '</p><p>Delta is candidate minus baseline, not a universal improvement score.</p>'
                          '<div class="scroll"><table><tr><th>Metric</th><th>Baseline</th><th>Candidate</th><th>Delta</th></tr>' +
                          rows + '</table></div><details><summary>Evidence and configuration</summary><pre>' +
                          formatted(result) + '</pre></details></section>')
            elif url.path == "/export":
                job = self.ws.get(query["id"][0])
                self.send(self.ws.export(job), kind="application/zip", filename=job["id"] + ".zip")
            else:
                self.error("Not found", 404)
        except (ValueError, KeyError, OSError, TypeError) as exc:
            self.error(exc)

    def do_POST(self):
        if not self.permitted() or self.headers.get("Origin", self.server.origin) != self.server.origin:
            self.send("Forbidden", 403, "text/plain")
            return
        try:
            if self.headers.get("Content-Type") != "application/x-www-form-urlencoded":
                raise ValueError("Invalid form type.")
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= 4096:
                raise ValueError("Invalid request length.")
            fields = parse_qs(self.rfile.read(size).decode("utf-8"), keep_blank_values=True, max_num_fields=8)
            if any(len(v) != 1 for v in fields.values()):
                raise ValueError("Repeated fields.")
            fields = {k: v[0] for k, v in fields.items()}
            if not secrets.compare_digest(fields.pop("token", ""), self.ws.token):
                self.send("Forbidden", 403, "text/plain")
                return
            if self.path == "/start" and set(fields) == {"choice", "timeout", "metric", "minimum"}:
                self.ws.start(**fields)
            elif self.path == "/cancel" and not fields:
                self.ws.cancel()
            else:
                raise ValueError("Unknown action or invalid fields.")
            self.send_response(303)
            self.send_header("Location", "/")
            self.end_headers()
        except (ValueError, OSError, TypeError) as exc:
            self.error(exc)


def serve(workspace, port=8765):
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    server.workspace = workspace
    server.host_header = "127.0.0.1:%s" % server.server_port
    server.origin = "http://" + server.host_header
    return server


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project-dir", required=True)
    parser.add_argument("--script", type=Path, help="Explicitly approve a trusted script at launch")
    parser.add_argument("--args", default="", help="Fixed script arguments, not editable from browser")
    parser.add_argument("--demo", action="store_true", help="Approve the bundled real classifier evaluation")
    parser.add_argument("--port", type=int, default=8765)
    opts = parser.parse_args()
    if bool(opts.script) == bool(opts.demo):
        parser.error("Choose either --script or --demo.")
    if opts.demo:
        demo = Path(__file__).with_name("workspace_demo.py")
        scripts = {"One-feature classifier": (demo, "--features 1"),
                   "Two-feature classifier": (demo, "--features 2")}
    else:
        scripts = {opts.script.name: (opts.script, opts.args)}
    workspace = Workspace(opts.project_dir, scripts)
    server = serve(workspace, opts.port)
    print("Open " + server.origin + " in your local browser. Ctrl+C to stop.", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        workspace.close()
        server.server_close()


if __name__ == "__main__":
    main()
