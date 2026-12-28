# MioOJ 部署

> 当前生产环境使用 [Docker Compose](../docker/README.md)。以下 systemd 命令仅适用于宿主机部署或回退。容器更新请勿运行 `deploy/update-prod.sh`。

## 容器日常运维

在仓库根目录执行。暂停主服务和助手时保留向量库运行。

```bash
docker compose -f docker/compose.yaml ps
docker compose -f docker/compose.yaml logs --tail=100 oj agent
docker compose -f docker/compose.yaml stop oj agent
docker compose -f docker/compose.yaml up -d --wait --wait-timeout 240
bash docker/check.sh
```

## 宿主机部署与回退

**完整运维说明见：[运维手册.md](./运维手册.md)**（更新、暂停、重启、日志、MySQL 等）

## 快速命令

| 文件 | 用途 | 是否提交 Git |
|------|------|-------------|
| `deploy/config.example.env` | 配置模板 | 是 |
| `deploy/local.env` | 本地测试 | **否** |
| `deploy/production.env` | 服务器生产 | **否** |

```bash
cp deploy/config.example.env deploy/local.env
# 编辑 local.env，填写 VIBEOJ_DB_PASSWORD
make run-local          # 本地测试 → http://127.0.0.1:8081
```

## 生产环境（服务器）

`deploy/production.env` 示例：

```bash
VIBEOJ_DB_PASSWORD=...
DOMAIN=rinr.top
PUBLIC_IP=你的公网IP
```

```bash
# 首次部署
sudo bash deploy/install.sh

# 日常更新（拉代码 + 编译 + 重启）
bash deploy/update-prod.sh
```

## HTTPS（可选，需域名解析到服务器）

```bash
sudo apt install -y certbot python3-certbot-nginx
sudo certbot --nginx -d rinr.top -d www.rinr.top
```

## 常用命令

```bash
sudo systemctl status vibeoj
sudo journalctl -u vibeoj -f
```
