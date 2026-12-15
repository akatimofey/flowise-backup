# Flowise Backup

**Workspace Configuration Backup** for [Flowise](https://github.com/FlowiseAI/Flowise): a portable Windows x64
desktop application that makes a read-only backup of one Flowise workspace's configuration into a verified ZIP
archive.

![Flowise Backup after backing up a demo workspace](docs/screenshot.png)

<sub>Screenshot made with randomly generated demo data.</sub>

Version `1.0.0-alpha.1`. Built with Python 3.15, CustomTkinter and PyInstaller. It uses the backup engine of
`flowise_workspace_backup.py`, with a desktop interface instead of console prompts. The original script is kept
in [reference/](reference/flowise_workspace_backup.py) as the functional baseline.

## Download

Download `FlowiseBackup.exe` from the [latest release](../../releases/latest) and compare its SHA-256 with the
`.sha256` file published next to it:

```powershell
Get-FileHash -Algorithm SHA256 .\FlowiseBackup.exe
```

It runs on Windows 10 and 11 (x64) without installation, Python or administrator rights. To build it yourself, see
[BUILD.md](BUILD.md).

## Quick start

1. Double-click `FlowiseBackup.exe`. No installation, no Python, no administrator rights.
2. **Flowise URL**: the server address, e.g. `https://flowise.example.com` or just `flowise.example.com`.
3. **API Key**: paste a Flowise API key for the workspace. The field is masked; the eye button shows it.
4. **Backup destination**: choose an existing folder with the folder button (or paste a path).
5. Select **Create Backup** and follow the progress and the activity log.
6. Review the result: status, exported counts, problems, archive path, size and SHA-256.
   **Open Backup Folder** shows the archive in Explorer.

The API key field is cleared when the backup finishes. Nothing you enter is saved.

## What is backed up

| Resource | API endpoint (GET) | Saved as |
|---|---|---|
| Agentflows V2 | `/api/v1/chatflows?type=AGENTFLOW` | full records + flow graphs |
| Agentflows V1 | `/api/v1/chatflows?type=MULTIAGENT` | full records + flow graphs |
| Chatflows | `/api/v1/chatflows?type=CHATFLOW` | full records + flow graphs |
| Assistant Flows | `/api/v1/chatflows?type=ASSISTANT` | full records + flow graphs |
| Assistants | `/api/v1/assistants` | full records |
| Custom Tools | `/api/v1/tools` | full records (including code) |
| Variables | `/api/v1/variables` | **names and metadata only**, never values |
| Document Stores | `/api/v1/document-store/store` | store configuration records |
| Server version | `/api/v1/version` | `server_version.json` |

Not included: credential records and API keys, variable values, document files, chunks and vector indexes, chat
and execution history, server database and configuration, workspace RBAC.

The application only sends `GET` requests to the endpoints above. It refuses any other route (including the
Prediction API), never follows redirects, and never disables TLS certificate checks.

## Result status

| Status | Meaning |
|---|---|
| **Backup complete** (`SELECTED_SCOPE_OK`) | Every resource was exported, every record proved to belong to the workspace, and the anchor flows did not change during the backup. |
| **Partial backup** (`PARTIAL`) | An archive was created, but something is missing or unverified. The result lists each reason. |
| **Backup failed** | No archive was created. The message says why and what to do. |

Like the original script, a workspace that has variables is always reported as **Partial**, because variable values are
intentionally not exported ("Variables: names only").

Common partial reasons: a resource returned an HTTP error (for example 403), the server version was unavailable,
records without a workspace ID, or flows changed while the backup was running (run it again).

### Workspace isolation

The workspace is detected from the first non-empty flow collection (Agentflows V2, then V1, Chatflows, Assistant
Flows). Every record in it must carry the same workspace ID. Any other resource whose records belong to another
workspace, or lack a workspace ID, is not saved. A key that sees several workspaces is rejected before any file is
written. A workspace with no flows at all cannot be verified and is refused.

## Output

Each run creates a new folder and a ZIP next to it in the destination:

```
Flowise_Workspace_20261215T093000Z_ab12cd34/
  manifest.json                 status, workspace, per-resource results, exclusions
  server_version.json
  checksums.sha256              SHA-256 of every file in the folder
  dependencies/references.json  flow -> tool / document store / flow / variable references (heuristic)
  agentflows_v2/all_records.json
  agentflows_v2/records/<name>_<id>.json
  agentflows_v2/graphs/<name>_<id>.json      parsed flowData (nodes/edges)
  ... one folder per resource ...
Flowise_Workspace_20261215T093000Z_ab12cd34.zip
Flowise_Workspace_20261215T093000Z_ab12cd34.zip.sha256
```

The layout and file contents are the same as backups made with `flowise_workspace_backup.py`
(checked by an automated byte-for-byte regression test). `manifest.json` has three extra fields: `generator`,
`variableFieldsSaved`, and `detail` on failed resources.

Before the result is shown, the ZIP is verified: CRC test, entry list, and SHA-256 of every entry against the
folder. To check an archive later:

```powershell
Get-FileHash -Algorithm SHA256 .\Flowise_Workspace_20261215T093000Z_ab12cd34.zip
```

and compare with the `.zip.sha256` file.

## Security

- Backups contain **raw Flowise configurations** and may contain embedded secrets (for example keys typed into
  node settings or tool code). Store them only in an approved location.
- The API key is kept in memory only for the running backup. It is never written to disk, settings, logs,
  manifests or command lines, and never shown in error messages.
- HTTPS only, certificate and host name always verified (Windows certificate store), redirects blocked.
- No telemetry, analytics, update checks or other network traffic: the only server contacted is the one you enter.

## Troubleshooting

| Message | What to do |
|---|---|
| HTTPS is required / The address must not contain a path | Enter only the server address, e.g. `https://flowise.example.com`. |
| Authentication failed (HTTP 401) | The key is wrong, expired or from another Flowise instance. Create or copy the key again. |
| Access denied (HTTP 403) | The key cannot read that resource. Use a key with read access to the workspace. |
| Not found (HTTP 404) | Check the address. Older Flowise versions may not have every resource; the rest is still backed up. |
| Too many requests (HTTP 429) | The server is rate limiting. Wait a minute and try again. |
| Redirect blocked (HTTP 30x) | The address leads to a sign-in page or another host. Use the final Flowise address. |
| TLS certificate verification failed | Check the address. On a corporate network, the company root certificate must be installed in Windows. |
| Request timed out / Server address could not be resolved | Check VPN and network connection. |
| Invalid JSON response (possible login page) | A proxy or sign-in page answered instead of Flowise. Check the address and key. |
| Multiple workspaces returned | Use an API key that belongs to exactly one workspace. |
| Not enough disk space / Permission denied | Choose another folder or free space. |

## Offline self-test

```powershell
.\FlowiseBackup.exe --self-test --report "$env:TEMP\flowise-backup-selftest.json"
```

Runs a complete backup through the real window against built-in synthetic data (no network), checks the
result, writes a JSON report, and exits with code 0 on success.

## Limitations

- Not a transactionally consistent snapshot or a native Flowise import file (same as the original script).
- The executable is not code-signed: Windows SmartScreen may show "Unknown publisher", and some antivirus
  products flag unsigned PyInstaller executables. Sign it before wide distribution (see [BUILD.md](BUILD.md)).
- Single-file executables unpack to `%TEMP%` at start; policies that block programs in `%TEMP%` prevent it from
  running.
- Proxies are taken from Windows settings; proxies that require NTLM/Kerberos authentication are not supported.
- Python 3.13+ verifies certificates in strict X.509 mode. A non-compliant corporate inspection certificate can
  fail verification; the fix is a compliant certificate, not disabling verification.
- A Python string cannot be wiped from memory, so the key can remain in process memory until the program exits.
- There is no cancel button; closing the window during a backup leaves an incomplete folder (you are asked first).

## Disclaimer

This is an independent project. It is not affiliated with, endorsed by, or supported by FlowiseAI. "Flowise" is used
only to describe what the application works with.
