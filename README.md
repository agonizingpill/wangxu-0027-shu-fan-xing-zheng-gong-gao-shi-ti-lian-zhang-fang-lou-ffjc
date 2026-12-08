# 署范 · 行政公告实体联章防漏

南埠街道档案实训室由 1 名复核员、3 名收发员和 2 名观察员组成。实训人员以前在 `道路通行演练稿.docx` 内填责任科室，在纸面盖章登记簿上写模具号，再由复核员抄成收讫单。相似议题经常缺少联合章，改稿后旧章可能错贴新版，实物模具移交后缺少核对。署范接收演练文稿摘要、业务标签、历次核准流程和实物章印回执，输出可以逐章追溯的演练封套。不存在向真实公众发布的渠道。

## 启动

```bash
cp .env.example .env
docker compose up -d --build --wait
docker compose exec -T backend python -m scripts.seed_demo
curl -fsS http://localhost:18606/health
```

网关 18606、FastAPI 19606、PostgreSQL 18106。API 描述见 `/openapi.json`。五服务围绕 Nginx、FastAPI、后台推断、PostgreSQL 和 Redis 心跳。通过 `/auth/login` 获取 JWT，在后续请求使用 Bearer。域模块在 `backend/domain/`，约束在 `backend/migrations/`。本地运行可安装 `backend/requirements.txt`，设置 `PROJECT_ID`、`DATABASE_URL`、`REDIS_URL` 和 `JWT_SECRET`，分别运行 `uvicorn main:app` 及 `python -m core.queue_worker`。播种以自然键记录 8 份历史章链和 5 枚章模。MIT License。

| 角色 | 演示用户名与密码 | 工作入口 |
|---|---|---|
| 收发员 | `operator / operator-wangxu-demo` | 建卷、编排稿次、触发联章建议，核收本人保管的登记章、运行章 |
| 复核员 | `admin / admin-wangxu-demo` | 维护历史、登记章模，核收本人保管的无障碍章、档案章、经费章，核发演练封套 |
| 观察员 | `viewer / viewer-wangxu-demo` | 查阅稿次、回执、模型近邻及已封封套 |

## 示例流程

1. 09:00 为南埠集市临时通道公告创建 `SW-NOTICE-07`。
2. 09:10 提交第一稿，标记场地和行人，显式指定档案章。
3. 09:15 请求链路推断，查看历史样本和来自书面规则的章。对第一稿实收 `DIE-SW-R`。
4. 10:00 按修正路线追加第二稿，使用第一稿作预期版本。并发编辑持有旧版本号时退回载入当前稿。
5. 10:15 生成第二稿章链，尝试用第一稿回执封套遭拒。
6. 10:30 两个保管人分别录当前版的实物章模和回执。非指定保管人的回执退回。
7. 11:00 主管对最新版所有必收章确认后登记封套 `SW-ENVELOPE-07`。
8. 11:30 观察员查阅胶封清单，并按稿次逐章比对。

同议题核准按标签集合取交集筛选：凡与当前稿共享至少一个业务标签的历史核准都计入同议题样本，按 Jaccard 相似度与稳定身份排序后留存最多五份近邻。必收章按整库同议题核准的比例给出——某责任章只有在全部同议题核准中都出现（比例恰为 `1.0`）时才由模型补入必收；因此十六份同议题核准里仅十一份带无障碍章（`0.6875`）时，建议不会要求无障碍章。登记章和每稿显式指定的章永远必收。少于两个同议题样本不生成建议。每份核准带有与年度编号无关的稳定 `identity`，训练摘要只对标签与章种内容取哈希，故档案室改号不改变重出的建议；改号记录追加在 `precedent_renumbers` 中，不会丢失原记录。补录以单事务整批写入，失败回滚、原库保留，并在 `precedent_backfill_batches` 记录补录前后的整库摘要。同一稿次按整库内容摘要幂等重出：改号后重试返回同一条建议而不新增版本；补录产生新整库结果后才另出新版，旧版建议仍可按原样封套。标签枚举和章枚举定义在 `terms.py` 及迁移中的数组载体。业务状态以当前稿次、章印和封套是否存在推导。8000 份核准规模下，建议计算在 2 秒内返回（纯集合运算，不依赖 numpy/scikit-learn）。

## 目录结构

```text
├── backend/                 FastAPI 应用、业务处理和后台任务
│   ├── main.py              应用入口，注册 API 路由并在启动时执行数据库迁移
│   ├── Dockerfile           构建 API 和 worker 共用的 Python 镜像
│   ├── requirements.txt     Python 依赖清单
│   ├── core/                运行配置、权限、数据库、审计与任务队列
│   │   ├── config.py        读取数据库、Redis 和应用运行配置
│   │   ├── auth_routes.py   登录和身份查询接口
│   │   ├── jobs.py          后台任务入队与状态查询
│   │   └── queue_worker.py  从 PostgreSQL 取任务，执行后记录结果并更新 Redis 心跳
│   ├── domain/              演练公告版本、联章建议、实物交接和回执
│   │   ├── routes.py        业务 API 的路由入口
│   │   ├── editions.py      管理演练文稿及修订版
│   │   ├── chain_model.py   根据历史公告标签建议需要联签的科室印章
│   │   ├── impressions.py   登记实物章印及保管证据
│   │   ├── dispatch.py      生成可逐章追溯的演练封套及回执
│   │   ├── tasks.py         为 worker 注册本项目的异步任务
│   │   └── seed.py          准备业务演示数据
│   ├── migrations/          按编号执行的 PostgreSQL 迁移，覆盖公告版本、用章历史、印章交接、模拟发件以及核准改号身份与整库补录
│   │   ├── 001_core.sql     创建账号、审计事件和任务队列表
│   │   └── 050_precedent_identity_backfill.sql  核准稳定身份、改号记录、补录批次与查询索引
│   └── scripts/             演示环境初始化命令
│       └── seed_demo.py     初始化演示账号并导入业务样例
├── gateway/                 Nginx 网关配置
│   └── default.conf         转发 HTTP 请求到 API，并限制登录频率
├── .env.example             本地启动所需的环境变量示例
└── docker-compose.yml       编排网关、API、worker、PostgreSQL 与 Redis
```
