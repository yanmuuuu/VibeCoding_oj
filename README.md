# MioOJ

仿 LeetCode 的 C++ 在线判题系统（ACM 模式：标准输入 / 标准输出）。

**线上地址：** [https://rinr.top](https://rinr.top)
当前线上使用 [Docker Compose 部署](docker/README.md)。下文 systemd 步骤仅用于宿主机部署或回退，不要同时启动。

---

## 技术栈

| 层 | 选型 |
|----|------|
| 后端 | C++17，单进程 `vibeoj`（[cpp-httplib](https://github.com/yhirose/cpp-httplib) 同时提供 REST API 与静态文件） |
| 数据库 | MySQL，C++ 连接池按需扩容，默认上限 12。Agent 独立复用至多 6 个只读连接 |
| 认证 | Argon2id 密码哈希，随机 token 写入 `sessions`，Cookie 维持登录态 |
| 判题 | GCC C++17、CPython 3、OpenJDK 17，线程池调度；每个测试点 `fork` 子进程，`setrlimit` 限制 CPU / 内存 / 输出 |
| 模板 | ctemplate 渲染初始 HTML 骨架 |
| 前端 | 原生 HTML / CSS / JS，Hash 路由 SPA，无 npm 构建；代码编辑用 ACE Editor |
| 题目助手 | Python、FastAPI、LangGraph。只监听 `127.0.0.1`，按固定步骤做意图识别、检索、重排和回答 |
| 助手数据 | PostgreSQL 存方法摘要、对话和偏好；Milvus 存方法摘要向量。题目原文仍在 MySQL |
| 部署 | Nginx 终止 HTTPS，Docker Compose 管理 oj、agent、Milvus、MinIO 和 etcd |

对外品牌名是 **MioOJ**。二进制、数据库和 systemd 服务名仍是 `vibeoj`。

---

## 功能

- **做题：** 题目列表（编号、标题、难度、通过率）、搜索与难度筛选、题目详情、公开样例（多组样例用单独一行 `---` 分隔，可复制）
- **判题：** 选择 C++17、Python 3 或 Java 17 后异步判题，结果为 AC / WA / TLE / MLE / RE / CE / SE；默认首个非 AC 后停止，也可勾选「跑完全部测试点」。结果页用测试点网格展示状态、耗时和内存，不展示隐藏数据
- **练习：** 按难度的个人进度、近一年提交热力图、错题本、内置题单（全部 / 简单 / 中等 / 困难）。登录后在「题单」新建私人题单，按题号或标题搜索并勾选 1～500 道公开题，进入详情可改名、调整题目或删除。删除不影响提交记录
- **社区：** 讨论区与题目评论（Markdown、嵌套回复、点赞）、排行榜（简单 1 / 中等 2 / 困难 3，每题 AC 只计一次）、私信（未读角标、60 秒内撤回）、系统公告、他人公开主页
- **录题：** 用户提交题面，管理员补标程和测试用例后审核；通过后写入正式题库，可不立即公开
- **后台：** 统计、题目向导（基本信息 → 标程 → 测试用例）、标程一键生成期望输出、用户封禁与重置密码、公告与讨论管理
- **题目助手：** 登录后打开 `#/assistant`，用自然语言从已公开题库里找题，或讲解某一道题的做法。推荐不返回完整解法；讲解只到步骤和复杂度，不提供可提交代码。隐藏题、标程和测试点不会进入助手
- **助手界面：** 对话页居中排布。直接在消息中说明难度和是否跳过已 AC，也可以提问算法原理。中间滚动消息，底部是圆角输入框（Enter 发送，Shift+Enter 换行）。开着相册背景时，系统里的自然图片和自己上传的壁纸都会留在页面后面，气泡和输入框用毛玻璃垫一层，字仍然清楚。关掉相册背景后，同一页变成浅色聊天界面
- **助手历史：** 左侧列出自己最近的对话，按聊天原文搜索；点开一条就用原来的会话继续。手机上点右上角「历史」。回答还在逐段流出时不能再发送，也不能换一条历史。点「新对话」只清空当前画面，已保存的记录还在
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
    └─ /api/agent/health|chat|prefs|conversations → agent (:8090，仅本机)
                                         ├─ 只读 MySQL 视图
                                         ├─ PostgreSQL
                                         └─ Milvus
```

- 网页和判题线程共用 `VIBEOJ_DB_POOL_SIZE` 个连接槽位。启动先建 1 条，借出前检查存活。连接满时默认等待最多 5 秒。建连超时 3 秒，读写超时 5 秒，网络操作另计。每次只进行一次新握手，失败后退避 500 毫秒。连接断开后不自动重放业务 SQL。
- 题目助手支持连续提问。例如先说“推荐几道入门题”，接着说“讲讲第一道怎么做”，查询“我的刷题进度”后仍能“继续讲”。“换一批”会排除近期已推荐的题。“我最近在练动态规划”会更新个人偏好，跨会话可用“我的偏好”查看。
- 助手历史：登录后 `GET /api/agent/conversations?q=` 返回当前用户最近 50 条有过消息的会话。`q` 可省略；填写时按页面上出现过的原文做子串查找，最长 100 字。`GET /api/agent/conversations/{id}` 打开自己的一条，正文是当时给用户看的原文。题目卡片按保存的题目 id 重新查库，隐藏或已删除的题不再出现。未登录返回 401，打开别人的会话返回 404。这两处都不返回给模型续写用的内部文本
- 前端静态资源在 `web/`，由同一进程直接提供
- 生产配置：`deploy/production.env`；本地：`deploy/local.env`（建议端口 8081）
- 助手配置：`agent/.env`（从 `agent/.env.example` 复制）。模型密钥、数据库密码和内部密钥只放环境变量，不进 Git
- 用户可见题号是 `display_index`（从 0 起）。助手回答和题目卡片用这个编号，链接里的 id 才是 `questions.id`

---

## 提交程序

从标准输入读取数据，只向标准输出写答案。三种语言共用题面的时间和内存限制，每个测试点重新启动进程，解释器或 JVM 的启动也计入开销。

| 语言 | 提交要求 |
|---|---|
| C++17 | 使用 `main` 入口，编译选项为 `-O2 -std=c++17` |
| Python 3 | 提交单个脚本，先做语法检查，再以 `python3 -I -S -B` 运行，只使用标准库 |
| Java 17 | 使用无包名的 `public class Main` 和 `public static void main(String[] args)`，按 UTF-8 编译 |

草稿按用户、题目和语言分别保存，切换语言时可恢复。加载 AC 代码会自动切换到对应语言，撤销可恢复该语言的草稿。后台生成期望输出仍使用 C++17 标程。

已有实例升级请先阅读[容器部署指南](docker/README.md)，执行第 37、38 阶段增量迁移。旧提交自动归为 C++17。

## 快速开始

依赖：支持 Landlock ABI 3 的 Linux 内核、`libseccomp-dev`、`python3`、`openjdk-17-jdk-headless`、`g++`、`make`、MySQL、`libmysqlclient-dev`、`libargon2-dev`、`libctemplate`、OpenSSL、zlib。安装步骤见 [SPEC.md](SPEC.md) 第 14 节。

```bash
git clone git@github.com:yanmuuuu/VibeCoding_oj.git
cd VibeCoding_oj

cp deploy/config.example.env deploy/local.env
# 填写 VIBEOJ_DB_PASSWORD，本地建议 VIBEOJ_PORT=8081

# 仅对全新 MySQL 实例执行，已有库先核对迁移记录
sudo mysql < server/db/schema.sql
sudo mysql vibeoj < server/db/migrate_phase34.sql
sudo mysql --default-character-set=utf8mb4 vibeoj < server/db/seed.sql  # 可选示例题
# 创建与 local.env 匹配的应用账号并授予 vibeoj 库的读写权限
make -j1 && make run-local
# http://127.0.0.1:8081
```

题目助手另外需要 PostgreSQL（启用 `pg_trgm`）和本机 Milvus。先执行 `server/db/migrate_agent.sql` 创建只读视图，为助手账号仅授予这三个视图的 SELECT 权限。准备独立的 PostgreSQL 数据库，使用助手的数据库账号执行 [postgres.sql](agent/sql/postgres.sql)。本地启动命令如下，浏览器联调还需按 [Nginx 配置说明](agent/spec.md) 将助手接口代理到 8090。

```bash
cd agent
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp .env.example .env   # 填写密钥、MySQL、PostgreSQL、Milvus
.venv/bin/python -m app
# http://127.0.0.1:8090
```

OJ 在保存、隐藏或删除题目后，会用 `VIBEOJ_AGENT_URL` 和 `VIBEOJ_AGENT_KEY` 通知助手更新索引。通知失败不影响题目本身。

### 生产更新

首次部署先按 [容器部署指南](docker/README.md) 准备配置、数据目录和备份。已有 Compose 实例在仓库根目录执行以下命令。

```bash
git pull --ff-only
docker compose -f docker/compose.yaml config -q
docker compose -f docker/compose.yaml build agent
docker compose -f docker/compose.yaml build oj
docker compose -f docker/compose.yaml up -d --wait --wait-timeout 240
bash docker/check.sh
```

自检覆盖首页、公告、助手数据源和容器内编译运行。另需登录验证流式回答和实际提交。宿主机回退步骤见 [运维手册](deploy/运维手册.md)。

## 文档

| 文件 | 说明 |
|------|------|
| [SPEC.md](SPEC.md) | 需求、API、表结构、判题流程、验收标准 |
| [agent/spec.md](agent/spec.md) | 题目助手的检索、讲解、入库和接口 |
| [deploy/运维手册.md](deploy/运维手册.md) | 更新、暂停、重启、日志 |

---

## 作者

个人学习项目。[https://rinr.top](https://rinr.top)

## 回归测试与部署检查

在仓库根目录运行。小内存机器用单任务编译，避免与 MySQL、Milvus 争抢内存。目标文件、依赖文件、CMake 构建目录和可执行文件均由本机生成。

```bash
make -j1
node --check web/js/pages/assistant.js
(cd agent && .venv/bin/python -m pytest -q)
g++ -std=c++17 test/pool_stress.cpp server/db/pool.cpp -lmysqlclient -pthread -o /tmp/vibeoj-pool-test
(set -a; source deploy/local.env; /tmp/vibeoj-pool-test)
```

**判题及题单回归**会创建账号和提交，仅用于隔离测试库。先用 UTF-8 导入 schema.sql、migrate_phase34.sql 和 seed.sql，在 127.0.0.1:8081 启动测试实例。浏览器测试使用安装了 Playwright 和 Chrome 的电脑，通过 SSH 将本地 18081 转发到测试机的 127.0.0.1:8081。

```bash
g++ -std=c++17 -Iserver/include test/guard.cpp -pthread -o /tmp/mio-guard && /tmp/mio-guard
python3 test/platform_api.py       # 在测试服务器运行
python test/platform_browser.py   # 在浏览器所在电脑运行
```

连接池测试使用测试环境的 MySQL，检查满池等待、会话过期后重连和 16 个线程共 800 次只读查询。上线前另用临时账号并发访问题库、题单、公告，核对状态码、延迟与 MySQL 的 `Threads_connected`。多实例部署时应累加各实例上限，并为其他应用和管理连接留出余量。

线上助手回归请使用专用测试账号，通过 HTTPS 发送真实问答，检查响应类型为 `text/event-stream`，首段正文在 `done` 之前到达。将已鉴权客户端实时输出的 SSE 正文管道传给 `python3 test/sse_timing.py`，可统计从脚本启动到首段、末段和结束事件的时间。请关闭客户端输出缓冲，离线回放只能验证事件顺序，不能测出网络延迟。脚本无需接收登录信息。

修改源码后重新构建对应镜像，修改环境文件后用 Compose 的 `up -d` 应用配置。检查 `/api/agent/health` 并实际发起推荐与追问。健康检查只覆盖数据库和 Milvus，不验证外部模型余额。新 Nginx 模板直接代理历史接口，旧配置可经主服务转发两个只读历史路由。模型密钥只放在私有的 `agent/.env` 中。

### 页面并发与 HTTP 连接

浏览器与 Nginx 可保持长连接。后端使用阻塞式 HTTP 工作线程，单个空闲连接会持续占用线程。因此 C++ 服务每次处理一个请求后关闭该连接。启动测试实例后运行 `python3 test/http_keepalive.py 8081`，直连测试端口发起 12 路共 72 次公告查询，核验响应状态、连接释放及 P95 延迟。排查切页卡顿时，对照数据库日志和直连耗时，尤其关注空闲连接等待造成的整秒延迟。

## Agent 对话

支持连续闲聊、自动更新跨会话偏好和只读查题。可以直接说「我叫小雨，平时用 C++」或「有没有题名带二分的题？」。详见 [Agent 使用与升级说明](SREADME.md)。
