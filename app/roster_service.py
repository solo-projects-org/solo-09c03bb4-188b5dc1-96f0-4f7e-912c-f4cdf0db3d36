"""名册的 SQLite 读写辅助（调用方负责事务边界与锁）。"""
import json

from . import roster_core as rc
from .logic import now_iso


def save_roster(conn, site, paper_type, roster, source, filename=None):
    """在写事务内插入名册及类别，并把 effective_rosters 指向新名册（整表替换）。

    返回新 roster_id。
    """
    cur = conn.execute(
        "INSERT INTO rosters (site, paper_type, created_at, source, filename,"
        " elective_json, payload_json) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (
            site,
            paper_type,
            now_iso(),
            source,
            filename,
            json.dumps(roster["elective_questions"], ensure_ascii=False),
            json.dumps(roster, ensure_ascii=False),
        ),
    )
    roster_id = cur.lastrowid
    conn.executemany(
        "INSERT INTO roster_categories (roster_id, category, attendance,"
        " questions_json) VALUES (?, ?, ?, ?)",
        [
            (
                roster_id,
                c["category"],
                int(c["attendance"]),
                json.dumps(c["questions"], ensure_ascii=False),
            )
            for c in roster["categories"]
        ],
    )
    conn.execute(
        "INSERT INTO effective_rosters (site, paper_type, roster_id)"
        " VALUES (?, ?, ?) ON CONFLICT(site, paper_type) DO UPDATE SET"
        " roster_id = excluded.roster_id",
        (site, paper_type, roster_id),
    )
    return roster_id


def get_effective_roster(conn, site, paper_type):
    """读取当前生效名册（含类别）；未配置返回 None。"""
    row = conn.execute(
        "SELECT r.id, r.site, r.paper_type, r.created_at, r.source, r.filename,"
        " r.elective_json, r.payload_json"
        " FROM effective_rosters er JOIN rosters r ON r.id = er.roster_id"
        " WHERE er.site = ? AND er.paper_type = ?",
        (site, paper_type),
    ).fetchone()
    if row is None:
        return None
    cats = [
        {
            "category": c["category"],
            "attendance": c["attendance"],
            "questions": json.loads(c["questions_json"]),
        }
        for c in conn.execute(
            "SELECT category, attendance, questions_json FROM roster_categories"
            " WHERE roster_id = ? ORDER BY id",
            (row["id"],),
        )
    ]
    return {
        "roster_id": row["id"],
        "site": row["site"],
        "paper_type": row["paper_type"],
        "created_at": row["created_at"],
        "source": row["source"],
        "filename": row["filename"],
        "elective_questions": json.loads(row["elective_json"]),
        "categories": cats,
    }


def get_effective_report_id(conn, site, paper_type):
    row = conn.execute(
        "SELECT report_id FROM effective_reports WHERE site = ? AND paper_type = ?",
        (site, paper_type),
    ).fetchone()
    return row["report_id"] if row else None


def get_effective_report_rows(conn, site, paper_type):
    """当前生效报送的全部选项行（未配置报送返回 []）。"""
    return [
        {"paper_qno": r["paper_qno"], "paper_option": r["paper_option"],
         "count": r["count"]}
        for r in conn.execute(
            "SELECT rr.paper_qno, rr.paper_option, rr.count"
            " FROM effective_reports er"
            " JOIN report_rows rr ON rr.report_id = er.report_id"
            " WHERE er.site = ? AND er.paper_type = ?",
            (site, paper_type),
        )
    ]


def list_effective_rosters(conn):
    return [
        {
            "site": r["site"],
            "paper_type": r["paper_type"],
            "roster_id": r["roster_id"],
            "created_at": r["created_at"],
            "source": r["source"],
            "elective_count": len(json.loads(r["elective_json"])),
            "category_count": r["category_count"],
        }
        for r in conn.execute(
            "SELECT er.site AS site, er.paper_type AS paper_type, r.id AS roster_id,"
            " r.created_at AS created_at, r.source AS source, r.elective_json"
            " AS elective_json,"
            " (SELECT COUNT(*) FROM roster_categories rc WHERE rc.roster_id = r.id)"
            " AS category_count"
            " FROM effective_rosters er JOIN rosters r ON r.id = er.roster_id"
            " ORDER BY er.paper_type, er.site"
        )
    ]


def insert_check(conn, site, paper_type, roster_id, report_id, mode, check):
    """记录一次通过的核对（与业务写入同一事务）。"""
    cur = conn.execute(
        "INSERT INTO roster_checks (site, paper_type, roster_id, report_id, mode,"
        " ok, result_json, created_at) VALUES (?, ?, ?, ?, ?, 1, ?, ?)",
        (
            site,
            paper_type,
            roster_id,
            report_id,
            mode,
            json.dumps(rc.compact_check(check), ensure_ascii=False),
            now_iso(),
        ),
    )
    return cur.lastrowid
