"""Exercise the real CLI through the loopback workspace, not a mocked runner."""
import io
import json
import os
from pathlib import Path
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile

import pytest

from trainkit.workspace import Workspace, serve
import trainkit.workspace_demo as demo


pytestmark = pytest.mark.skipif(os.name != "posix", reason="POSIX preview")


def wait(ws, jid):
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        job = ws.get(jid)
        if job["status"] != "running":
            if ws.thread:
                ws.thread.join(2)
            return job
        time.sleep(.03)
    pytest.fail("Real evaluation did not finish")


def test_real_loopback_vertical_slice(tmp_path):
    scripts = {"one": (Path(demo.__file__), "--features 1"),
               "two": (Path(demo.__file__), "--features 2")}
    ws = Workspace(tmp_path, scripts)
    server = serve(ws, 0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    url = server.origin
    def post(choice, token, minimum="0.75"):
        data = urllib.parse.urlencode(dict(choice=choice, timeout="10", metric="accuracy",
                                          minimum=minimum, token=token)).encode()
        return urllib.request.urlopen(url + "/start", data=data, timeout=5)
    try:
        assert b"TrainKit" in urllib.request.urlopen(url, timeout=5).read()
        with pytest.raises(urllib.error.HTTPError) as exc:
            post("one", "wrong")
        assert exc.value.code == 403
        with pytest.raises(urllib.error.HTTPError) as exc:
            post("unknown", ws.token)
        assert exc.value.code == 400
        with post("one", ws.token):
            pass
        first = wait(ws, ws.history()[0]["id"])
        assert first["status"] == "threshold_failed", first
        assert ws.summary(first)["metrics"]["accuracy"]["mean"] == .5
        with post("two", ws.token):
            pass
        second = wait(ws, ws.history()[0]["id"])
        assert second["status"] == "completed", second
        assert ws.summary(second)["metrics"]["accuracy"]["mean"] == 1
        assert ws.compare(first["id"], second["id"])["deltas"]["accuracy"]["delta"] == .5
        assert b"Comparison" in urllib.request.urlopen(
            url + "/compare?a=" + first["id"] + "&b=" + second["id"], timeout=5).read()
        exported = urllib.request.urlopen(url + "/export?id=" + second["id"], timeout=5).read()
        with zipfile.ZipFile(io.BytesIO(exported)) as z:
            assert json.loads(z.read("summary.json")) == ws.summary(second)
            assert len(z.read("results.jsonl").splitlines()) == 6
        assert b"accuracy" in urllib.request.urlopen(url + "/run?id=" + second["id"], timeout=5).read()
    finally:
        if ws.active:
            ws.cancel()
        if ws.thread:
            ws.thread.join(15)
        server.shutdown()
        server.server_close()
        thread.join(2)
        ws.close()
    recovered = Workspace(tmp_path, scripts)
    try:
        assert len(recovered.history()) == 2
        assert recovered.summary(recovered.get(second["id"]))["metrics"]["accuracy"]["mean"] == 1
        with pytest.raises(ValueError, match="already"):
            Workspace(tmp_path, scripts)
    finally:
        recovered.close()


def test_timeout_cancel_and_script_identity(tmp_path):
    slow = tmp_path / "slow.py"
    slow.write_text("import time\ntime.sleep(30)\n")
    ws = Workspace(tmp_path, {"slow": (slow, "")})
    try:
        timed = wait(ws, ws.start("slow", 1))
        assert timed["status"] == "evaluation_error", timed
        assert any("timed out" in w for w in ws.summary(timed)["warnings"])
        jid = ws.start("slow", 15)
        ws.cancel()
        assert wait(ws, jid)["status"] == "cancelled"
        slow.write_text("print('changed')\n")
        with pytest.raises(ValueError, match="changed"):
            ws.start("slow", 1)
    finally:
        if ws.active:
            ws.cancel()
        if ws.thread:
            ws.thread.join(15)
        ws.close()


def test_cli_bootstrap_ignores_project_module_and_keeps_project_cwd(tmp_path):
    marker = tmp_path / "shadow-imported"
    (tmp_path / "trainkit.py").write_text(
        "from pathlib import Path\n"
        "Path(%r).write_text('unexpected')\n" % str(marker)
    )
    script = tmp_path / "evaluation.py"
    script.write_text(
        "import json\n"
        "import os\n"
        "print(json.dumps({'id': 'cwd', 'metric': 'accuracy', "
        "'value': int(os.getcwd() == %r)}))\n" % str(tmp_path)
    )
    ws = Workspace(tmp_path, {"evaluation": (script, "")})
    try:
        job = wait(ws, ws.start("evaluation", 10))
        assert job["status"] == "completed", job
        assert ws.summary(job)["metrics"]["accuracy"]["mean"] == 1
        assert not marker.exists()
    finally:
        ws.close()


def test_engine_timeout_cleans_up_worker_process_group(tmp_path):
    started = tmp_path / "worker-started"
    finished = tmp_path / "worker-finished"
    script = tmp_path / "worker.py"
    worker = (
        "import pathlib,time\n"
        "pathlib.Path(%r).touch()\n"
        "time.sleep(1.5)\n"
        "pathlib.Path(%r).touch()\n" % (str(started), str(finished))
    )
    script.write_text(
        "import os,subprocess,sys,time\n"
        "subprocess.Popen([sys.executable, '-c', %r], "
        "stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)\n"
        "deadline = time.monotonic() + 1\n"
        "while not os.path.exists(%r) and time.monotonic() < deadline:\n"
        "    time.sleep(.01)\n"
        "time.sleep(30)\n" % (worker, str(started))
    )
    ws = Workspace(tmp_path, {"worker": (script, "")})
    try:
        job = wait(ws, ws.start("worker", 1))
        assert job["status"] == "evaluation_error", job
        assert started.exists()
        time.sleep(1.7)
        assert not finished.exists()
    finally:
        if ws.active:
            ws.cancel()
        ws.close()


def test_empty_metrics_are_inconclusive_even_with_threshold(tmp_path):
    empty = tmp_path / "empty.py"
    empty.write_text("# Successful execution without measurements\n")
    ws = Workspace(tmp_path, {"empty": (empty, "")})
    try:
        first = wait(ws, ws.start("empty", 10, "accuracy", "0.75"))
        second = wait(ws, ws.start("empty", 10, "accuracy", "0.75"))
        for job in (first, second):
            assert job["status"] == "inconclusive"
            assert job["exit_code"] == 1
            assert not ws.summary(job)["metrics"]
        with pytest.raises(ValueError):
            ws.compare(first["id"], second["id"])
        # Existing records from the previous preview may carry the old status.
        for job in (first, second):
            job["status"] = "threshold_failed"
            ws.save(job)
        with pytest.raises(ValueError, match="requires measured metrics"):
            ws.compare(first["id"], second["id"])
    finally:
        ws.close()
