# Building Flowise Backup

## Requirements

- Windows 10 or 11, x64, in a desktop session (GUI tests and the smoke test open windows).
- Python **3.15.x x64** from python.org or the Python install manager (`py install 3.15`). Tested with 3.15.2.
- Internet access to PyPI for the first dependency install (hash-verified).
- Optional: Git for Windows. Its `openssl.exe` is used to create a throwaway certificate for the TLS rejection
  test; without it that single test is skipped.

## One-command build

```powershell
powershell -ExecutionPolicy Bypass -File .\build.ps1
```

Options: `-Python C:\path\to\python.exe` (interpreter for `.venv`), `-SkipTests`, `-SkipSmokeTest`.

The script:

1. Creates `.venv` (if missing) and installs `requirements-dev.lock` with `pip --require-hashes`.
2. Regenerates the icon (`assets/app.ico`) with `tools/make_icon.py`.
3. Runs the automated tests (`pytest`). Any failure stops the build.
4. Builds `dist/FlowiseBackup.exe` from `packaging/FlowiseBackup.spec`
   (single file, windowed, no UPX, embedded icon and version resource).
5. Runs `tools/smoke_test.ps1` against the executable:
   - static checks: x64, GUI subsystem (no console), version `1.0.0-alpha.1`, `asInvoker` manifest, no UPX sections;
   - `--self-test`: a full offline backup through the real GUI, including CustomTkinter asset loading;
   - a normal launch: the window appears, no console, responsive, closes with exit code 0.
6. Writes `dist/FlowiseBackup.exe.sha256` and prints the size and SHA-256.

## Manual steps

```powershell
py -3.15 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --require-hashes -r requirements-dev.lock
.\.venv\Scripts\python.exe -m pytest
.\.venv\Scripts\python.exe -m PyInstaller --noconfirm --clean packaging\FlowiseBackup.spec
.\tools\smoke_test.ps1
```

Run from source without building: `$env:PYTHONPATH='src'; .\.venv\Scripts\python.exe -m flowise_backup`.

Regenerate the README screenshot (random demo workspace, neutral paths, no network):
`.\.venv\Scripts\python.exe tools\screenshot.py docs\screenshot.png --mode demo --scale 1.5`.

## Dependencies

| File | Purpose |
|---|---|
| `requirements.txt` | runtime: `customtkinter==6.0.0`, `darkdetect==0.8.0`, `packaging==26.4` |
| `requirements-dev.txt` | build and test tools, pinned |
| `requirements-dev.lock` | the complete environment with SHA-256 hashes, used by `build.ps1` |

To update a dependency, edit `requirements-dev.txt`, then regenerate the lock with
`pip install --dry-run --ignore-installed --report report.json -r requirements-dev.txt` and copy each
`name==version` with its `sha256` into `requirements-dev.lock` (the format already in the file).

## Tests

All tests use synthetic API responses (`flowise_backup.selftest.FakeOpener`) or local throwaway servers on
`127.0.0.1`. They never contact a real Flowise server or use real keys.

| File | Covers |
|---|---|
| `test_validation.py` | URL normalization and rejection, API key checks, destination folder, disk space, permissions |
| `test_client.py` | read-only route allowlist, GET + Bearer header, HTTP 401/403/404/429/5xx/3xx, TLS, DNS, refused, timeouts (real sockets), invalid JSON, size limit, pagination, real redirect and untrusted-certificate servers |
| `test_backup.py` | workspace discovery, multiple/missing workspace IDs, Agentflow and Custom Tool export, variable value exclusion, partial results, anchor change, dependency map, ZIP and SHA-256 integrity, tampering, progress stages, disk-full and permission errors |
| `test_regression.py` | runs the original `flowise_workspace_backup.py` and the new engine on identical data in six scenarios; files must be byte-identical (manifest may only add fields) |
| `test_worker.py` | worker thread lifecycle, event order, error mapping, key released after the run |
| `test_gui.py` | the real window: input validation, disabled inputs while running, progress, complete/partial/failed results, key cleared, events handled on the main thread |
| `test_security.py` | the key never reaches disk, ZIP, events or errors; only allowed GETs; no hard-coded endpoints; no persistence/telemetry code |
| `test_packaging.py` | icon structure, version resource, spec settings |

## Code signing (recommended before distribution)

The build is unsigned. To reduce SmartScreen and antivirus warnings, sign the executable with your
organization's certificate after building, then recompute the checksum:

```powershell
signtool sign /fd SHA256 /tr http://timestamp.digicert.com /td SHA256 /a dist\FlowiseBackup.exe
```

## Project layout

```
src/flowise_backup/
  app.py            entry point (GUI, or --self-test)
  gui.py            CustomTkinter window; reads worker events from a queue
  worker.py         background thread running one backup
  validation.py     URL / API key / destination checks
  client.py         read-only HTTPS client, pagination
  backup.py         orchestration: discovery, export, manifest, archive
  serialization.py  JSON files in the original layout
  dependencies.py   dependency map
  archive.py        checksums, ZIP, verification
  events.py         progress events
  errors.py         user-facing errors and hints
  resources.py      endpoints and labels
  icon.py           application icon renderer
  selftest.py       synthetic Flowise API and offline self-test
packaging/          PyInstaller spec, version resource, launcher
tools/              icon generator, smoke test, screenshot helper
reference/          original flowise_workspace_backup.py (baseline)
tests/
```
