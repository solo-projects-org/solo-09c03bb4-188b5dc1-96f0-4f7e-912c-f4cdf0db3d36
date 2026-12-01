#!/usr/bin/env python3
"""名册（选做题）功能端到端实测脚本（不依赖 pytest）。

覆盖：
  R1 名册结构/CSV 解析 + 核对核心的随机化 Hall 性质检验
  R2 联合提交成功：名册+报送原子生效、新版汇总数值、版本留档与分配
  R3 总数错报（联合）：400 且给出双方总数，什么都不写
  R4 总数相等但分不成（联合）：400 给出违例题组双方人数，什么都不写
  R5 先录名册后报送：名册先行不发版本；报送闸门放行；错报整笔退回且旧数据保留
  R6 先报送后录名册：名册单独提交按现行报送校验；坏名册退回且旧名册保留
  R7 试算接口 / 当前名册查询 / 页面冒烟
  R8 交错提交：名册校验延时期间，其他考点同卷型报送先发布；失败的联合提交不阻塞他人
"""
import csv
import io
import json
import os
import random
import sqlite3
import sys
import tempfile
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import create_app  # noqa: E402
from app import roster_core as rc  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SAMPLES = os.path.join(ROOT, "samples")

PASS, FAIL = [], []


def check(name, cond, extra=""):
    if cond:
        PASS.append(name)
        print(f"  PASS {name}")
    else:
        FAIL.append(name)
        print(f"  FAIL {name}  {extra}")


def make_client(roster_delay=0.0, mapping_delay=0.0):
    tmpdir = tempfile.mkdtemp(prefix="rosterdb_")
    dbpath = os.path.join(tmpdir, "test.db")
    app = create_app({
        "DATABASE": dbpath,
        "ROSTER_CHECK_DELAY_SECONDS": roster_delay,
        "MAPPING_RECOMPUTE_DELAY_SECONDS": mapping_delay,
        "TESTING": True,
    })
    return app, app.test_client(), dbpath


def query(dbpath, sql, args=()):
    conn = sqlite3.connect(dbpath)
    try:
        return conn.execute(sql, args).fetchall()
    finally:
        conn.close()


def sample_bytes(filename):
    with open(os.path.join(SAMPLES, filename), "rb") as f:
        return f.read()


def upload_mapping(client, paper_type, filename="mapping_C.csv"):
    return client.post(
        "/api/mappings",
        data={"paper_type": paper_type,
              "file": (io.BytesIO(sample_bytes(filename)), filename)},
        content_type="multipart/form-data",
    )


def upload_report(client, site, paper_type, filename):
    return client.post(
        "/api/reports",
        data={"site": site, "paper_type": paper_type,
              "file": (io.BytesIO(sample_bytes(filename)), filename)},
        content_type="multipart/form-data",
    )


DEMO_ROSTER = {
    "site": "site01",
    "paper_type": "C",
    "elective_questions": ["6", "7", "8"],
    "categories": [
        {"category": "物理类", "attendance": 40, "questions": ["6", "7"]},
        {"category": "历史类", "attendance": 30, "questions": ["7", "8"]},
        {"category": "艺术类", "attendance": 20, "questions": ["8"]},
    ],
}


def parse_agg(csv_text):
    rows = list(csv.reader(io.StringIO(csv_text)))
    header, body = rows[0], rows[1:]
    out = {}
    for r in body:
        out[(r[0], r[1])] = {header[i]: int(r[i]) for i in range(2, len(header))}
    return header, out


def download(client, vid):
    r = client.get(f"/versions/{vid}/download")
    assert r.status_code == 200
    return r.get_data(as_text=True)


# ---------------------------------------------------------------- R1 核心

def test_core_properties():
    print("== R1：名册解析与核对核心（含 300 组随机 Hall 性质检验） ==")

    # 结构校验
    bad_cases = [
        ({"site": "s", "paper_type": "C", "elective_questions": [str(i) for i in range(11)],
          "categories": [{"category": "c", "attendance": 1, "questions": ["1"]}]},
         "至多 10"),
        ({"site": "s", "paper_type": "C", "elective_questions": ["6"],
          "categories": [{"category": "c", "attendance": -1, "questions": ["6"]}]},
         "非负整数"),
        ({"site": "s", "paper_type": "C", "elective_questions": ["6"],
          "categories": [{"category": "c", "attendance": 1, "questions": ["9"]}]},
         "不在选做题清单"),
        ({"site": "s", "paper_type": "C", "elective_questions": ["6", "6"],
          "categories": [{"category": "c", "attendance": 1, "questions": ["6"]}]},
         "重复"),
        ({"site": "s", "paper_type": "C", "elective_questions": ["6"],
          "categories": []},
         "至少填写一个报名类别"),
        ({"site": "s", "paper_type": "C", "elective_questions": ["6"],
          "categories": [{"category": "c", "attendance": 5, "questions": []}]},
         "未填写可答题号"),
    ]
    for i, (data, needle) in enumerate(bad_cases):
        try:
            rc.normalize_roster(data)
            check(f"坏名册结构 case{i} 被拒（含 {needle}）", False, "未抛错")
        except rc.ValidationError as e:
            check(f"坏名册结构 case{i} 被拒（含 {needle}）",
                  any(needle in m for m in e.errors), str(e.errors))

    # CSV 长表解析（; 分隔多题号、中文/英文表头由 API 路径另测，这里直接喂字节）
    csv_text = ("site,paper_type,category,attendance,answerable_qnos\n"
                "site01,C,物理类,40,\"6;7\"\n"
                "site01,C,历史类,30,7、8\n")
    roster = rc.parse_roster_csv(io.BytesIO(csv_text.encode("utf-8")))
    check("名册 CSV 解析：选做题并集有序", roster["elective_questions"] == ["6", "7", "8"],
          str(roster["elective_questions"]))
    check("名册 CSV 解析：类别与分号/顿号题号",
          roster["categories"][0]["questions"] == ["6", "7"]
          and roster["categories"][1]["questions"] == ["7", "8"],
          str(roster["categories"]))

    # 样例三场景
    good_qc = rc.question_totals([
        {"paper_qno": "6", "count": 30}, {"paper_qno": "7", "count": 30},
        {"paper_qno": "8", "count": 30}])
    res = rc.evaluate_roster(DEMO_ROSTER, good_qc)
    check("样例好名册+好报送 -> ok", res["ok"] and res["reason"] == "ok", str(res))
    alloc = res["allocation"]
    check("好场景最大流=90 且分配行列平衡",
          alloc["feasible"] and alloc["max_flow"] == 90
          and all(sum(r["assign"].values()) == r["attendance"] for r in alloc["matrix_rows"])
          and sum(q for row in alloc["matrix_rows"] for q in row["assign"].values()) == 90,
          str(alloc))

    # 随机性质：评估结论必须与独立枚举的 Hall 条件一致；可行时分配必须合法平衡
    rng = random.Random(20261201)
    mismatches = 0
    alloc_bad = 0
    for _ in range(300):
        m = rng.randint(1, 6)
        qs = [str(i) for i in range(m)]
        k = rng.randint(1, 8)
        cats = []
        for ci in range(k):
            qmask = [q for q in qs if rng.random() < 0.6]
            if not qmask:
                qmask = [rng.choice(qs)]
            cats.append({"category": f"c{ci}", "attendance": rng.randint(0, 30),
                          "questions": qmask})
        T = sum(c["attendance"] for c in cats)
        if rng.random() < 0.7:
            # 总数相等：把 T 随机拆到各题
            cuts = sorted(rng.sample(range(T + m), min(T + m, m - 1))) if T else []
            counts = [0] * m
            prev = 0
            points = sorted(rng.randint(0, T) for _ in range(m - 1))
            for i in range(m):
                nxt = points[i] if i < m - 1 else T
                counts[i] = nxt - prev
                prev = nxt
            qc = {q: counts[i] for i, q in enumerate(qs)}
        else:
            qc = {q: rng.randint(0, 25) for q in qs}
        res = rc.evaluate_roster(
            {"site": "x", "paper_type": "C", "elective_questions": qs,
             "categories": cats}, qc)

        # 独立 Hall 判定（测试内另写一遍枚举）
        R = sum(qc.values())
        hall_ok = (T == R)
        if hall_ok:
            for mask in range(1, 1 << m):
                rep = sum(qc[qs[i]] for i in range(m) if (mask >> i) & 1)
                elig = sum(c["attendance"] for c in cats
                           if any((1 << qs.index(q)) & mask for q in c["questions"]))
                if rep > elig:
                    hall_ok = False
                    break
        if res["ok"] != hall_ok:
            mismatches += 1
            print("    判定不一致:", qs, cats, qc, res["reason"], res["violations"])
        if res["ok"]:
            a = res["allocation"]
            col_sum = {q: 0 for q in qs}
            eligible_pairs = {(c["category"], q) for c in cats for q in c["questions"]}
            ok_bal = True
            for row in a["matrix_rows"]:
                if sum(row["assign"].values()) != row["attendance"]:
                    ok_bal = False
                for q, x in row["assign"].items():
                    col_sum[q] += x
                    if (row["category"], q) not in eligible_pairs or x < 0:
                        ok_bal = False
            if col_sum != qc or not ok_bal or a["max_flow"] != T:
                alloc_bad += 1
    check("300 组随机实例：评估 ok 与独立 Hall 枚举完全一致", mismatches == 0,
          f"mismatches={mismatches}")
    check("300 组随机可行实例：分配行列平衡且只走合资格边", alloc_bad == 0,
          f"alloc_bad={alloc_bad}")


# ---------------------------------------------------------------- R2 联合成功

def test_joint_success():
    print("== R2：名册+报送联合提交成功，一起生效并发新版 ==")
    app, c, db = make_client()
    j = upload_mapping(c, "C").get_json()
    check("上传 C 对照 -> v1", j["ok"] and j["version_id"] == 1, str(j))

    roster_json = json.dumps(DEMO_ROSTER, ensure_ascii=False)
    r = c.post(
        "/api/joint-submissions",
        data={"site": "site01", "paper_type": "C", "roster": roster_json,
              "file": (io.BytesIO(sample_bytes("report_site01_C.csv")),
                       "report_site01_C.csv")},
        content_type="multipart/form-data",
    )
    j = r.get_json()
    check("联合提交 200 且 ok", r.status_code == 200 and j.get("ok") is True, str(j)[:500])
    check("联合返回 roster_id=1 / report_id=1 / version_id=2",
          j.get("roster_id") == 1 and j.get("report_id") == 1 and j.get("version_id") == 2,
          str(j))
    chk = j.get("roster_check") or {}
    check("联合核对通过且总数 90/90",
          chk.get("ok") is True and chk.get("roster_total") == 90
          and chk.get("report_total") == 90 and chk.get("reason") == "ok", str(chk)[:300])
    check("联合核对含可行分配明细",
          chk.get("allocation", {}).get("max_flow") == 90
          and len(chk["allocation"]["assignments"]) >= 3, str(chk.get("allocation")))

    check("DB：生效名册指向 #1",
          query(db, "SELECT roster_id FROM effective_rosters WHERE site='site01' AND paper_type='C'")[0][0] == 1)
    check("DB：名册类别 3 行",
          query(db, "SELECT COUNT(*) FROM roster_categories WHERE roster_id=1")[0][0] == 3)
    check("DB：生效报送指向 r1",
          query(db, "SELECT report_id FROM effective_reports WHERE site='site01' AND paper_type='C'")[0][0] == 1)
    check("DB：核对留档 mode=joint ok=1",
          query(db, "SELECT mode, ok FROM roster_checks WHERE site='site01'")[0] == ("joint", 1))

    header, agg = parse_agg(download(c, 2))
    check("v2 表头含 C_count", header[-1] == "C_count", str(header))
    # 独立核算：mapping_C 为恒等映射，直接读好报送
    exp = {}
    with open(os.path.join(SAMPLES, "report_site01_C.csv"), newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            key = (row["paper_qno"], row["paper_option"])
            exp[key] = exp.get(key, 0) + int(row["count"])  # 恒等映射到 bank 同题号选项
    ok_vals = all(agg.get((q, o), {}).get("C_count") == n for (q, o), n in exp.items())
    check("v2 中 C 卷数值与样例报送独立核算一致（含必答题 1-5）", ok_vals,
          str({k: agg.get(k) for k in list(exp)[:4]}))
    check("v2 选做题题6 A=10 / 题8 D=5",
          agg[("6", "A")]["C_count"] == 10 and agg[("8", "D")]["C_count"] == 5,
          str(agg.get(("6", "A"))))
    v = c.get("/api/versions/2").get_json()
    check("v2 trigger=joint_submission 且详情带 roster_check",
          v["trigger_type"] == "joint_submission"
          and v["trigger_detail"]["roster_check"]["reason"] == "ok"
          and v["trigger_detail"]["roster_id"] == 1, str(v["trigger_type"]))

    # 版本详情页渲染名册留档
    r = c.get("/versions/2")
    check("版本详情页 200 且含名册核对留档",
          r.status_code == 200 and "名册核对留档".encode() in r.data, str(r.status_code))
    r = c.get("/roster?site=site01&paper_type=C")
    check("名册页带参数 200", r.status_code == 200 and "选做题名册录入".encode() in r.data)
    r = c.get("/")
    check("首页含已配置名册卡片", r.status_code == 200 and "已配置名册".encode() in r.data)


# ---------------------------------------------------------------- R3 总数错报

def test_total_mismatch_joint():
    print("== R3：总数错报联合提交被拒，给出双方总数且不落任何数据 ==")
    app, c, db = make_client()
    upload_mapping(c, "C")  # v1
    before_v = query(db, "SELECT MAX(id) FROM versions")[0][0]

    r = c.post(
        "/api/joint-submissions",
        data={"site": "site01", "paper_type": "C",
              "roster": json.dumps(DEMO_ROSTER, ensure_ascii=False),
              "file": (io.BytesIO(sample_bytes("report_site01_C_badtotal.csv")),
                       "badtotal.csv")},
        content_type="multipart/form-data",
    )
    j = r.get_json()
    check("总数错报联合提交 -> 400", r.status_code == 400 and j["ok"] is False, str(j)[:300])
    chk = j.get("roster_check") or {}
    check("错误类型 total_mismatch", chk.get("reason") == "total_mismatch", str(chk))
    check("响应给出双方总数 90 / 95",
          chk.get("roster_total") == 90 and chk.get("report_total") == 95, str(chk))
    joined = "\n".join(j.get("errors", []))
    check("中文错误同时列出 90 与 95", "90" in joined and "95" in joined, joined)

    check("拒绝后无名册", query(db, "SELECT COUNT(*) FROM rosters")[0][0] == 0)
    check("拒绝后无名册类别", query(db, "SELECT COUNT(*) FROM roster_categories")[0][0] == 0)
    check("拒绝后无报送", query(db, "SELECT COUNT(*) FROM reports")[0][0] == 0)
    check("拒绝后无核对留档", query(db, "SELECT COUNT(*) FROM roster_checks")[0][0] == 0)
    check("拒绝后未新增版本", query(db, "SELECT MAX(id) FROM versions")[0][0] == before_v == 1)
    check("拒绝后首页仍只有对照版本", c.get("/api/versions/2").status_code == 404)


# ---------------------------------------------------------------- R4 分不成

def test_partition_failure_joint():
    print("== R4：总数相等但分不成 -> 列出违例题组双方人数 ==")
    app, c, db = make_client()
    upload_mapping(c, "C")
    r = c.post(
        "/api/joint-submissions",
        data={"site": "site01", "paper_type": "C",
              "roster": json.dumps(DEMO_ROSTER, ensure_ascii=False),
              "file": (io.BytesIO(sample_bytes("report_site01_C_badpartition.csv")),
                       "badpartition.csv")},
        content_type="multipart/form-data",
    )
    j = r.get_json()
    check("分配失败联合提交 -> 400", r.status_code == 400 and not j["ok"], str(j)[:300])
    chk = j["roster_check"]
    check("错误类型 partition_failed 且总数仍相等 90/90",
          chk["reason"] == "partition_failed"
          and chk["roster_total"] == 90 and chk["report_total"] == 90, str(chk))
    vs = chk["violations"]
    check("列出违例题组 [8]：作答 55 / 资格 50 / 超出 5",
          len(vs) == 1 and vs[0]["questions"] == ["8"]
          and vs[0]["reported"] == 55 and vs[0]["eligible"] == 50
          and vs[0]["excess"] == 5, str(vs))
    joined = "\n".join(j["errors"])
    check("中文原因含题8 与 55、50", "8" in joined and "55" in joined and "50" in joined, joined)
    check("拒绝后名册/报送/版本均未写入",
          query(db, "SELECT COUNT(*) FROM rosters")[0][0] == 0
          and query(db, "SELECT COUNT(*) FROM reports")[0][0] == 0
          and query(db, "SELECT MAX(id) FROM versions")[0][0] == 1)

    # 联合提交中报送含无对照项 -> 400 且不写名册
    r = c.post(
        "/api/joint-submissions",
        data={"site": "site01", "paper_type": "C",
              "roster": json.dumps(DEMO_ROSTER),
              "file": (io.BytesIO(b"paper_qno,paper_option,count\n99,A,3\n6,A,5\n"),
                       "unmapped.csv")},
        content_type="multipart/form-data",
    )
    j = r.get_json()
    check("联合报送含无对照项 -> 400 且指明 99",
          r.status_code == 400 and any("99" in e for e in j["errors"]), str(j)[:300])
    check("对照退回同样不写名册", query(db, "SELECT COUNT(*) FROM rosters")[0][0] == 0)


# ---------------------------------------------------------------- R5 名册先行

def test_roster_first_then_report_gate():
    print("== R5：尚无报送先录名册；报送时按现行名册校验；错报退回保留旧报送 ==")
    app, c, db = make_client()
    upload_mapping(c, "C")  # v1

    # 名册 CSV 方式单独录入（multipart roster_file）
    r = c.post(
        "/api/rosters",
        data={"site": "site01", "paper_type": "C",
              "roster_file": (io.BytesIO(sample_bytes("roster_site01_C.csv")),
                              "roster_site01_C.csv")},
        content_type="multipart/form-data",
    )
    j = r.get_json()
    check("名册 CSV 单独录入 -> 200", r.status_code == 200 and j["ok"] and j["roster_id"] == 1, str(j)[:300])
    check("无名册报送时 check=null（不核对）", j.get("check") is None, str(j.get("check")))
    check("名册先行不发布汇总版本", query(db, "SELECT MAX(id) FROM versions")[0][0] == 1)

    r = c.get("/api/rosters/current?site=site01&paper_type=C")
    j = r.get_json()
    check("current：exists 且 report_present=False",
          j["exists"] is True and j["report_present"] is False and j["check"] is None, str(j)[:200])

    # 正常报送 -> 闸门通过并发布 v2
    r = upload_report(c, "site01", "C", "report_site01_C.csv")
    j = r.get_json()
    check("有名册后好报送 -> 200 v2", r.status_code == 200 and j["ok"] and j["version_id"] == 2, str(j)[:300])
    check("报送响应带回名册核对通过",
          j["roster_check"] and j["roster_check"]["ok"] and j["roster_check"]["roster_total"] == 90,
          str(j.get("roster_check"))[:200])
    good_rid = query(db, "SELECT report_id FROM effective_reports WHERE site='site01' AND paper_type='C'")[0][0]
    state_before = query(db, "SELECT contribution_json FROM paper_state WHERE paper_type='C'")[0][0]

    # 总数错报的报送 -> 整笔退回
    r = upload_report(c, "site01", "C", "report_site01_C_badtotal.csv")
    j = r.get_json()
    check("总数错报报送被闸门退回 400", r.status_code == 400 and not j["ok"], str(j)[:200])
    check("退回响应含双方总数",
          j["roster_check"]["roster_total"] == 90 and j["roster_check"]["report_total"] == 95,
          str(j.get("roster_check")))
    check("退回后版本仍为 v2", query(db, "SELECT MAX(id) FROM versions")[0][0] == 2)
    check("退回后报送记录仍只有 1 笔且生效的是好报送 r1",
          query(db, "SELECT COUNT(*) FROM reports")[0][0] == 1
          and query(db, "SELECT report_id FROM effective_reports WHERE site='site01' AND paper_type='C'")[0][0] == good_rid == 1)
    check("退回后 C 卷统计未改动",
          query(db, "SELECT contribution_json FROM paper_state WHERE paper_type='C'")[0][0] == state_before)
    check("退回后名册仍是 #1",
          query(db, "SELECT roster_id FROM effective_rosters WHERE site='site01' AND paper_type='C'")[0][0] == 1)

    # 分不成的报送同样退回
    r = upload_report(c, "site01", "C", "report_site01_C_badpartition.csv")
    j = r.get_json()
    check("分不成报送被退回且含违例组 [8] 55/50",
          r.status_code == 400 and j["roster_check"]["violations"][0]["questions"] == ["8"]
          and j["roster_check"]["violations"][0]["reported"] == 55, str(j)[:300])
    check("再次退回后仍只有好报送、版本仍 v2",
          query(db, "SELECT COUNT(*) FROM reports")[0][0] == 1
          and query(db, "SELECT MAX(id) FROM versions")[0][0] == 2)

    # 未配置名册的考点沿用原规则（site02 报送成功）
    r = upload_report(c, "site02", "C", "report_site02_C.csv")
    j = r.get_json()
    check("未配置名册的 site02 报送沿用原规则 -> v3",
          r.status_code == 200 and j["ok"] and j["version_id"] == 3 and j["roster_check"] is None, str(j)[:200])


# ---------------------------------------------------------------- R6 报送先行

def test_report_first_then_roster():
    print("== R6：先报送后录名册；名册单独提交按现行报送校验；坏名册保留旧名册 ==")
    app, c, db = make_client()
    upload_mapping(c, "C")  # v1
    r = upload_report(c, "site01", "C", "report_site01_C.csv")
    check("先报送（无名册）-> v2", r.get_json()["version_id"] == 2)

    # 好名册单独提交：与现行报送核对通过
    r = c.post("/api/rosters", json=DEMO_ROSTER)
    j = r.get_json()
    check("好名册单独录入 -> 200 且核对通过",
          r.status_code == 200 and j["ok"] and j["roster_id"] == 1
          and j["check"]["ok"] is True and j["check"]["roster_total"] == 90, str(j)[:300])
    check("名册单独提交不新增版本（汇总仍 v2）",
          query(db, "SELECT MAX(id) FROM versions")[0][0] == 2)
    check("核对留档 mode=roster_only",
          query(db, "SELECT mode, ok FROM roster_checks WHERE roster_id=1")[0] == ("roster_only", 1))

    # 坏名册（总数不符）-> 400，旧名册保留
    bad_total_roster = dict(DEMO_ROSTER, categories=[
        {"category": "全体", "attendance": 80, "questions": ["6", "7", "8"]}])
    r = c.post("/api/rosters", json=bad_total_roster)
    j = r.get_json()
    check("总数不符的名册被拒 400（80 vs 90）",
          r.status_code == 400 and j["roster_check"]["reason"] == "total_mismatch"
          and j["roster_check"]["roster_total"] == 80
          and j["roster_check"]["report_total"] == 90, str(j)[:300])
    check("坏名册未写入（rosters 仍 1 行，生效仍 #1）",
          query(db, "SELECT COUNT(*) FROM rosters")[0][0] == 1
          and query(db, "SELECT roster_id FROM effective_rosters")[0][0] == 1)

    # 等总数但资格过窄、分不成的名册 -> 400，违例组为题7（报30 / 资格0）
    bad_part_roster = {
        "site": "site01", "paper_type": "C",
        "elective_questions": ["6", "7", "8"],
        "categories": [
            {"category": "甲类", "attendance": 60, "questions": ["6"]},
            {"category": "乙类", "attendance": 30, "questions": ["8"]},
        ],
    }
    r = c.post("/api/rosters", json=bad_part_roster)
    j = r.get_json()
    vs = (j.get("roster_check") or {}).get("violations") or []
    check("资格过窄名册被拒且违例组含题7（30>0）",
          r.status_code == 400 and j["roster_check"]["reason"] == "partition_failed"
          and any(v["questions"] == ["7"] and v["reported"] == 30 and v["eligible"] == 0
                  for v in vs), str(vs))
    check("分不成的坏名册同样保留旧名册 #1",
          query(db, "SELECT roster_id FROM effective_rosters")[0][0] == 1
          and query(db, "SELECT COUNT(*) FROM rosters")[0][0] == 1)

    # 换成一份宽松名册（全体可答三题，90 人）-> 成功整表替换为 #2
    ok_roster = {
        "site": "site01", "paper_type": "C",
        "elective_questions": ["6", "7", "8"],
        "categories": [{"category": "全体考生", "attendance": 90,
                        "questions": ["6", "7", "8"]}],
    }
    r = c.post("/api/rosters", json=ok_roster)
    j = r.get_json()
    check("宽松名册替换成功 -> roster #2 且核对通过",
          r.status_code == 200 and j["ok"] and j["roster_id"] == 2 and j["check"]["ok"],
          str(j)[:200])
    check("生效名册已整表替换为 #2，类别为 1 行",
          query(db, "SELECT roster_id FROM effective_rosters")[0][0] == 2
          and query(db, "SELECT COUNT(*) FROM roster_categories WHERE roster_id=2")[0][0] == 1)

    # 结构坏名册（超 10 题）在 JSON 解析阶段即 400
    too_many = dict(ok_roster, elective_questions=[str(i) for i in range(10, 21)])
    r = c.post("/api/rosters", json=too_many)
    check("JSON 名册超 10 题 -> 400", r.status_code == 400 and "至多 10" in str(r.get_json()),
          str(r.get_json())[:200])


# ---------------------------------------------------------------- R7 试算/查询/页面

def test_evaluate_and_pages():
    print("== R7：试算接口（不写入）、current 查询、页面冒烟 ==")
    app, c, db = make_client()
    upload_mapping(c, "C")
    c.post("/api/rosters", json=DEMO_ROSTER)  # 名册已存、无报送

    # 试算：上传好报送文件 -> 200 且 check.ok，且不写报送/版本
    r = c.post(
        "/api/rosters/evaluate",
        data={"roster": json.dumps(DEMO_ROSTER, ensure_ascii=False),
              "file": (io.BytesIO(sample_bytes("report_site01_C_badpartition.csv")),
                       "bad.csv")},
        content_type="multipart/form-data",
    )
    j = r.get_json()
    check("试算坏分配文件 -> 200（dry-run）且 check.partition_failed",
          r.status_code == 200 and j["ok"] is False
          and j["check"]["reason"] == "partition_failed", str(j)[:200])
    check("试算不写入任何报送/版本",
          query(db, "SELECT COUNT(*) FROM reports")[0][0] == 0
          and query(db, "SELECT MAX(id) FROM versions")[0][0] == 1)

    # 试算：用当前生效报送（先报送好数据）
    upload_report(c, "site01", "C", "report_site01_C.csv")
    r = c.post("/api/rosters/evaluate",
               json={**DEMO_ROSTER, "use_current_report": True})
    j = r.get_json()
    check("试算使用当前生效报送 -> ok",
          r.status_code == 200 and j["ok"] is True and j["report_source"] == "current_effective",
          str(j)[:200])

    # 试算要求文件或当前报送
    r = c.post("/api/rosters/evaluate", json=DEMO_ROSTER)
    check("无文件且未要求当前报送 -> 核对空计数（返回结果或 400 均可，关键不写）",
          r.status_code in (200, 400))

    # 页面
    for path in ["/roster", "/upload/report", "/", "/versions", "/versions/1"]:
        rr = c.get(path)
        check(f"GET {path} -> 200", rr.status_code == 200, str(rr.status_code))
    check("GET /roster 含编辑器与联合提交按钮",
          "名册 + 报送 联合提交".encode() in c.get("/roster").data)
    check("GET /api/rosters/current 缺参数 -> 400",
          c.get("/api/rosters/current?site=").status_code == 400)
    check("GET /api/rosters/current 未配置 -> exists=false",
          c.get("/api/rosters/current?site=nope&paper_type=C").get_json()["exists"] is False)


# ---------------------------------------------------------------- R8 交错并发

def test_interleaved_validation():
    print("== R8：名册校验延时期间其他考点同卷型报送先发布；失败联合不阻塞 ==")
    app, c, db = make_client(roster_delay=1.2)
    upload_mapping(c, "C")  # v1

    result = {}

    def joint_good():
        c2 = app.test_client()
        try:
            result["good"] = c2.post(
                "/api/joint-submissions",
                data={"site": "site01", "paper_type": "C",
                      "roster": json.dumps(DEMO_ROSTER, ensure_ascii=False),
                      "file": (io.BytesIO(sample_bytes("report_site01_C.csv")),
                               "report_site01_C.csv")},
                content_type="multipart/form-data",
            ).get_json()
        except Exception as e:  # noqa: BLE001
            result["good_error"] = repr(e)

    t = threading.Thread(target=joint_good)
    t0 = time.time()
    t.start()
    time.sleep(0.3)  # 让联合提交进入带延时的外层校验（未持卷型锁）

    # 另一考点 site02 同卷型 C 的报送（无名册，原规则）应先完成并发布 v2
    j2 = upload_report(c, "site02", "C", "report_site02_C.csv").get_json()
    check("校验期间 site02 报送成功", j2.get("ok") is True, str(j2))
    vb = j2.get("version_id")
    t.join()
    elapsed = time.time() - t0
    good = result.get("good", {})
    check("联合好提交无异常且成功", "good_error" not in result and good.get("ok") is True,
          result.get("good_error", str(good)[:300]))
    va = good.get("version_id")
    check(f"site02 版本 v{vb} 先于联合版本 v{va} 发布", isinstance(vb, int) and isinstance(va, int) and vb < va,
          f"vb={vb} va={va}")
    check("名册校验延时确实生效（>=1.2s）", elapsed >= 1.2, f"elapsed={elapsed:.2f}")

    # v2（site02 先发布）快照中只有 site02 的 C 贡献，site01 联合尚未生效
    _, agg_vb = parse_agg(download(c, vb))
    check(f"v{vb} 中题6-A 仅 site02（5），site01 未计入",
          agg_vb[("6", "A")]["C_count"] == 5, str(agg_vb.get(("6", "A"))))
    # 联合发布的 v3 同时包含两考点
    _, agg_va = parse_agg(download(c, va))
    check(f"v{va} 中题6-A = site01(10)+site02(5)=15",
          agg_va[("6", "A")]["C_count"] == 15, str(agg_va.get(("6", "A"))))
    check(f"v{va} 中题8-D = site01(5)+site02(0)=5",
          agg_va[("8", "D")]["C_count"] == 5, str(agg_va.get(("8", "D"))))
    check("两考点名册状态正确（仅 site01 有名册）",
          query(db, "SELECT site FROM effective_rosters ORDER BY site") == [("site01",)])

    # 阶段 B：一个必然失败（总数错报）的联合提交在校验中延时，
    # 期间另一考点 site03 仍可报送发布；失败联合不留任何数据。
    result2 = {}

    def joint_bad():
        c3 = app.test_client()
        try:
            resp = c3.post(
                "/api/joint-submissions",
                data={"site": "site04", "paper_type": "C",
                      "roster": json.dumps(DEMO_ROSTER, ensure_ascii=False),
                      "file": (io.BytesIO(sample_bytes("report_site01_C_badtotal.csv")),
                               "badtotal.csv")},
                content_type="multipart/form-data",
            )
            result2["status"] = resp.status_code
            result2["j"] = resp.get_json()
        except Exception as e:  # noqa: BLE001
            result2["error"] = repr(e)

    t2 = threading.Thread(target=joint_bad)
    t2.start()
    time.sleep(0.3)
    j3 = upload_report(c, "site03", "C", "report_site02_C.csv").get_json()
    check("失败联合校验期间 site03 报送仍成功", j3.get("ok") is True, str(j3))
    v3 = j3.get("version_id")
    t2.join()
    check("坏联合返回 400 且为总数错报 90/95",
          result2.get("status") == 400
          and result2.get("j", {}).get("roster_check", {}).get("reason") == "total_mismatch"
          and result2["j"]["roster_check"]["report_total"] == 95, str(result2)[:300])
    check("坏联合 site04 未写入名册/报送",
          query(db, "SELECT COUNT(*) FROM rosters WHERE site='site04'")[0][0] == 0
          and query(db, "SELECT COUNT(*) FROM reports WHERE site='site04'")[0][0] == 0)
    check("site03 报送已发布新版本且快照含其贡献",
          isinstance(v3, int) and query(db, "SELECT MAX(id) FROM versions")[0][0] == v3)
    _, agg_v3 = parse_agg(download(c, v3))
    check(f"v{v3} 题6-A 含 site03 的 5（累计 site01+site02+site03=20）",
          agg_v3[("6", "A")]["C_count"] == 20, str(agg_v3.get(("6", "A"))))


if __name__ == "__main__":
    test_core_properties()
    test_joint_success()
    test_total_mismatch_joint()
    test_partition_failure_joint()
    test_roster_first_then_report_gate()
    test_report_first_then_roster()
    test_evaluate_and_pages()
    test_interleaved_validation()
    print(f"\n名册测试：通过 {len(PASS)} 项，失败 {len(FAIL)} 项")
    if FAIL:
        print("失败项：")
        for name in FAIL:
            print(" -", name)
        sys.exit(1)
    print("名册功能全部通过。")
