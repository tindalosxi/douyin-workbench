# PostgreSQL 迁移手册

当前状态：**PostgreSQL schema/数据迁移、运行时适配和 leader 选举已实现并在本机嵌入式 PostgreSQL 上验证；** 默认仍可用 SQLite，单机模式不受影响。还有一些 SQLite 触发器/备份语义需要继续补齐，见第 4 节。

## 1. 安装可选依赖

```powershell
python -m pip install -r requirements-cloud.txt
```

生产只需要 `psycopg[binary]`；`pgserver` 只用于本机测试，会下载嵌入式 PostgreSQL 二进制。

## 2. 本地演练

工作台数据库：

```text
data/workbench.db
```

先备份，再迁移到测试库：

```powershell
python tools\sqlite_to_pg.py --dry-run
python tools\sqlite_to_pg.py --pg-url "postgresql://user:pass@127.0.0.1:5432/lct_test" --truncate
```

只复制 schema + 数据，不改 SQLite，也不会自动切换运行中的服务。

## 3. 本机嵌入式 PostgreSQL

`pgserver` 提供 Windows 二进制。若 `pgserver.get_server()` 因中文 locale 初始化失败，用其自带工具手动启动：

```powershell
$bin = "...\site-packages\pgserver\pginstall\bin"
& "$bin\initdb.exe" -D work\pgdata-dev --locale=C --auth=trust --auth-local=trust --encoding=utf8 -U postgres
& "$bin\pg_ctl.exe" -D work\pgdata-dev -l work\pgdata-dev\pg.log -o "-p 55432" start
& "$bin\psql.exe" -h 127.0.0.1 -p 55432 -U postgres -d postgres -c "CREATE DATABASE lct_test"
```

测试迁移：

```powershell
$env:LCT_TEST_PG_URL="postgresql://postgres@127.0.0.1:55432/lct_test"
python tools\sqlite_to_pg.py --dry-run```

## 4. 多 worker 启动

设置 PostgreSQL 和 `LCT_MULTI_WORKER=1` 后，每个进程监听不同端口，前面用 Nginx/云负载均衡分流：

```powershell
$env:LCT_DB_URL="postgresql://user:pass@host:5432/lct"
$env:LCT_MULTI_WORKER="1"
$env:LCT_PORT="18801"
python server.py
# 另一个进程 LCT_PORT=18802
```

- 只允许一个进程拿到 PostgreSQL advisory lock 成为 leader
- 只有 leader 跑自动同步、自动备份、任务队列、监控和批量分析
- 其他进程只处理 API；leader 退出后，下一个进程会在数秒内接管
- 查看 `/api/system/cloud` 的 `runtime.leader`
- Nginx 把 `/` 和 `/web/` 指到 COS/CDN，`/api/` 反代到这些端口

## 5. PostgreSQL 备份

```powershell
python tools\pg_backup.py --pg-url "postgresql://user:pass@host:5432/lct" --out work\lct-pg.dump
python tools\pg_backup.py --pg-url "postgresql://user:pass@host:5432/lct_restore" --restore work\lct-pg.dump --yes
```

需要 `pg_dump`/`pg_restore`，可用 `LCT_PG_DUMP` / `LCT_PG_RESTORE` 指定；`--upload-cos` 会同时上传到 COS。

## 6. 还不能上线的部分

- PostgreSQL 适配器已覆盖首页、账号、复盘、任务列表、写入/删除和任务事件触发器；复杂 SQL 仍需按业务继续补测
- PostgreSQL 备份/恢复已验证：管理端备份会调用 `pg_dump`，回退会调用 `pg_restore`；也可以直接用 `tools/pg_backup.py`
- 云数据库本身的自动快照仍建议开启，作为第二层保护
- 采集浏览器仍建议只放在 leader/单独采集机，避免多进程同时开 CDP
- 在这些完成前不要宣称“无限扩容”；当前是“可多进程部署的基础版本”

## 7. 切换检查清单

1. 停写，做一份 SQLite 备份
2. 迁移到 PostgreSQL，校验迁移前后各表的行数
3. 用只读 API 做一轮冒烟（首页、账号、复盘、任务列表）
4. 再接写接口、同步、备份
5. 最后才启动第二个 API 进程，并确认自动同步/备份只有一个 leader
