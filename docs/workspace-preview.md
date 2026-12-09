# TrainKit local workspace — development preview

The existing CLI remains unchanged. The workspace launches real TrainKit
script-mode evaluations, reads native artefacts, and invokes the existing
comparison engine. No cloud service, account, AI API or extra package is needed.

## Launch (Linux/macOS, Python 3.9+)

From a checkout of this development branch:

    python -m pip install -e .
    python -m trainkit.workspace --project-dir ./demo-project --demo

Open the printed loopback address (normally http://127.0.0.1:8765) on the same device.
Run the one-feature and two-feature classifiers with minimum accuracy 0.75.
They train nearest-centroid classifiers on a tiny fixed labelled training set
and evaluate actual predictions on six separate held-out samples. This is an
educational demonstration, not a production benchmark. Inspect both runs,
compare them, and download a ZIP. Stop with Ctrl+C and restart using the same
project directory to recover history.

For a trusted local evaluation script:

    python -m trainkit.workspace --project-dir ./my-project --script /absolute/path/eval.py

Use --args at launch to fix arguments if required. Choose a project directory
per launch. The browser cannot supply arbitrary scripts, arguments or commands.

Workspace data is stored under PROJECT/.trainkit/workspace/; the runs directory
uses native TrainKit artefact format. Back up this directory with the app stopped.
The original CLI remains available and its ordinary runs are not migrated.

## Boundaries

Loopback only, exact Host check, per-session CSRF token, no shell command mode,
operator-approved script identities, bounded execution time, POSIX process-group
cancellation, no ambient API token forwarding. Only trusted scripts are supported;
the application is not a container or OS sandbox. Scripts run with the local
user's filesystem permissions. No public/LAN binding, credential entry, resource
quota, multi-user support, mobile remote connection or Windows support is
provided by this preview. The engine buffers output; active status is real but
there is no sample-by-sample progress. A forced application or machine crash
may leave a child or incomplete native run; interrupted jobs are not classified
as successful on restart. Comparison checks script and sample keys, not model
weights or dataset bytes. Thresholds are minimum means as implemented by TrainKit.
No AI interpretations are enabled. Browser visual testing and independent
security review are still required before a readiness claim.

## Verification

Run python -m pytest tests/test_workspace.py -v, then the original full suite.
The workspace tests execute the actual CLI, exercise loopback HTTP, reject
invalid selections and CSRF, measure two classifiers, compare native results,
export evidence, reopen stored data and exercise timeout/cancellation.

For actual browser acceptance on the bundled public demonstration only, install
Playwright 1.56.0 as a test dependency, install its Chromium browser, and run
`python tests/workspace_browser.py`. The PR browser workflow captures five
screenshots and a real evaluation evidence ZIP as a CI artefact. The mobile
viewport is emulated; it does not establish Android device installation.
