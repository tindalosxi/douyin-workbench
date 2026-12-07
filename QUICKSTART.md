# 工作台 · 内测包

这是一个可直接运行的 Windows 内测包。

## 最快启动

1. 打开 `douyin-workbench` 文件夹。
2. 双击 **`start.bat`**。
3. 浏览器会自动打开：

```text
http://127.0.0.1:18889/
```

4. 管理员界面：

```text
http://127.0.0.1:18889/admin
```

普通界面没有“系统设置”，管理员界面才有。

> 首次启动需要本机有 **Python 3.10+**。
> 默认使用 SQLite，首次启动会在副本的 `data/` 目录创建空库。使用 PostgreSQL 时，先安装 `psycopg[binary]`，再在启动脚本所在的 PowerShell 会话中设置 `LCT_DB_URL`，详见 [PostgreSQL 迁移手册](docs/POSTGRES.md)。

## 这是内测包，不包含真实数据

压缩包里没有：

- `data/` 数据库
- 账号 Cookie
- 采集作品
- API Key
- 导出文件
- 测试截图

所以第一次打开内容是空的，需要自己采集或导入。

## 团队/宿主模式

如果要让其他人登录使用，不要直接用无登录模式，否则他们也能打开 `/admin`。

先创建管理员：

```powershell
python tools\host_admin.py create-admin admin
```

然后双击：

```text
start-host.bat
```

或者命令行：

```powershell
$env:LCT_HOST_MODE="1"
$env:LCT_ADMIN_USER="admin"
$env:LCT_ADMIN_PASSWORD="至少8位密码"
python server.py
```

- admin：完整工作台 + 系统设置
- editor / viewer：普通界面
- `/admin` 对 editor / viewer 返回 403

## 数据目录

默认数据库：

```text
data/workbench.db
```

可以隔离测试数据：

```powershell
$env:LCT_DATA_DIR="D:\lct-beta-data"
python server.py
```

不要把生产 `data/` 直接发给别人。

## 中转站与 AI

- TikHub、DataXAPI、OKData、Wellbyte 的 Key 都在管理员 → 系统设置 → 数据中转站里配置
- 每个中转站下面都有“控制台 / 充值”链接
- 关键词搜索默认 TikHub 优先，未配置或额度不足时回退 DataXAPI / OKData / CDP
- 文案拆解、改写、生成选题优先走 Codex；Codex 不可用时自动回退本地规则
- 没钱、没配置付费 API 时项目仍可启动和测试，只是搜索/补播放量会走降级路径

## 常用地址

| 功能 | 地址 |
|---|---|
| 普通界面 | `http://127.0.0.1:18889/` |
| 管理员界面 | `http://127.0.0.1:18889/admin` |
| 能力清单 | `http://127.0.0.1:18889/api/integration/v1/manifest` |
| 全部任务参数 | `http://127.0.0.1:18889/api/integration/v1/functions` |

## 更多文档

- `使用文档.md`：完整功能说明、24 个任务、AI 依赖和常见问题
- `HANDOFF-INTERNAL-BETA.md`：内测与数据库接入
- `docs/POSTGRES.md`：PostgreSQL 迁移
- `README.md`：项目结构

## 注意

- 这是单机内测版，不是公网生产版
- 当前只监听 `127.0.0.1`，远程访问需要反向代理和 HTTPS
- 内测包里的空数据库会在第一次启动时自动创建
- 如果端口 18889 已被占用，先关闭之前的进程，或设置 `LCT_PORT`
