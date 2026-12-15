# Changelog

## 1.0.0-alpha.1 (2026-12-15)

First release of **Flowise Backup**, a Windows desktop application built on the engine of
`flowise_workspace_backup.py`.

### Added
- CustomTkinter desktop interface: URL, masked API key with show/hide, destination folder with the native Windows
  folder picker, Create Backup, stage-based progress bar, live activity log, result summary (counts, problems,
  archive path, size, SHA-256) and Open Backup Folder.
- Background worker thread with a thread-safe event queue; inputs are disabled during a backup and the API key
  field is cleared when it finishes.
- Light and dark mode (follows Windows), Windows display scaling support, application icon.
- Clear messages with next steps for invalid input, HTTP 401/403/404/429/5xx, blocked redirects, TLS, DNS,
  connection and timeout errors, invalid responses, low disk space and permission problems.
- `--self-test`: offline end-to-end check of the packaged application.
- Automated tests (178), including a byte-for-byte regression test against the original script, and a
  PowerShell build with hash-locked dependencies, PyInstaller single-file build and packaged smoke test.

### Kept from the original script
- Same resources, endpoints, request order, workspace discovery and isolation rules, pagination checks,
  per-file layout, dependency map, manifest fields and status rules (`SELECTED_SCOPE_OK` / `PARTIAL`),
  checksums, ZIP and `.zip.sha256`.

### Changed compared with the original script
- Addresses are normalized: host name lower-cased, international names converted to punycode, default port
  `:443` and trailing dots or slashes removed. Plain HTTP, paths, queries and credentials are still refused.
- A pasted `Bearer ` prefix is removed from the API key.
- The destination is checked for write access and at least 50 MB of free space before the server is contacted.
- Network failures are reported as specific reasons (`TLS certificate verification failed`, `Request timed out`,
  `Server address could not be resolved`, `Connection refused`, `Network error`) instead of the single
  `Network/TLS/timeout error`. Low-level HTTP protocol errors are now handled instead of stopping the program.
- When every flow endpoint fails the same way (for example HTTP 401), the error says so directly.
- JSON with non-standard `NaN`/`Infinity` values is rejected as an invalid response.
- The client only allows the backup's own read-only routes.
- ZIP verification also compares the entry names, re-checks `checksums.sha256`, and reports corrupted
  compressed data as an integrity failure.
- If a backup stops after files were written, the incomplete folder is reported.
- `manifest.json` gains `generator`, `variableFieldsSaved`, and `detail` on failed resources (additions only).

### Removed
- Console prompts, `getpass`, the separate Tk token window process and the command-line options of the script.
  The original script is kept unchanged in `reference/` for command-line use.
