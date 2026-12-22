# Medical Notes Sync

**A Windows publishing workflow for bringing Google Docs into a private PHP study portal.**

I built Medical Notes Sync for my Medical School Notes site. I edit in Google Docs, open a PowerShell menu, and review what changed before publishing. If a revision needs to be undone, I can restore a previous version of that subject.

## What it does

- Check registered documents for changes using the Google Drive API.
- Register new documents and import headings, links, lists, tables, and supported images from the Google Docs API.
- Stage a local HTML preview with additions, removals, and items that need review.
- Validate the import, ask for confirmation, and check the source revision again before publishing.
- Keep version history and restore a prior version without replacing unrelated subjects.

## How it works

```mermaid
flowchart LR
    A[PowerShell launcher] --> B[Python CLI]
    B --> C[Read-only Google APIs]
    C --> D[Private staging and preview]
    D --> E[Validation and confirmation]
    E --> F[Versioned publication]
    F --> G[PHP study portal]
    F --> H[History and rollback]
```

| Area | Skills demonstrated |
| --- | --- |
| Automation | PowerShell menus and subprocess orchestration, Python CLI design, reproducible dependencies |
| API integration | Google Docs and Drive APIs, OAuth 2.0, read-only scopes, and Windows DPAPI for local token storage |
| Data processing | Structured JSON, nested document parsing, stable source IDs, diffs, and rich content extraction |
| Release safety | Staging, explicit confirmation, SHA-256 integrity checks, file locking, an atomic active-version pointer, recovery journal, and rollback |
| Web integration | PHP, JavaScript, Apache/XAMPP, authenticated rendering, and protected media delivery |
| Verification | Python unit tests with simulated API responses and temporary study indexes for extraction, conflicts, and publication recovery |

## Repository layout

```text
import_system.py                 Shared import and validation helpers
sync/
  Update_Medical_Systems.ps1     Desktop launcher
  sync_systems.py                Command-line entry point
  google_client.py               Google API and OAuth integration
  extract_document.py            Document and image extraction
  compare_system.py              Change detection and HTML preview
  model.py                       Data validation
  classify_excerpts.py           Rule-based excerpt selection
  publish_system.py              Version history, publication, and rollback
  rules.json                     Classification rules
  requirements.txt               Pinned Python dependencies
  test_sync.py                   Isolated test suite
```

## Run on Windows

The existing installation uses Python 3.14, PowerShell, and the XAMPP study index. Install the repo as `C:\xampp\genesonafork-private\study-index` or configure the paths in the code for your own environment. A working site integration also needs the companion PHP reader, authenticated media route, and a study index configured for your installation.

From the repo root, set up the Python environment and open the launcher.

```powershell
Set-Location .\sync
py -3.14 -m venv .venv
& .\.venv\Scripts\python.exe -m pip install -r requirements.txt
& .\Update_Medical_Systems.ps1
```

For Google access, enable the Google Docs and Drive APIs in your Google Cloud project, create a Desktop OAuth client, and save its downloaded JSON locally as `sync/credentials/client.json`. Use menu option **6** to authorize access. Option **7** stages a new document and displays its preview before you confirm publication.

To run the included tests from `sync/` after installing the dependencies:

```powershell
& .\.venv\Scripts\python.exe -m unittest -v test_sync
```

The portfolio repo is intended to contain source code. OAuth credentials, registry data, the live study index, personal notes, downloaded figures, and version snapshots belong on the private installation.

## Résumé summary

Built a PowerShell and Python publishing workflow for a private PHP study portal. Integrated Google Docs and Drive with read-only OAuth, and implemented content previews, validation, version history, and per-subject rollback.
