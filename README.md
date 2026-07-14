# 小型企业资产管理系统

一个面向小团队和可信局域网的轻量固定资产台账。后端仅使用 Python 标准库和 SQLite，无第三方 Python 依赖。

主要功能：

- 资产新增、编辑、搜索、筛选和状态统计
- CSV 批量导入、导出
- 领用、归还、维修、报废操作留痕
- Code 39 资产标签和批量打印
- 管理员登录、密码修改和登录限流
- SQLite WAL、启动备份和每日在线备份
- Docker Compose 部署

## Docker Compose 部署

需要 Docker 及 Docker Compose。复制环境变量示例并设置强密码：

```bash
cp .env.example .env
# 编辑 .env，设置 ADMIN_PASSWORD
docker compose up -d --build
```

打开 `http://127.0.0.1:8090/`。数据保存在 Docker 命名卷 `asset-data` 中，重新构建镜像不会删除数据。

常用命令：

```bash
docker compose ps
docker compose logs -f
docker compose restart
docker compose down
```

如果没有设置 `ADMIN_PASSWORD`，首次启动会生成随机初始密码并打印到容器日志中。首次登录后请立即修改密码。

查看随机密码：

```bash
docker compose logs asset-ledger
```

备份数据库到宿主机：

```bash
docker compose exec asset-ledger python -c \
  "import app; print(app.backup_db('manual'))"
docker cp asset-ledger:/data/backups ./backups-export
```

> SQLite 数据卷只能由一个应用容器写入。不要启动多个副本共享同一个数据库。

## 直接使用 Python 运行

需要 Python 3.8 或更高版本：

```bash
export ADMIN_PASSWORD='请替换为强密码'
python3 app.py
```

默认监听 `0.0.0.0:8090`，数据保存在程序目录。可以用环境变量调整：

| 环境变量 | 默认值 | 说明 |
| --- | --- | --- |
| `DATA_DIR` | 程序目录 | 数据库与备份目录 |
| `HOST` | `0.0.0.0` | 监听地址 |
| `PORT` | `8090` | 监听端口 |
| `ADMIN_USER` | `admin` | 管理员用户名 |
| `ADMIN_PASSWORD` | 随机生成 | 仅在首次创建数据库时生效 |
| `BACKUP_KEEP` | `30` | 保留备份数量 |
| `COOKIE_SECURE` | `false` | 通过 HTTPS 使用时设为 `true` |

原有的 `start.sh`、`stop.sh`、`status.sh` 和 `install-systemd.sh` 可用于传统 Linux 部署。

## 数据与恢复

- `assets.db`：资产、日志、配置和登录会话
- `backups/`：在线一致性备份
- Docker 部署时两者位于 `/data`

恢复前必须先停止应用，并删除旧的 WAL/SHM 临时文件：

```bash
docker compose down
# 将选定备份恢复为数据卷中的 assets.db，并删除 assets.db-wal/assets.db-shm
docker compose up -d
```

不要在 CIFS/SMB 网络共享上直接运行 SQLite 数据库。备份应定期复制到另一台机器或独立存储。

## 测试

```bash
python3 -m unittest discover -s tests -v
python3 -m py_compile app.py
```

## 安全边界

本项目定位为小团队内部工具。默认使用 HTTP，仅适合可信局域网。通过互联网访问时，请使用 HTTPS 反向代理、限制来源地址，并设置 `COOKIE_SECURE=true`。

真实数据库、备份、日志和 `.env` 已通过 `.gitignore` 与 `.dockerignore` 排除。公开仓库中不要提交这些文件，也不要使用 `COPY . .` 将它们打入 Docker 镜像。

## 开源许可

本项目采用 [MIT License](LICENSE)。
