# 统考选项作答汇总平台

同一道统考题在不同卷型中题号不同、选项顺序也可能不同。本平台按**卷型**维护
“卷面题号/选项 → 题库题号/选项”的对照表，接收各考点按卷型报送的各选项作答人数，
汇总为题库口径的统计，教研员可按题库题号查看各选项作答人数，并按版本号下载当时的汇总 CSV。

在此基础上，平台支持**选做题名册核对**：部分题目按报名类别选做、每名到场考生须答一道。
教研员按考点+卷型录入名册（至多 10 道选做题、各报名类别实到人数与可答题号），
平台用报送 CSV 中各题选项人数之和核对名册：总数不同即列出双方总数；总数相等时
再做「类别资格 → 题目」的分配可行性检验，分不成时列出作答人数超过去重资格人数的
题组及双方人数。名册与报送可分别提交，也可联合提交。

技术栈：Flask + SQLite（WAL），Docker Compose 一键启动。

## 功能清单

- **选做题名册（按考点+卷型）**：网页动态录入至多 10 道选做题（卷面题号），
  以及任意多个报名类别的名称、实到人数、可答题号（勾选）；名册整表更换、历史留档。
  也支持名册 CSV 长表上传（`category,attendance,answerable_qnos`）与 JSON API。
- **两级核对**：
  1. **总数核对**：名册实到总数 `Σ 类别实到` vs 报送中名册各选做题的
     `Σ 选项人数`；不一致即 400，并在错误与页面中列出**双方总数**。
  2. **合资格分配**：总数相等时，枚举至多 `2^10` 个题组检验 Hall 条件
     `Σ_{q∈S} r_q ≤ N(S)`，其中 `N(S)` 为「可答 S 中任一题」的类别实到之和
     （类别是考生划分，按类别求和即对考生去重）。不通过时返回极小违例题组的
     **作答人数 / 合资格人数 / 超出人数**；通过时用最大流构造一份
     「报名类别 → 题」的具体分配并在页面/版本详情展示。
- **三种提交方式与生效口径**：
  - 仅录名册 `POST /api/rosters`：若该考点+卷型已有现行报送，按「本次生效时
    另一份现行数据」核对；尚无报送可先录名册（不发汇总版本）。
  - 仅报送 `POST /api/reports`：有名册时在写事务内加名册闸门，核对不过整笔退回；
    未配置名册的报送**沿用原规则**（只校验对照表）。
  - 联合提交 `POST /api/joint-submissions`：名册+报送互相核对通过后在**同一事务**
    内一起写入，随后重算并发布一个 `joint_submission` 新版汇总——
    名册与报送随新版汇总一起生效。
- **失败保留与并发隔离**：任何校验/写入失败都回滚，当时的名册、报送、汇总版本不变；
  名册核对等校验阶段在卷型锁与写事务之外执行（锁内再做一次权威复核），
  校验期间**其他考点（即使同卷型）仍可完成报送并发布汇总**（有延时开关与实测）。
- **对照表管理**：按卷型上传/整表更换对照 CSV（`卷面题号,卷面选项 → 题库题号,题库选项`，
  中英文表头均可）。每次更换即生效并触发该卷型重算。
- **考点报送**：考点按卷型上传 `卷面题号,卷面选项,作答人数` CSV；
  同一考点同一卷型重复报送即**整表替换**（历史报送留档，`effective_reports` 指向最后生效的一笔）。
- **整笔退回**：报送中任一卷面题在当前对照表中找不到对应项、或名册核对不通过
  → 整笔退回（HTTP 400 + 中文原因 + 结构化诊断），该次提交不改对照、不改名册、
  不改统计、不发布版本（写操作在一个事务内，失败整体回滚）。
- **每次成功的报送/换表/联合提交都发布新版本**：全局递增版本号；版本详情保留
  名册核对结果与分配留档。
- **换表重算不阻塞其他卷型**：重算只持有本卷型的锁，且在数据库写事务之外进行；
  重算期间其他卷型的补报可以先完成、先拿到版本号（见实测场景 3 与 R8）。
- **换表发布口径**：换表后的重算使用各考点该卷型**最后生效的报表**逐行重新对照；
  找不到新对照的历史报送行被剔除并逐条记入该版警告（页面与版本详情可见）。
- **按版号下载**：每个版本的汇总 CSV 在发布时生成并落库（`versions.csv_text`），
  下载时直接取快照、不重算；旧版本内容永远保持当时口径。
- **网页**：首页按题库题号展示最新汇总（可筛选）、各卷型状态、已配置名册清单；
  名册页提供动态编辑器、试算核对（不写入）、单独保存、联合提交、当前名册实时核对；
  版本列表/详情/下载；对照表上传与考点报送表单。

## 运行

### Docker Compose（推荐）

```bash
docker compose up --build
# 打开 http://localhost:5000/
```

数据保存在命名卷 `appdata`（容器内 `/data/app.db`）。

### 本地开发

```bash
pip install -r requirements.txt
python3 -m gunicorn --workers 1 --threads 8 --bind 0.0.0.0:5000 wsgi:app
# 或：flask --app wsgi run
```

### 载入样例（两种卷型 A/B + 名册场景 C）

```bash
./samples/load_samples.sh            # 默认 http://localhost:5000，载入 A/B 对照与 3 笔报送
./samples/load_roster_demo.sh        # 载入 C 卷对照 + site01/C 名册 + 匹配报送（名册核对演示）
```

名册演示场景（卷型 C，选做题为卷面 6/7/8，名册共 90 名实到）：

| 文件 | 内容 |
| --- | --- |
| `mapping_C.csv` | 卷型 C 对照：卷面 1–8 与题库一致（6/7/8 为选做题） |
| `roster_site01_C.csv` | 名册长表：物理类 40 人可答 6/7；历史类 30 人可答 7/8；艺术类 20 人可答 8 |
| `report_site01_C.csv` | 匹配报送：选做题 6/7/8 选项人数之和均为 30（含必答题 1–5，核对时不计入名册总数） |
| `report_site01_C_badtotal.csv` | **总数错报**：题 6 合计 35 → 报送选作总数 95 ≠ 名册 90 |
| `report_site01_C_badpartition.csv` | **总数相等但分不成**：题 8 合计 55 > 仅可答 8 的去重资格人数 50（题组 `[8]` 违例） |
| `report_site02_C.csv` | site02 的 C 卷小报送（该考点未配名册，沿用原规则；用于交错提交演示） |

既有 A/B 样例：

| 文件 | 内容 |
| --- | --- |
| `mapping_A.csv` | 卷型 A 对照：卷面题号 1–5 与题库一致，选项顺序一致 |
| `mapping_B.csv` | 卷型 B 对照：卷面题号重排（1→3, 2→1, 3→5, 4→2, 5→4），选项重排（A→C, B→A, C→D, D→B） |
| `report_site01_A.csv` / `report_site01_B.csv` / `report_site02_B.csv` | 三个考点的报送样例 |
| `report_site01_A_resubmit.csv` | site01 的 A 卷重报样例（演示整表替换） |
| `mapping_A_v2.csv` | A 卷新对照（演示换表）：卷面 1–4 保留但选项 A↔B、C↔D 对调，卷面第 5 题取消 |
| `report_site01_A_v2.csv` | 适配新对照的报送样例 |

载入名册演示后，可在网页 <http://localhost:5000/roster> 点「查询」查看实时核对与分配，
或在该页选择 `report_site01_C_badtotal.csv` / `_badpartition.csv` 点「试算核对」观察诊断
（试算不写入）；也可在「考点报送」页直接上传这两个错报文件，验证整笔退回且状态保留。

## CSV 格式

- 对照表：`paper_qno,paper_option,bank_qno,bank_option`（或中文表头 `卷面题号,卷面选项,题库题号,题库选项`），UTF-8（可带 BOM）。
- 报送表：`paper_qno,paper_option,count`（或 `卷面题号,卷面选项,作答人数`），`count` 为非负整数。
- 名册表（长表，`POST /api/rosters` 的 `roster_file`）：
  `site,paper_type,category,attendance,answerable_qnos`
  （中文表头 `考点,卷型,报名类别,实到人数,可答题号` 亦可；`answerable_qnos` 内多题号用
  `; ； 、 / |` 或空白分隔，引号内逗号亦可）。选做题清单取各类可答题号的有序并集，至多 10 道。
  网页编辑器提交的是 JSON：
  ```json
  {
    "site": "site01", "paper_type": "C",
    "elective_questions": ["6", "7", "8"],
    "categories": [
      {"category": "物理类", "attendance": 40, "questions": ["6", "7"]},
      {"category": "历史类", "attendance": 30, "questions": ["7", "8"]},
      {"category": "艺术类", "attendance": 20, "questions": ["8"]}
    ]
  }
  ```
- 汇总快照（按版本下载）：`bank_qno,bank_option,total_count,<卷型>_count...`，
  覆盖当前各卷型对照表出现的全部题库题号/选项（无作答记 0）。

## 核对算法与返回诊断

- 记名册选做题集合 Q（≤10），类别 c 的实到 n_c、可答集合 E_c⊆Q；
  报送题项人数 r_q = Σ_{option} count(q, option)。
- 总数：T = Σ_c n_c；R = Σ_{q∈Q} r_q。T≠R → `reason="total_mismatch"`，
  响应与页面直接给出 `roster_total` 与 `report_total`。
- T=R 时枚举题组 S⊆Q（1..2^|Q|−1），资格人数
  `N(S)=Σ_{c:E_c∩S≠∅} n_c`（类别划分考生，故为去重人数）。
  存在 `Σ_{q∈S} r_q > N(S)` 即不可分配；返回**极小违例组**列表
  `violations=[{questions:[...], reported, eligible, excess}]`，
  并附每题 `question_counts`（报送）与 `question_eligible`（单题去重资格）。
- 全部满足 Hall 条件时，以源→类别（容量 n_c）、类别→可答题（∞）、题→汇点（容量 r_q）
  建最大流（Edmonds–Karp），最大流=T 即可行，并提取 `allocation.matrix_rows`
  （每类别分到各题的人数）作为具体分配。该判定与一份独立枚举实现的 300 组随机对拍一致。

## HTTP API

| 方法/路径 | 说明 |
| --- | --- |
| `GET /roster` | 名册录入/核对网页（动态编辑器、试算、单独保存、联合提交、当前名册查询） |
| `POST /api/rosters` | 单独录/换名册：JSON 名册对象，或 multipart `roster`(JSON 字符串)/`roster_file`(名册 CSV)+`site`/`paper_type`。已有现行报送时自动核对；不过则 400 且旧名册保留。返回 `roster_id`、`check` |
| `POST /api/rosters/evaluate` | **试算不写入**：multipart `roster`+报送 `file`；或 JSON 名册带 `use_current_report:true` 用当前生效报送。返回 `check`（HTTP 200，`ok` 表示核对结论） |
| `GET /api/rosters/current?site=&paper_type=` | 当前生效名册 + 当前生效报送的实时核对结果（`exists=false` 表示未配名册） |
| `POST /api/joint-submissions` | 联合提交：multipart `roster`(JSON 字符串或 `roster_file`) + 报送 `file` + `site`/`paper_type`；通过后名册+报送同事务生效并发布 `joint_submission` 版本，返回 `roster_id`/`report_id`/`version_id`/`roster_check`；失败 400 且全部保留原状 |
| `POST /api/mappings` | 表单 `paper_type` + `file`：上传/更换对照表，返回 `mapping_version_id`、新 `version_id`、剔除警告 |
| `POST /api/reports` | 表单 `site` + `paper_type` + `file`：考点报送，整表替换；**有名册时加名册闸门**，失败 400（`roster_check` 含双方总数/违例题组）；成功返回 `report_id`、新 `version_id`、`roster_check` |
| `GET /api/versions/<id>` | 版本元信息 + 快照 CSV + 警告 + `trigger_detail.roster_check`（JSON） |
| `GET /versions/<id>/download` | 下载该版汇总 CSV（直接取快照，不重算） |
| `GET /` `/versions` `/versions/<id>` `/upload/mapping` `/upload/report` `/roster` | 网页 |

核对失败的 400 响应统一为 `{"ok":false,"errors":[中文原因...],"roster_check":{...结构化诊断...}}`。

## 设计要点

- **一致性**：所有写流程为「短写事务（`BEGIN IMMEDIATE`）→ 事务外重算 → 短写事务发布」。
  报送校验失败即回滚，满足“退回整笔、不改对照或统计”。
  联合提交把「名册写入 + 报送写入 + 生效指针」放在**同一个写事务**，任一步核对失败整体回滚，
  因此名册与报送只会一起生效；版本发布在其后的短事务中完成（与既有报送流程同一模式）。
- **名册核对的并发口径**：名册/联合提交的核对计算（含诊断与最大流）在卷型锁与写事务
  **之外**完成，因此校验耗时不会阻塞其他考点；进入写事务后再用当时的现行数据做一次
  无延时权威复核（名册单独提交重读现行报送；报送单独提交在事务内读现行名册），
  关闭“校验与生效之间数据被并发更换”的竞态。提交阶段仍按卷型取进程内锁并由 SQLite
  写事务串行化。
- **核对算法**：总数不符直接返回双方总数；总数相等时用题组枚举做 Hall 判定并给出
  极小违例组，可行时用最大流产出具体分配。选做题至多 10 道，枚举最多 1024 组、
  流网络节点数为「类别+题」量级，开销可忽略。
- **并发（汇总发布）**：每个卷型一把进程内锁；换表重算（可能较慢）只阻塞本卷型。
  版本号全局单调递增，发布事务很短，由 SQLite 串行化。
  因此换表重算/名册校验期间，其他卷型或其他考点的报送会先发布（版本号更小），
  其快照中本卷型仍是此前状态；后续发布时再更新——每个版本都是“当时各卷型最新已算状态”
  的一致快照。
- **部署形态**：单 worker 多线程（gunicorn `--workers 1 --threads 8`），锁为进程内锁；
  多副本部署需把锁改为数据库锁或引入任务队列（见“未完成项”）。
- **演示开关**：环境变量 `MAPPING_RECOMPUTE_DELAY_SECONDS` 可人为拉长换表重算耗时；
  `ROSTER_CHECK_DELAY_SECONDS` 可人为拉长名册核对耗时，
  用于演示/复现“校验期间其他考点仍可报送并先发布”，生产均置 0。

## 实测结果（交付前已在本环境执行）

环境：Python 3.11.2 + 按 `requirements.txt` 安装的 Flask 3.1.3 / gunicorn；
本沙箱无 `docker` 命令，故 Docker 镜像构建未在本机执行（见“未完成项”），
改用与 Dockerfile 完全相同的 gunicorn 启动参数做真实 HTTP 验证。

1. `python3 tests/test_flow.py` —— 基线 **57 项断言全部通过**（改动后复跑无回归），覆盖：
   基本流程/整表替换/无对照整笔退回/按版号下载；换表重算与 4 条剔除警告、旧卷面退回、
   新报送成功；`MAPPING_RECOMPUTE_DELAY_SECONDS=1.5` 交错补报（B 卷 v5 先于 A 卷 v6）；
   全部页面与下载接口冒烟。
2. `python3 tests/test_roster.py` —— 名册功能 **96 项断言全部通过**，覆盖：
   - R1 结构/CSV 解析各类退回（超 10 题、负人数、题号不在清单、重复类别、空可答题等）；
     核对核心与**独立 Hall 枚举在 300 组随机实例上结论完全一致**，可行实例的最大流分配
     行列平衡且只走合资格边；
   - R2 联合提交成功：名册/报送同事务落库、`joint_submission` v2 快照数值与独立核算一致、
     版本详情含名册留档与分配、页面渲染；
   - R3 总数错报联合提交 400 且响应给出双方总数 **90 / 95**，名册/类别/报送/核对日志/版本
     均无写入；
   - R4 总数相等但分不成 400：违例题组 `[8]` 作答 **55** / 去重资格 **50** / 超出 5；
     联合报送含无对照项同样整笔退回且不写名册；
   - R5 名册先行（CSV 录入、不发版本）→ 好报送闸门通过发 v2 → 总数错报与分不成报送均被
     退回，旧报送 r1、C 卷统计 `contribution_json`、名册 #1、版本号 v2 全部不变；
     未配名册的 site02 沿用原规则成功；
   - R6 报送先行 → 好名册单独提交按现行报送核对通过；总数 80 vs 90 的名册、
     资格过窄（题 7 报 30 / 资格 0）的名册均被拒且旧名册 #1 保留；宽松名册整表替换为 #2；
   - R7 试算接口 dry-run（坏文件返回 `partition_failed` 且不写）、`use_current_report`、
     current 查询、`/roster` 等页面冒烟；
   - R8 交错并发（`ROSTER_CHECK_DELAY_SECONDS=1.2`，真实线程+独立 test client）：
     site01 联合校验期间 site02 同卷型报送先得 v2（快照题6-A 仅 site02=5），
     联合随后得 v3（题6-A=15=10+5、题8-D=5）；阶段 B 一个总数错报的坏联合在校验中延时，
     期间 site03 报送仍成功发 v4（累计题6-A=20），坏联合 400 且 site04 无任何写入。
   - 一键复跑：`bash tests/run_all.sh`（57 + 96 项）。
3. gunicorn 真实 HTTP 冒烟（`--workers 1 --threads 8 --bind 127.0.0.1:5050/5051 wsgi:app`）：
   - `samples/load_roster_demo.sh` 成功：mapping_C→v1；名册 CSV 录入 roster #1
     （当时无报送，`check=null`、不发版本）；site01/C 报送 → v2，核对 `ok`、90=90，
     流分配为 物理类 题6=30/题7=10、历史类 题7=20/题8=10、艺术类 题8=20；
   - curl 上传 `report_site01_C_badtotal.csv` 到 `/api/reports` → 400，
     中文错误含「名册实到 90 / 报送 95」；`_badpartition.csv` → 400，
     `violations=[{questions:["8"],reported:55,eligible:50,excess:5}]`；
     之后 `/api/versions/3` 为 404，v2 内容不变；
   - curl multipart（`roster=<json文件>` + 报送文件，与网页同路径）：坏联合 → 400；
     site02 好联合（名册 15 人）→ 200 roster #2 / report r2 / v3，核对 ok 15=15；
   - `/roster`、`/`、`/versions/2` 页面 HTML 均含编辑器、联合提交按钮、名册卡片、
     「名册核对留档」与分配表等关键内容；
   - 在 `ROSTER_CHECK_DELAY_SECONDS=1.5` 的真实 gunicorn 上复现交错提交：
     site01 联合（v3）校验期间 site02 报送先发布 v2，下载快照核对
     v2 题6-A `C_count=5`、v3 题6-A `C_count=15`、题8-D `C_count=5`，与独立核算一致。
4. Docker：本环境没有 `docker`/`docker compose` 可执行文件且无守护进程，
   未实际 `docker compose up --build`；`Dockerfile`、`docker-compose.yml` 未改变启动方式，
   新增代码仅使用 Python 标准库与已声明的 Flask，新模块与模板均在 `COPY app ./app` 范围内。
   上述 gunicorn 验证即 Dockerfile 中同一命令、同一依赖版本区间。

## 未完成项 / 已知限制

- 无登录与权限控制（假定内网可信环境）；如需分角色（教研员/考点）需另加认证。
- 单进程部署：卷型锁在内存中，多副本/多 worker 需改为数据库锁或任务队列；
  名册校验虽已做到锁外执行+锁内复核，提交串行化仍依赖单进程锁与 SQLite 写事务。
- Docker 镜像构建/Compose 启动未在本沙箱实际执行（环境无 docker），需在有 Docker 的
  环境按 `docker compose up --build` 做一次最终确认；数据卷 `appdata:/data` 已配置。
- 名册题号口径为**卷面题号**（与报送 CSV 的 `paper_qno` 一致），核对不经过题库对照映射；
  若教研员希望按题库题号录名册，需要再加一层映射选择。
- 仅录名册成功不发布新版本（名册是基础数据，其核对结果写入 `roster_checks` 并随
  下一次报送/联合版本的 `trigger_detail.roster_check` 留档）；如需“名册变更也出快照版本”
  可再加 trigger 类型。
- 换表后找不到新对照的历史报送行**被剔除并记录警告**，不会阻止换表；
  若业务要求“换表也必须零剔除”，需再加严格模式开关。
- 无报送/名册撤回或删除接口；错报只能由同考点同卷型重新提交整表覆盖。
- 汇总 CSV 为宽表（每卷型一列）；如需长表或分考点明细导出可再加。
- 页面为简易原生 JS 服务端渲染，未做分页（版本/名册很多时列表会很长）。
