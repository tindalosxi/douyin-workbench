# Douyin Workbench

[简体中文](README.md) · [Quick start guide (Chinese)](QUICKSTART.md)

A local content workspace for Douyin creators. Organize posts and comments, turn reference material into topic ideas and scripts, break down videos, and review publishing performance.

**Windows · Python 3.10+ · SQLite / PostgreSQL**

## Features

| Area | What you can do |
| --- | --- |
| Content library | Import post links and batches, then browse works, comments, transcripts, and storyboard frames |
| Topics and scripts | Review evidence behind topic suggestions, draft voice-over scripts, and analyze or rewrite copy |
| Video and publishing | Detect cuts with FFmpeg, save key frames, and compare results across published posts |
| Tasks and data | Follow task progress, inspect results, export samples, and back up or restore the database |
| Integrations | Read the task catalog and export production and AI handoff data |

## Screenshots

**Workspace home** · Open tools for content research, topic planning, scripts, and publishing reviews.

![Gray workspace home with shortcuts and a workspace overview](docs/home.png)

**Script brief** · Set a topic, target duration, and writing requirements. The screenshot shows a sample brief.

![Script brief form with a sample topic about smartphone photography](docs/topic-planning.png)

**Task catalog** · Browse and search tasks for copy analysis, storyboards, and content collection.

![Task catalog with task cards, search, and category filters](docs/task-catalog.png)

## Getting started

For Docker Compose on Linux `amd64` or `arm64`, see the [Docker guide](docs/DOCKER.md#docker-quick-start).

On Windows, open the project folder and double-click `start.bat`. Open `http://localhost:18889/` for the workspace or `http://localhost:18889/admin` for administration.

You can also start it from PowerShell with Python 3.10+:

```powershell
python server.py
```

The first launch creates an empty SQLite database. Import a batch from the task page, or enter a topic brief to try the planning workflow. Browser collection requires Edge or Chrome and Node.js 22+. Video processing requires FFmpeg. External data and AI features depend on service configuration, credentials, and available quota.

## Using PostgreSQL

Install the driver, set a connection string in PowerShell, and start the app in the same session:

```powershell
python -m pip install "psycopg[binary]"
$env:LCT_DB_URL = 'postgresql://user:password@localhost:5432/workbench'
python server.py
```

Replace the example URL with your database connection string. For existing SQLite data, follow the [migration guide (Chinese)](docs/POSTGRES.md).

## Configuration and help

| Task | Where to start |
| --- | --- |
| Change the local data directory | Set `LCT_DATA_DIR`; the default is `data/` in the project folder |
| List database backups | Run `python tools/backup.py list` |
| Find the integration endpoints | Call `GET /api/integration/v1/functions` |
| Report a bug or suggest a feature | Open a repository issue with steps to reproduce, version information, and redacted logs |

The application interface uses Simplified Chinese. Project and setup documentation is available in Chinese and English.
