# MioOJ

仿 LeetCode 的 C++ 在线判题系统（ACM 模式：标准输入 / 标准输出）。

**线上地址：** [https://rinr.top](https://rinr.top)

---

## 技术栈

| 层 | 选型 |
|----|------|
| 后端 | C++17，单进程 `vibeoj`（[cpp-httplib](https://github.com/yhirose/cpp-httplib) 同时提供 REST API 与静态文件） |
| 数据库 | MySQL，自研连接池（默认 32 条；借出前 `mysql_ping`，读写超时 5 秒；每 60 秒保活；会话 `wait_timeout` 7 天） |
| 认证 | Argon2id 密码哈希，随机 token 写入 `sessions`，Cookie 维持登录态 |
| 判题 | `/usr/bin/g++ -O2 -std=c++17` 编译，线程池调度；每题 `fork` 子进程，`setrlimit` 限制 CPU / 内存 / 输出 |
| 模板 | ctemplate 渲染初始 HTML 骨架 |
| 前端 | 原生 HTML / CSS / JS，Hash 路由 SPA，无 npm 构建；代码编辑用 ACE Editor |
| 题目助手 | Python、FastAPI、LangGraph。只监听 `127.0.0.1`，按固定步骤做意图识别、检索、重排和回答 |
| 助手数据 | PostgreSQL 存方法摘要、对话和偏好；Milvus 存方法摘要向量。题目原文仍在 MySQL |
| 部署 | Nginx 反代 + systemd 常驻 + Certbot（Let's Encrypt）HTTPS |

对外品牌名是 **MioOJ**。二进制、数据库和 systemd 服务名仍是 `vibeoj`。

---

## 功能

- **做题：** 题目列表（编号、标题、难度、通过率）、搜索与难度筛选、题目详情、公开样例（多组样例用单独一行 `---` 分隔，可复制）
- **判题：** 提交 C++ 后异步判题，结果为 AC / WA / TLE / MLE / RE / CE / SE；默认首个非 AC 后停止，也可勾选「跑完全部测试点」。结果页用测试点网格展示状态、耗时和内存，不展示隐藏数据
- **练习：** 按难度的个人进度、近一年提交热力图、错题本、内置题单（全部 / 简单 / 中等 / 困难）
- **社区：** 讨论区与题目评论（Markdown、嵌套回复、点赞）、排行榜（简单 1 / 中等 2 / 困难 3，每题 AC 只计一次）、私信（未读角标、60 秒内撤回）、系统公告、他人公开主页
- **录题：** 用户提交题面，管理员补标程和测试用例后审核；通过后写入正式题库，可不立即公开
- **后台：** 统计、题目向导（基本信息 → 标程 → 测试用例）、标程一键生成期望输出、用户封禁与重置密码、公告与讨论管理
- **题目助手：** 登录后打开 `#/assistant`，用自然语言从已公开题库里找题，或讲解某一道题的做法。推荐不返回完整解法；讲解只到步骤和复杂度，不提供可提交代码。隐藏题、标程和测试点不会进入助手
- **助手界面：** 对话页居中排布。上方可选难度和「跳过已 AC」，中间滚动消息，底部是圆角输入框（Enter 发送，Shift+Enter 换行）。开着相册背景时，系统里的自然图片和自己上传的壁纸都会留在页面后面，气泡和输入框用毛玻璃垫一层，字仍然清楚。关掉相册背景后，同一页变成浅色聊天界面
- **界面：** 设置里的「相册背景」会从 `web/backgrounds/` 随机取一张图；上传过壁纸后，可以用「使用我的壁纸」在自然背景和自选壁纸之间切换，虚化强度单独可调。关掉相册背景就是 LeetCode 白模式。确认框统一为站内弹窗。代码草稿按「用户 + 题目」存在本地，换账号不会串稿

用户可见题号是 `display_index`（从 0 起），和数据库自增 `id` 分开。

---

## 架构

```
浏览器 (Hash SPA)
    ↓ HTTPS
Nginx → vibeoj (:8080) → MySQL
    │         ↓
    │    判题线程池
    │    编译（限额）→ 每测试点 fork + setrlimit → 比对 stdout
    │
    └─ /api/agent/health|chat|prefs → agent (:8090，仅本机)
                                         ├─ 只读 MySQL 视图
                                         ├─ PostgreSQL
                                         └─ Milvus
```

- 数据库连接池默认 32 条（`VIBEOJ_DB_POOL_SIZE`），网页请求和判题线程共用。空闲连接由后台每分钟检查并换掉，避免隔夜后第一次打开页面卡在重连上
- 前端静态资源在 `web/`，由同一进程直接提供
- 生产配置：`deploy/production.env`；本地：`deploy/local.env`（建议端口 8081）
- 助手配置：`agent/.env`（从 `agent/.env.example` 复制）。模型密钥、数据库密码和内部密钥只放环境变量，不进 Git
- 用户可见题号是 `display_index`（从 0 起）。助手回答和题目卡片用这个编号，链接里的 id 才是 `questions.id`

---

## 快速开始

依赖：`g++`、`make`、MySQL、`libmysqlclient-dev`、`libargon2-dev`、`libctemplate`、OpenSSL、zlib。安装步骤见 [SPEC.md](SPEC.md) 第 14 节。

```bash
git clone git@github.com:yanmuuuu/VibeCoding_oj.git
cd VibeCoding_oj

cp deploy/config.example.env deploy/local.env
# 填写 VIBEOJ_DB_PASSWORD，本地建议 VIBEOJ_PORT=8081

make clean && make && make run-local
# http://127.0.0.1:8081
```

题目助手另外需要 PostgreSQL（启用 `pg_trgm`）和本机 Milvus。先执行 `server/db/migrate_agent.sql` 创建只读视图，再启动助手：

```bash
cd agent
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp .env.example .env   # 填写密钥、MySQL、PostgreSQL、Milvus
.venv/bin/python -m app
# http://127.0.0.1:8090
```

OJ 在保存、隐藏或删除题目后，会用 `VIBEOJ_AGENT_URL` 和 `VIBEOJ_AGENT_KEY` 通知助手更新索引。通知失败不影响题目本身。

服务器更新：

```bash
git pull
bash deploy/update-prod.sh
```

运维命令（启停、日志、MySQL）见 [deploy/运维手册.md](deploy/运维手册.md)。

---

## 文档

| 文件 | 说明 |
|------|------|
| [SPEC.md](SPEC.md) | 需求、API、表结构、判题流程、验收标准 |
| [agent/spec.md](agent/spec.md) | 题目助手的检索、讲解、入库和接口 |
| [deploy/运维手册.md](deploy/运维手册.md) | 更新、暂停、重启、日志 |

---

## 作者

个人学习项目。[https://rinr.top](https://rinr.top)
