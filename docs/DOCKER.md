# 用 Docker 运行工作台

镜像面向 Linux `amd64`（Intel / AMD 64 位）和 `arm64`（ARM 64 位）。先安装支持 Linux 容器的 Docker Engine 和 Compose 插件，或使用 Docker Desktop。

## 启动

在项目根目录将 `.env.docker.example` 复制为 `.env`，用文本编辑器为 `LCT_ADMIN_PASSWORD` 设置至少 8 位的独立密码，再运行：

```sh
docker compose up -d --build --wait
```

打开 `http://127.0.0.1:18889/`，用 `.env` 中的管理员账号登录。设置入口为 `/admin`。端口冲突时修改 `WORKBENCH_PORT`，再用新端口访问。已有管理员账号的数据库会保留原密码。

Compose 默认将端口绑定到宿主机的 `127.0.0.1`。用 HTTPS 反向代理时，将站点的完整来源（协议、域名和非默认端口）加入 `LCT_TRUSTED_ORIGINS`，并设置 `LCT_COOKIE_SECURE=1`。

## 数据和采集

- SQLite 数据、浏览器资料和备份写入 `workbench_data` 卷。普通 `docker compose down` 会保留该卷。迁移旧数据时，先从旧实例导出备份，再从 Docker 实例的管理页恢复。
- 可在 `.env` 设置 `LCT_DB_URL` 连接已有的 PostgreSQL。数据库地址应从容器内可达。使用 Compose 管理的其他服务时，地址通常是它的服务名。
- 镜像包含 Chromium、Node.js、FFmpeg 和 PostgreSQL 客户端。建议为服务器采集配置 [TikHub](../使用文档.md#14-配置-tikhub-获取抖音数据)。需要手动操作登录窗口或验证码的 CDP 任务在桌面上完成。默认镜像不包含本地语音模型或桌面 Codex。

## 构建和加载镜像

在已配置跨架构构建的 Buildx builder 上，可以分别导出两种可用 `docker load` 导入的镜像：

```sh
docker buildx build --platform linux/amd64 -t douyin-workbench:local -o type=docker,dest=douyin-workbench-amd64.tar .
docker buildx build --platform linux/arm64 -t douyin-workbench:local -o type=docker,dest=douyin-workbench-arm64.tar .
```

也可以从 GitHub Actions 的 **Docker images** 工作流下载对应架构的构建产物。解压下载文件后，执行 `docker load -i <镜像 tar 路径>`。创建并配置 `.env` 后，运行 `docker compose up -d --no-build --wait`。

## Docker quick start

Use Docker with Linux containers. Copy `.env.docker.example` to `.env`, set an administrator password of at least eight characters, and run `docker compose up -d --build --wait`. Sign in at `http://127.0.0.1:18889/`. Compose publishes the port on loopback and stores data in the `workbench_data` volume.

Set `LCT_DB_URL` to use an existing PostgreSQL server. Configure TikHub under the admin data connections before collecting posts. Browser-based fallback is usually slower and interactive login requires a desktop. Download the matching `amd64` or `arm64` image from GitHub Actions, load it with `docker load`, then start Compose with `--no-build`.
