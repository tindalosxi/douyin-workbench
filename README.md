# 工作台 · Douyin Workbench

[English](README.en.md) · [使用文档](使用文档.md) · [数据库迁移](docs/POSTGRES.md)

面向抖音创作者的本地内容工作台。把作品和评论整理进内容库，从已有素材提炼选题，再写稿、拆分镜和复盘发布表现。

**Windows · Python 3.10+ · SQLite / PostgreSQL**

## 功能

| 模块 | 能做什么 |
| --- | --- |
| 素材库 | 导入作品链接或批量素材，浏览作品、评论、口播稿和分镜帧 |
| 选题与创作 | 查看推荐依据和参考作品，生成口播稿，分析或改写文案 |
| 视频与复盘 | 用 FFmpeg 检测切镜，保存代表帧，记录和比较发布表现 |
| 任务与数据 | 查看任务进度和结果，导出样本，备份及恢复数据库 |
| 对外集成 | 读取任务清单、制作包与 AI 交接数据 |

## 功能截图

**工作台首页** · 从一个页面进入素材整理、选题、写稿和发布复盘。

![灰色版工作台首页，展示创作工具和工作区概览](docs/home.png)

**选题写稿** · 输入主题、口播时长和表达要求。图中为示例选题。

![按选题写文案的界面，填入了手机摄影示例](docs/topic-planning.png)

**任务目录** · 按类别查找文案分析、分镜和采集等任务。

![新建任务页面，展示任务卡片、搜索和分类](docs/task-catalog.png)

## 快速启动

Docker 用户可按 [Docker 部署说明](docs/DOCKER.md) 配置 Compose，支持 Linux `amd64` 和 `arm64` 构建。

在 Windows 上打开本项目文件夹并双击 `start.bat`。普通工作台在 `http://localhost:18889/`，管理页在 `http://localhost:18889/admin`。

也可以在安装 Python 3.10+ 后从 PowerShell 启动：

```powershell
python server.py
```

首次启动会创建空的 SQLite 数据库。可以先进入「新建任务」导入素材，或在「选题创作」填写明确方向试用。浏览器采集需要 Edge 或 Chrome 及 Node.js 22+，视频处理需要 FFmpeg。外部数据与模型功能按连接配置、服务额度和登录状态运行。

## 使用 PostgreSQL

安装 PostgreSQL 驱动，在同一个 PowerShell 会话里配置数据库连接并启动：

```powershell
python -m pip install "psycopg[binary]"
$env:LCT_DB_URL = 'postgresql://user:password@localhost:5432/workbench'
python server.py
```

请将示例地址替换为你自己的数据库连接地址。已有 SQLite 数据的迁移步骤见 [PostgreSQL 手册](docs/POSTGRES.md)。

## 文档与配置

| 想做的事 | 入口 |
| --- | --- |
| 第一次使用、部署和任务说明 | [快速开始](QUICKSTART.md) · [使用文档](使用文档.md) |
| 调整本地数据目录 | 设置 `LCT_DATA_DIR`，默认使用项目的 `data/` |
| 备份、恢复或迁机 | [使用文档](使用文档.md) · `python tools/backup.py list` |
| 将工作台接入其他工具 | `GET /api/integration/v1/functions` |
| 报告问题或提建议 | 使用本仓库 Issues，附上版本、复现步骤和脱敏日志 |

当前界面为简体中文，项目介绍和上手说明提供中英文。
