"""选做题名册与报送的核对核心（纯逻辑，不依赖 Flask/DB）。

业务口径（见任务说明）：
- 名册按「考点 + 卷型」维护：至多 10 道选做题（卷面题号，与报送 CSV 的
  paper_qno 同口径）；每个报名类别给出实到人数与该类考生可答的题号集合。
- 报送 CSV 是选项级数据：某题的作答人数 = 该题全部选项 count 之和 r_q。
- 每名到场考生恰好答一道选做题，因此名册实到总数 T 必须等于选做题报送总数 R。
- 总数相等仍须存在「按类别资格分配到题」的整数分配。可行性等价于 Hall 条件：
  对任意题组 S，Σ_{q∈S} r_q ≤ N(S)，其中
  N(S) = Σ_{类别 c : E_c ∩ S ≠ ∅} n_c
  即「能答 S 中任一题」的各类实到人数之和——类别是考生的划分，故按类别
  求和就是对考生去重后的资格人数。
- 分不成时，枚举全部 2^m（m≤10）个题组，找出作答人数超过资格人数的
  （极小）违例组并给出双方人数；可行时用最大流构造一份具体分配。
"""
import csv
import io
import re
import time
from collections import deque

from .logic import ValidationError

MAX_ELECTIVE_QUESTIONS = 10
MAX_CATEGORIES = 100

_QNO_SPLIT_RE = re.compile(r"[\s,;；、/|]+")

ROSTER_HEADER_ALIASES = {
    "site": ("site", "考点"),
    "paper_type": ("paper_type", "卷型"),
    "category": ("category", "报名类别", "类别"),
    "attendance": ("attendance", "实到人数", "实到", "人数"),
    "answerable_qnos": ("answerable_qnos", "可答题号", "可答题", "可选题号"),
}


class RosterCheckError(ValidationError):
    """名册核对未通过：携带结构化 check 结果，供 API 返回题组诊断。"""

    def __init__(self, check):
        self.check = check
        super().__init__(check.get("errors") or ["名册与报送核对不通过"])


# ---------------------------------------------------------------- 解析/归一化

def _parse_nonneg_int(value, what):
    if isinstance(value, bool):
        raise ValueError
    if isinstance(value, int):
        n = value
    else:
        s = str(value).strip()
        if re.fullmatch(r"\d+", s):
            n = int(s)
        else:
            raise ValueError
    if n < 0:
        raise ValueError
    return n


def normalize_roster(data):
    """把网页 JSON / CSV 解析出的原始名册归一化为严格结构。

    返回 {"site", "paper_type", "elective_questions": [qno...],
          "categories": [{"category", "attendance", "questions": [qno...]}]}。
    任何结构问题汇总为 ValidationError（整笔退回）。
    """
    if not isinstance(data, dict):
        raise ValidationError(["名册数据必须是 JSON 对象"])
    errors = []

    site = str(data.get("site") or "").strip()
    paper_type = str(data.get("paper_type") or data.get("paperType") or "").strip()
    if not site:
        errors.append("缺少考点 site")
    if not paper_type:
        errors.append("缺少卷型 paper_type")

    raw_electives = (
        data.get("elective_questions")
        or data.get("electives")
        or data.get("qnos")
        or []
    )
    if isinstance(raw_electives, str):
        raw_electives = [x for x in _QNO_SPLIT_RE.split(raw_electives) if x]
    electives, seen_q = [], set()
    for q in raw_electives:
        q = str(q).strip()
        if not q:
            errors.append("选做题题号存在空值")
            continue
        if q in seen_q:
            errors.append(f"选做题题号重复：{q}")
            continue
        seen_q.add(q)
        electives.append(q)
    if not electives:
        errors.append("至少填写 1 道选做题题号（至多 %d 道）" % MAX_ELECTIVE_QUESTIONS)
    elif len(electives) > MAX_ELECTIVE_QUESTIONS:
        errors.append(
            f"选做题至多 {MAX_ELECTIVE_QUESTIONS} 道，当前填写 {len(electives)} 道"
        )

    raw_cats = data.get("categories") or data.get("groups") or []
    if not isinstance(raw_cats, list) or not raw_cats:
        errors.append("至少填写一个报名类别（类别名称、实到人数、可答题号）")
        raw_cats = []

    categories, cat_names = [], set()
    for i, c in enumerate(raw_cats, start=1):
        if not isinstance(c, dict):
            errors.append(f"第 {i} 个报名类别格式错误")
            continue
        name = str(c.get("category") or c.get("name") or c.get("类别") or "").strip()
        if not name:
            errors.append(f"第 {i} 个报名类别缺少类别名称")
            continue
        if name in cat_names:
            errors.append(f"报名类别重复：{name}")
            continue
        try:
            attendance = _parse_nonneg_int(
                c.get("attendance", c.get("count", "")), f"{name} 实到人数"
            )
        except (ValueError, TypeError):
            errors.append(
                f"报名类别「{name}」的实到人数必须是非负整数："
                f"{c.get('attendance', c.get('count'))!r}"
            )
            continue

        raw_qs = c.get("questions") or c.get("answerable_qnos") or c.get("qnos") or []
        if isinstance(raw_qs, str):
            raw_qs = [x for x in _QNO_SPLIT_RE.split(raw_qs) if x]
        qs, qseen = [], set()
        for q in raw_qs:
            q = str(q).strip()
            if not q or q in qseen:
                continue
            qseen.add(q)
            qs.append(q)
        if not qs:
            errors.append(f"报名类别「{name}」未填写可答题号（至少一道）")
            continue
        unknown = [q for q in qs if q not in seen_q]
        if unknown:
            errors.append(
                f"报名类别「{name}」的可答题号 {('、'.join(unknown))} "
                f"不在选做题清单（{('、'.join(electives)) or '空'}）中"
            )
            continue
        cat_names.add(name)
        categories.append(
            {"category": name, "attendance": attendance, "questions": qs}
        )

    if len(categories) > MAX_CATEGORIES:
        errors.append(f"报名类别至多 {MAX_CATEGORIES} 个，当前 {len(categories)} 个")

    if errors:
        raise ValidationError(errors)
    return {
        "site": site,
        "paper_type": paper_type,
        "elective_questions": electives,
        "categories": categories,
    }


def parse_roster_csv(file_storage, site_hint="", paper_type_hint=""):
    """解析名册 CSV（长表）。

    表头：category,attendance,answerable_qnos（可带 site/paper_type 列，
    中文表头亦可）。answerable_qnos 内多题号可用 ; ； 、 / | 空白或引号内逗号分隔。
    选做题清单取各类别可答题号的有序并集（≤10）。
    """
    from .logic import _read_text  # 复用 UTF-8-BOM 读取

    text = _read_text(file_storage)
    reader = csv.reader(io.StringIO(text))
    records = [rec for rec in reader if rec and any(c.strip() for c in rec)]
    if not records:
        raise ValidationError(["名册 CSV 为空或缺少表头"])
    header = [h.strip() for h in records[0]]

    def col(*names):
        for i, h in enumerate(header):
            if h in names:
                return i
        return None

    i_site = col(*ROSTER_HEADER_ALIASES["site"])
    i_pt = col(*ROSTER_HEADER_ALIASES["paper_type"])
    i_cat = col(*ROSTER_HEADER_ALIASES["category"])
    i_att = col(*ROSTER_HEADER_ALIASES["attendance"])
    i_q = col(*ROSTER_HEADER_ALIASES["answerable_qnos"])
    missing = []
    if i_cat is None:
        missing.append("报名类别 category")
    if i_att is None:
        missing.append("实到人数 attendance")
    if i_q is None:
        missing.append("可答题号 answerable_qnos")
    if missing:
        raise ValidationError(
            [f"名册 CSV 缺少必需列：{' / '.join(missing)}"
             "（可用表头：category,attendance,answerable_qnos）"]
        )

    def cell(rec, idx):
        return rec[idx].strip() if idx is not None and idx < len(rec) else ""

    categories, electives, eq_seen = [], [], set()
    csv_site, csv_pt = site_hint.strip(), paper_type_hint.strip()
    for lineno, rec in enumerate(records[1:], start=2):
        if not any(c.strip() for c in rec):
            continue
        if i_site is not None and cell(rec, i_site):
            csv_site = cell(rec, i_site)
        if i_pt is not None and cell(rec, i_pt):
            csv_pt = cell(rec, i_pt)
        name = cell(rec, i_cat)
        att_text = cell(rec, i_att)
        qs = [x for x in _QNO_SPLIT_RE.split(cell(rec, i_q)) if x]
        if not name:
            raise ValidationError([f"名册 CSV 第{lineno}行报名类别为空"])
        try:
            attendance = _parse_nonneg_int(att_text, "实到人数")
        except ValueError:
            raise ValidationError(
                [f"名册 CSV 第{lineno}行（类别 {name}）实到人数不是非负整数：{att_text!r}"]
            )
        if not qs:
            raise ValidationError(
                [f"名册 CSV 第{lineno}行（类别 {name}）可答题号为空"]
            )
        for q in qs:
            if q not in eq_seen:
                eq_seen.add(q)
                electives.append(q)
        categories.append(
            {"category": name, "attendance": attendance, "questions": qs}
        )
    if not categories:
        raise ValidationError(["名册 CSV 没有数据行"])
    return normalize_roster(
        {
            "site": csv_site,
            "paper_type": csv_pt,
            "elective_questions": electives,
            "categories": categories,
        }
    )


# ---------------------------------------------------------------- 核对

def question_totals(report_rows):
    """报送行（paper_qno/paper_option/count）→ 各卷面题号的选项人数之和。"""
    totals = {}
    for r in report_rows:
        q = str(r["paper_qno"]).strip()
        totals[q] = totals.get(q, 0) + int(r["count"])
    return totals


def _build_masks(roster):
    qs = list(roster["elective_questions"])
    index = {q: i for i, q in enumerate(qs)}
    cats = []
    for c in roster["categories"]:
        mask = 0
        for q in c["questions"]:
            mask |= 1 << index[q]
        cats.append(
            {
                "category": c["category"],
                "attendance": int(c["attendance"]),
                "questions": list(c["questions"]),
                "mask": mask,
            }
        )
    return qs, cats


def solve_allocation(qs, cats, question_counts, total):
    """最大流求一份「类别 → 题」的整数分配。

    源点→类别容量 n_c；类别→可答题容量 INF；题→汇点容量 r_q。
    最大流 == total 即存在合法分配；返回非零分配明细与矩阵。
    """
    k, m = len(cats), len(qs)
    source = 0
    cat0 = 1
    q0 = 1 + k
    sink = 1 + k + m
    n_nodes = sink + 1
    cap = [[0] * n_nodes for _ in range(n_nodes)]
    for ci, c in enumerate(cats):
        cap[source][cat0 + ci] = c["attendance"]
    for qi, q in enumerate(qs):
        cap[q0 + qi][sink] = int(question_counts.get(q, 0))
    inf = max(total, 1)
    edges = []  # (ci, qi, u, v, initial_cap)
    for ci, c in enumerate(cats):
        u = cat0 + ci
        for qi, q in enumerate(qs):
            if c["mask"] & (1 << qi):
                v = q0 + qi
                cap[u][v] = inf
                edges.append((ci, qi, u, v, inf))

    flow = 0
    while True:  # Edmonds-Karp
        parent = [-1] * n_nodes
        parent[source] = source
        queue = deque([source])
        while queue and parent[sink] == -1:
            u = queue.popleft()
            for v in range(n_nodes):
                if parent[v] == -1 and cap[u][v] > 0:
                    parent[v] = u
                    queue.append(v)
        if parent[sink] == -1:
            break
        aug = None
        v = sink
        while v != source:
            u = parent[v]
            aug = cap[u][v] if aug is None else min(aug, cap[u][v])
            v = u
        v = sink
        while v != source:
            u = parent[v]
            cap[u][v] -= aug
            cap[v][u] += aug
            v = u
        flow += aug

    matrix = [[0] * m for _ in range(k)]
    assignments = []
    for ci, qi, u, v, init_cap in edges:
        x = init_cap - cap[u][v]  # 净流 = 初始容量 - 正向剩余容量
        if x > 0:
            matrix[ci][qi] = int(x)
            assignments.append(
                {"category": cats[ci]["category"], "question": qs[qi], "count": int(x)}
            )
    rows = [
        {
            "category": cats[ci]["category"],
            "attendance": cats[ci]["attendance"],
            "assign": {qs[qi]: matrix[ci][qi] for qi in range(m) if matrix[ci][qi]},
        }
        for ci in range(k)
    ]
    return {
        "max_flow": int(flow),
        "expected": int(total),
        "feasible": flow == total,
        "assignments": assignments,
        "matrix_rows": rows,
    }


def evaluate_roster(roster, question_counts, delay=0.0):
    """核对名册与报送题项人数，返回结构化结果（不抛异常、不写库）。"""
    if delay and delay > 0:
        time.sleep(delay)  # 测试/演示用：拉长校验阶段，验证校验不阻塞其他考点

    qs, cats = _build_masks(roster)
    m = len(qs)
    r = {q: int(question_counts.get(q, 0)) for q in qs}
    roster_total = sum(c["attendance"] for c in cats)
    report_total = sum(r.values())

    eligible_single = {}
    for i, q in enumerate(qs):
        bit = 1 << i
        eligible_single[q] = sum(c["attendance"] for c in cats if c["mask"] & bit)

    result = {
        "ok": False,
        "reason": None,  # 'total_mismatch' | 'partition_failed' | 'ok'
        "roster_total": roster_total,
        "report_total": report_total,
        "question_counts": r,
        "question_eligible": eligible_single,
        "violations": [],
        "allocation": None,
        "errors": [],
    }

    # 第一道：两边总数
    if roster_total != report_total:
        result["reason"] = "total_mismatch"
        result["errors"] = [
            f"名册实到人数合计 {roster_total} 人；报送 CSV 选做题作答人数合计 "
            f"{report_total} 人（按名册 {len(qs)} 道选做题逐题汇总选项人数）；"
            f"两边总数不一致，整笔退回。"
        ]
        return result

    # 第二道：总数相等，枚举题组检查 Hall 条件
    violating = []
    for mask in range(1, 1 << m):
        group = [qs[i] for i in range(m) if (mask >> i) & 1]
        reported = sum(r[q] for q in group)
        eligible = sum(c["attendance"] for c in cats if c["mask"] & mask)
        if reported > eligible:
            violating.append(
                {
                    "questions": group,
                    "reported": reported,
                    "eligible": eligible,
                    "excess": reported - eligible,
                    "mask": mask,
                }
            )

    if violating:
        # 只保留包含关系下的极小违例组（最直接的瓶颈题组），按超出人数排序。
        minimal = []
        for v in violating:
            contained_by_smaller = any(
                u is not v
                and u["mask"] != v["mask"]
                and (u["mask"] & v["mask"]) == u["mask"]
                for u in violating
            )
            if not contained_by_smaller:
                minimal.append(v)
        minimal.sort(key=lambda v: (-v["excess"], v["reported"], len(v["questions"])))
        result["reason"] = "partition_failed"
        result["violations"] = [
            {
                "questions": v["questions"],
                "reported": v["reported"],
                "eligible": v["eligible"],
                "excess": v["excess"],
            }
            for v in minimal[:20]
        ]
        result["errors"] = [
            f"题组 {('、'.join(v['questions']))}：报送作答人数 {v['reported']} 人，"
            f"但能答该组任一题的考生去重后仅 {v['eligible']} 人"
            f"（超出 {v['excess']} 人），无法把每人分进合资格的题。"
            for v in result["violations"][:5]
        ]
        return result

    allocation = solve_allocation(qs, cats, r, roster_total)
    if not allocation["feasible"]:  # 理论上与枚举等价，兜底
        result["reason"] = "partition_failed"
        result["errors"] = [
            f"总数虽相等（均为 {roster_total} 人），但不存在满足类别可答题号限制的分配。"
        ]
        return result

    result["ok"] = True
    result["reason"] = "ok"
    result["allocation"] = allocation
    return result


def compact_check(check):
    """去掉/保留为 JSON 安全的精简核对结果（用于版本详情与日志）。"""
    if not check:
        return None
    return {
        "ok": check["ok"],
        "reason": check["reason"],
        "roster_total": check["roster_total"],
        "report_total": check["report_total"],
        "question_counts": check["question_counts"],
        "question_eligible": check["question_eligible"],
        "violations": check["violations"],
        "allocation": check["allocation"],
        "errors": check["errors"],
    }
