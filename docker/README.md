# MioOJ 容器部署

在仓库根目录运行命令，使用 Linux Docker Engine 和支持 include 的 Compose。主程序和助手使用宿主机网络，仅监听 127.0.0.1，沿用 Nginx、MySQL 和 PostgreSQL。请先按项目 README 初始化关系数据库。以下步骤不创建或清空关系库。

## 配置

- 在 deploy/production.env 和 agent/.env 配置原有数据库、助手和模型参数。两个文件的内部通信密钥要一致。
- 在 docker/milvus/.env 设置 MINIO_ACCESS_KEY、MINIO_SECRET_KEY，与 Milvus 客户端的 MinIO 配置保持一致。已有部署须保留原值。
- docker/.env 可选填 UBUNTU_IMAGE、PYTHON_IMAGE、APT_MIRROR、PIP_INDEX_URL，指定可用镜像源。不要将令牌写入构建参数。
- 为容器 UID 1001 准备可写的 logs、web/avatars 和 web/backgrounds。备份这些上传文件、私有配置、关系库以及停机状态下完整的 docker/milvus/volumes。严禁用 git clean -fdx 清理生产目录。
- Milvus、MinIO、etcd 由统一项目管理，勿在子目录重复启动。仅启动向量库时使用下方命令并在 up 后的参数末尾追加 standalone。

## 从旧版升级

宿主内核需要启用 Landlock ABI 3 或更高版本，建议 Ubuntu 24.04。镜像安装 Python 3、OpenJDK 17 和 libseccomp。判题隔离初始化失败会返回 SE，不会关闭隔离后重新运行。

先备份 MySQL。以下命令只新增题单表和提交语言列，可重复执行。请按实际库名和登录方式调整，生产环境不要重新执行 seed.sql。

```sh
sudo mysql --default-character-set=utf8mb4 vibeoj < server/db/migrate_phase37.sql
sudo mysql --default-character-set=utf8mb4 vibeoj < server/db/migrate_phase38.sql
```

只更新 OJ 时，先保留当前镜像标签，完成构建并确认无进行中的提交后执行 `docker compose -f docker/compose.yaml up -d --no-deps --wait oj`。若检查失败，将保留的镜像重新标记为 `vibeoj-oj:latest` 并用 `--no-build --force-recreate` 重建 oj。保留新增表和列，旧版本写入时语言默认 cpp。

## 构建及更新

```sh
docker compose -f docker/compose.yaml config -q
docker compose -f docker/compose.yaml build agent
docker compose -f docker/compose.yaml build oj
docker compose -f docker/compose.yaml up -d --wait --wait-timeout 240
docker compose -f docker/compose.yaml ps
bash docker/check.sh
```

内存较小时按顺序构建。编译 OJ 自身使用单任务和 -O1，题目提交仍用 g++ -O2。首次从 systemd 迁移时，先用 OJ_PORT=18081 OJ_AGENT_PORT=18090 在备用端口验证，确认后停用原服务再按默认端口启动。回退前先停止 oj 和 agent 容器，保留向量库运行，再恢复原有 systemd 服务。请勿用旧版 deploy/update-prod.sh 更新容器。

主程序在容器内编译和执行提交，使用原有资源限制。宿主机网络以及同用户执行的判题进程不能提供强隔离，公开接受不受信任的程序前应另配独立判题沙箱。
