# Codex Recovery Manager

A local desktop utility to inspect, search, export and back up Codex session files without starting Codex. Built for developers who want to keep their session history under their own control. Independent community project, not affiliated with OpenAI.

**Status: early preview (v0.2.1).** Test with copies of your data before relying on it. No telemetry, API keys, or network calls in the application. Installing Python dependencies requires internet access.

[Русская документация](README.ru.md)

## Features

- Discover `CODEX_HOME` and the default `~/.codex` directory, or choose another folder manually.
- Inspect active and archived `rollout-*.jsonl` / `.jsonl.zst` sessions, search titles, project paths and user/assistant text, and export readable conversations to Markdown or JSON.
- Flag empty files and malformed records; read valid records around damaged JSON lines.
- Back up supported session files, session indexes and versioned SQLite databases using SQLite's online backup API (includes committed WAL changes).
- Verify snapshots with SHA-256 and restore to a new directory without overwriting existing data.
- Schedule full backups while the application is open; Russian and English UI labels.

## Run

Python 3.11–3.13 recommended. Windows: extract the archive to a normal folder, then double-click `start-windows.bat`. It creates a local virtual environment and installs dependencies if required.

Alternatively, in a terminal:

```sh
python -m venv .venv
# Windows PowerShell:
# .venv\Scripts\python.exe -m pip install -r requirements.txt
# .venv\Scripts\python.exe -m crm
# Linux / macOS:
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m crm
```

On Linux, Qt may require OS-specific display libraries. Windows/macOS GUI compatibility has not yet been verified on real installations.

## Safe workflow

1. Close Codex before making a backup for best cross-file consistency.
2. Select the Codex data directory (the folder containing `sessions`, not the `sessions` folder itself). For recovered files, organize a copy in the same directory structure; do not modify the original damaged disk.
3. Scan, or enter a search query and scan. Select a row to read it. List status is a preview, not a complete integrity assessment.
4. Select a backup destination outside the Codex data folder, ideally on a different physical disk. Create a backup. Each snapshot is a separate folder with `manifest.json`.
5. Use Verify backup on the snapshot folder. Restore creates a fresh `codex-restored-*` directory. Inspect it before using it with Codex.

## What this does not do

- It is not disk recovery software and cannot recover overwritten or missing bytes, including zero-byte files. It does not repair corrupt SQLite databases; failed snapshots are reported. Copy damaged data to a separate drive using appropriate recovery software first.
- It does not import history into the Codex desktop sidebar, automatically change `CODEX_HOME`, rewrite stored absolute paths, merge databases or restore to a running Codex installation. Restoring to a new folder is a staging operation, not a guarantee of native session resume. Some metadata may still reference original paths. CLI/desktop versions may differ.
- This is a **session data** backup, not a full Codex installation backup. Authentication files, config, project files and other state are intentionally excluded. The viewer reads rollout files rather than reconstructing conversations from SQLite. It is not a complete replay of tool calls, attachments, branches, compaction or every newer event format; mixed event-only/response-item formats may omit some messages. Only text messages are exported.
- SQLite copies are individually consistent, but there is no atomic snapshot across files. Close Codex for manual/scheduled backups if consistency matters. Scheduled backups run only while the app is open and settings are not persisted. No retention policy; monitor disk space.
- Snapshots and exports are unencrypted. Session content and logs may contain credentials, source code and personal information even though dedicated auth files are excluded. Never commit your own session data or backups to GitHub. Keep them private.
- The manifest detects accidental corruption, not malicious tampering by someone able to rewrite both files and hashes. Use trusted backups only.

## Development

```sh
python -m unittest discover -s tests -v
python -m compileall -q crm
```

The automated tests use synthetic session files and databases. GitHub Actions configuration is included for core tests across Windows, macOS and Linux; it has not yet run on GitHub.

Format references: [OpenAI Codex repository](https://github.com/openai/codex), especially `codex-rs/rollout` and `codex-rs/app-server/tests/common/rollout.rs`. No OpenAI source code is bundled.

Contributions and reproducible bug reports are welcome. Please do not include private sessions, API keys, or unredacted logs in issues. MIT license.

## v0.2.0 notes
Filters injected context from user prompts, uses local thread metadata for titles, exposes missing/metadata-only sessions and backup progress. Records over 8 Mi characters are skipped and displayed message text is limited to 8 Mi characters per session; affected previews and exports are marked incomplete. Raw backup files are not truncated. Backups do not recover deleted files.

## v0.2.1 notes
Internal approval-review prompts are identified by their known prefix and marked as service sessions; they can be hidden from the list without deleting files. The viewer distinguishes compaction-only records and can show the latest readable saved checkpoint separately from ordinary messages. Encrypted compaction data cannot be decoded by this tool. Checkpoint text is not a full transcript and can duplicate ordinary messages. Detection is heuristic and the existing record limits still apply. Search may match text in earlier checkpoints not displayed in the latest checkpoint. Raw backup content is unchanged.
