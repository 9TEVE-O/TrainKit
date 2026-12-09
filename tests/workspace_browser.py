"""Real browser acceptance and screenshot capture for the bundled demo only."""
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
from playwright.sync_api import sync_playwright, expect


def main():
    evidence = Path("browser-evidence").resolve()
    evidence.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory() as directory:
        proc = subprocess.Popen(
            [sys.executable, "-m", "trainkit.workspace", "--project-dir", directory,
             "--demo", "--port", "0"], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True,
        )
        try:
            line = proc.stdout.readline()
            assert line.startswith("Open http://127.0.0.1:"), line
            url = line.split()[1]
            with sync_playwright() as pw:
                browser = pw.chromium.launch()
                page = browser.new_page(viewport={"width": 1280, "height": 900},
                                        device_scale_factor=1)
                page.goto(url)
                expect(page.get_by_role("heading", name="TrainKit")).to_be_visible()
                expect(page.get_by_text("No evaluations yet.")).to_be_visible()
                def evaluate(choice, status):
                    page.locator("select[name=choice]").select_option(label=choice)
                    page.locator("input[name=metric]").fill("accuracy")
                    page.locator("input[name=minimum]").fill("0.75")
                    page.get_by_role("button", name="Run evaluation").click()
                    expect(page.get_by_text(status, exact=True).first).to_be_visible(timeout=15000)
                    return page.get_by_role("link", name=choice, exact=True).get_attribute("href")
                first = evaluate("One-feature classifier", "threshold_failed")
                second = evaluate("Two-feature classifier", "completed")
                page.screenshot(path=str(evidence / "01-dashboard.png"), full_page=True)
                page.goto(url + first)
                expect(page.get_by_text("Minimum-mean threshold breached.", exact=False)).to_be_visible()
                page.screenshot(path=str(evidence / "02-threshold-failure.png"), full_page=True)
                page.goto(url + second)
                expect(page.get_by_text("Minimum-mean threshold met.", exact=False)).to_be_visible()
                page.screenshot(path=str(evidence / "03-results.png"), full_page=True)
                with page.expect_download() as download:
                    page.get_by_role("link", name="Download evidence ZIP").click()
                download.value.save_as(evidence / "evaluation.zip")
                page.goto(url)
                page.locator("select[name=a]").select_option(value=first.split("=")[1])
                page.locator("select[name=b]").select_option(value=second.split("=")[1])
                page.get_by_role("button", name="Compare").click()
                expect(page.get_by_role("heading", name="Comparison")).to_be_visible()
                expect(page.get_by_role("cell", name="0.5", exact=True).last).to_be_visible()
                page.screenshot(path=str(evidence / "04-comparison.png"), full_page=True)
                mobile = browser.new_page(viewport={"width": 390, "height": 844},
                                          device_scale_factor=1, is_mobile=True,
                                          has_touch=True)
                mobile.goto(url)
                expect(mobile.get_by_role("button", name="Run evaluation")).to_be_visible()
                assert mobile.evaluate("document.documentElement.scrollWidth <= innerWidth")
                mobile.screenshot(path=str(evidence / "05-mobile-viewport.png"), full_page=True)
                browser.close()
        finally:
            if proc.poll() is None:
                proc.send_signal(signal.SIGINT)
                try:
                    proc.wait(timeout=15)
                except subprocess.TimeoutExpired as exc:
                    proc.kill()
                    proc.wait()
                    raise AssertionError("Workspace shutdown timed out; forced termination required.") from exc
            assert proc.returncode == 0, f"Workspace exited with status {proc.returncode}"
    print("Browser acceptance and five screenshots completed; workspace exited successfully.")


if __name__ == "__main__":
    main()
