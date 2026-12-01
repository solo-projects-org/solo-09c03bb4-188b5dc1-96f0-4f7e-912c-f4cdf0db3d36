"""HTTP 路由：页面 + JSON API。"""
import csv
import io
import json

from flask import (
    Blueprint, Response, abort, current_app, jsonify, render_template, request,
)

from . import logic, roster_core as rc, roster_service
from .db import get_db

bp = Blueprint("main", __name__)


def _paper_lock(paper_type):
    return current_app.extensions["paper_locks"].get(paper_type)


def _csv_rows(csv_text):
    return list(csv.reader(io.StringIO(csv_text)))


def _roster_check_delay():
    return float(current_app.config.get("ROSTER_CHECK_DELAY_SECONDS", 0) or 0)


def _read_roster_input(allow_file_fallback=True):
    """从请求中解析名册输入。

    支持：application/json（名册对象本身）；multipart 表单字段 ``roster``
    （JSON 字符串）；multipart 名册 CSV 文件（字段 ``roster_file`` /
    ``roster_csv``，或 allow_file_fallback 时的 ``file``）。
    返回 (roster, filename, source)。
    """
    ctype = (request.content_type or "").lower()
    if "application/json" in ctype:
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            raise logic.ValidationError(["请求体不是有效的 JSON 名册对象"])
        return rc.normalize_roster(data), None, "json"

    form_site = (request.form.get("site") or "").strip()
    form_pt = (request.form.get("paper_type") or "").strip()
    raw = request.form.get("roster") or request.form.get("roster_json")
    if raw:
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            raise logic.ValidationError(["表单字段 roster 不是合法 JSON"])
        if not isinstance(data, dict):
            raise logic.ValidationError(["roster 字段必须是 JSON 名册对象"])
        if form_site and not data.get("site"):
            data["site"] = form_site
        if form_pt and not data.get("paper_type"):
            data["paper_type"] = form_pt
        return rc.normalize_roster(data), None, "form_json"

    f = request.files.get("roster_file") or request.files.get("roster_csv")
    if f is None and allow_file_fallback:
        f = request.files.get("file")
    if f is not None and f.filename:
        roster = rc.parse_roster_csv(
            f, site_hint=form_site, paper_type_hint=form_pt
        )
        return roster, f.filename, "csv"

    raise logic.ValidationError(
        ["缺少名册内容：请提交 JSON 名册、roster JSON 字段或名册 CSV 文件"]
    )


def _roster_error_response(exc, status=400):
    check = getattr(exc, "check", None)
    payload = {"ok": False, "errors": exc.errors}
    if check is not None:
        payload["roster_check"] = check
    return jsonify(payload), status


# ------------------------------------------------------------------ 页面

@bp.get("/")
def index():
    conn = get_db()
    version = conn.execute(
        "SELECT * FROM versions ORDER BY id DESC LIMIT 1"
    ).fetchone()
    states = conn.execute(
        "SELECT * FROM paper_state ORDER BY paper_type"
    ).fetchall()
    rosters = roster_service.list_effective_rosters(conn)
    rows = _csv_rows(version["csv_text"]) if version else None
    warnings = json.loads(version["warnings_json"]) if version else []
    return render_template(
        "index.html", version=version, rows=rows, warnings=warnings, states=states,
        rosters=rosters,
    )


@bp.get("/upload/mapping")
def upload_mapping_page():
    return render_template("upload_mapping.html")


@bp.get("/upload/report")
def upload_report_page():
    return render_template("upload_report.html")


@bp.get("/roster")
def roster_page():
    return render_template("roster.html")


@bp.get("/versions")
def versions():
    conn = get_db()
    items = []
    for v in conn.execute(
        "SELECT id, created_at, trigger_type, trigger_detail, warnings_json"
        " FROM versions ORDER BY id DESC"
    ):
        items.append(
            {
                "id": v["id"],
                "created_at": v["created_at"],
                "trigger_type": v["trigger_type"],
                "trigger_detail": json.loads(v["trigger_detail"]),
                "warnings": json.loads(v["warnings_json"]),
            }
        )
    return render_template("versions.html", versions=items)


@bp.get("/versions/<int:vid>")
def version_detail(vid):
    conn = get_db()
    v = conn.execute("SELECT * FROM versions WHERE id = ?", (vid,)).fetchone()
    if v is None:
        abort(404)
    return render_template(
        "version_detail.html",
        version=v,
        rows=_csv_rows(v["csv_text"]),
        meta=json.loads(v["meta_json"]),
        trigger=json.loads(v["trigger_detail"]),
        warnings=json.loads(v["warnings_json"]),
    )


@bp.get("/versions/<int:vid>/download")
def version_download(vid):
    """按版号下载当时的汇总 CSV：直接取快照，不重算。"""
    conn = get_db()
    v = conn.execute("SELECT csv_text FROM versions WHERE id = ?", (vid,)).fetchone()
    if v is None:
        abort(404)
    return Response(
        v["csv_text"],
        mimetype="text/csv",
        headers={
            "Content-Disposition": f"attachment; filename=aggregate_v{vid}.csv"
        },
    )


# ------------------------------------------------------------------ JSON API

@bp.get("/api/versions/<int:vid>")
def api_version(vid):
    conn = get_db()
    v = conn.execute("SELECT * FROM versions WHERE id = ?", (vid,)).fetchone()
    if v is None:
        abort(404)
    return jsonify(
        id=v["id"],
        created_at=v["created_at"],
        trigger_type=v["trigger_type"],
        trigger_detail=json.loads(v["trigger_detail"]),
        csv_text=v["csv_text"],
        meta=json.loads(v["meta_json"]),
        warnings=json.loads(v["warnings_json"]),
    )


@bp.post("/api/mappings")
def api_upload_mapping():
    """上传/更换某卷型的对照表 CSV，成功后重算该卷型并发布新版本。"""
    paper_type = (request.form.get("paper_type") or "").strip()
    f = request.files.get("file")
    if not paper_type:
        return jsonify(ok=False, errors=["缺少卷型 paper_type"]), 400
    if f is None or not f.filename:
        return jsonify(ok=False, errors=["缺少对照表文件 file"]), 400
    try:
        rows = logic.parse_mapping_csv(f)
    except logic.ValidationError as e:
        return jsonify(ok=False, errors=e.errors), 400

    with _paper_lock(paper_type):  # 只阻塞本卷型
        conn = get_db()
        conn.execute("BEGIN IMMEDIATE")
        try:
            mvid = logic.replace_mapping(conn, paper_type, rows, f.filename)
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        # 重算在写事务之外进行：其他卷型的报送/发布不必等待。
        delay = current_app.config["MAPPING_RECOMPUTE_DELAY_SECONDS"]
        mvid2, contrib, warnings = logic.compute_contribution(
            conn, paper_type, delay=delay
        )
        conn.execute("BEGIN IMMEDIATE")
        try:
            vid = logic.store_state_and_publish(
                conn, paper_type, mvid2, contrib, warnings,
                "mapping",
                {
                    "paper_type": paper_type,
                    "mapping_version_id": mvid,
                    "filename": f.filename,
                },
            )
            conn.commit()
        except Exception:
            conn.rollback()
            raise
    return jsonify(
        ok=True, mapping_version_id=mvid, version_id=vid, warnings=warnings
    )


@bp.post("/api/reports")
def api_upload_report():
    """考点报送某卷型各题各选项人数 CSV；整表替换；成功即发布新版本。

    若该考点+卷型已配置生效名册，则在同一写事务内按「本次生效时的现行名册」
    做总数与合资格分配核对；不通过则整笔退回（报送、名册、汇总均不变）。
    """
    site = (request.form.get("site") or "").strip()
    paper_type = (request.form.get("paper_type") or "").strip()
    f = request.files.get("file")
    errors = []
    if not site:
        errors.append("缺少考点 site")
    if not paper_type:
        errors.append("缺少卷型 paper_type")
    if f is None or not f.filename:
        errors.append("缺少报送文件 file")
    if errors:
        return jsonify(ok=False, errors=errors), 400
    try:
        rows = logic.parse_report_csv(f)
    except logic.ValidationError as e:
        return jsonify(ok=False, errors=e.errors), 400

    roster_check = None
    with _paper_lock(paper_type):
        conn = get_db()
        conn.execute("BEGIN IMMEDIATE")
        try:
            rid, _mvid = logic.submit_report(conn, site, paper_type, rows, f.filename)
            # 名册闸门：用新报送行（本次提交）核对当前生效名册（另一份现行数据）。
            roster = roster_service.get_effective_roster(conn, site, paper_type)
            if roster is not None:
                roster_check = rc.evaluate_roster(
                    roster, rc.question_totals(rows)
                )
                if not roster_check["ok"]:
                    raise rc.RosterCheckError(roster_check)
                roster_service.insert_check(
                    conn, site, paper_type, roster["roster_id"], rid,
                    "report_only", roster_check,
                )
            conn.commit()
        except rc.RosterCheckError as e:
            conn.rollback()  # 名册核对不过：报送整笔退回，旧报送/名册/汇总保留
            return _roster_error_response(e)
        except logic.ValidationError as e:
            conn.rollback()  # 整笔退回：不改对照、不改统计、不发布版本
            return jsonify(ok=False, errors=e.errors), 400
        except Exception:
            conn.rollback()
            raise
        _mvid, contrib, warnings = logic.compute_contribution(conn, paper_type)
        conn.execute("BEGIN IMMEDIATE")
        try:
            detail = {
                "site": site,
                "paper_type": paper_type,
                "report_id": rid,
                "filename": f.filename,
            }
            if roster_check is not None:
                detail["roster_check"] = rc.compact_check(roster_check)
            vid = logic.store_state_and_publish(
                conn, paper_type, _mvid, contrib, warnings,
                "submission", detail,
            )
            conn.commit()
        except Exception:
            conn.rollback()
            raise
    return jsonify(
        ok=True, report_id=rid, version_id=vid, warnings=warnings,
        roster_check=rc.compact_check(roster_check) if roster_check else None,
    )


# ------------------------------------------------------------------ 名册 API

@bp.get("/api/rosters/current")
def api_roster_current():
    """查询某考点+卷型的当前生效名册，并用当前生效报送实时核对。"""
    site = (request.args.get("site") or "").strip()
    paper_type = (request.args.get("paper_type") or "").strip()
    if not site or not paper_type:
        return jsonify(ok=False, errors=["缺少查询参数 site / paper_type"]), 400
    conn = get_db()
    roster = roster_service.get_effective_roster(conn, site, paper_type)
    if roster is None:
        return jsonify(
            ok=True, exists=False, site=site, paper_type=paper_type,
            roster=None, report_present=False, report_id=None, check=None,
        )
    report_id = roster_service.get_effective_report_id(conn, site, paper_type)
    report_rows = roster_service.get_effective_report_rows(conn, site, paper_type)
    check = None
    if report_rows:
        check = rc.evaluate_roster(roster, rc.question_totals(report_rows))
    return jsonify(
        ok=True, exists=True, roster=roster,
        report_present=bool(report_rows), report_id=report_id, check=check,
    )


@bp.post("/api/rosters/evaluate")
def api_roster_evaluate():
    """试算核对（不写入）：名册 + 上传的报送 CSV，或 + 当前生效报送。"""
    try:
        roster, _filename, _source = _read_roster_input(allow_file_fallback=True)
    except logic.ValidationError as e:
        return jsonify(ok=False, errors=e.errors), 400
    site, paper_type = roster["site"], roster["paper_type"]
    conn = get_db()
    f = request.files.get("file")
    report_source = "none"
    if f is not None and f.filename:
        try:
            report_rows = logic.parse_report_csv(f)
        except logic.ValidationError as e:
            return jsonify(ok=False, errors=e.errors), 400
        qcounts = rc.question_totals(report_rows)
        report_source = "uploaded_file"
    else:
        use_current = False
        if "application/json" in (request.content_type or "").lower():
            data = request.get_json(silent=True) or {}
            use_current = bool(data.get("use_current_report"))
        else:
            use_current = (request.form.get("use_current_report") or "").lower() in (
                "1", "true", "on", "yes",
            )
        if use_current:
            report_rows = roster_service.get_effective_report_rows(
                conn, site, paper_type
            )
            if not report_rows:
                return jsonify(
                    ok=False,
                    errors=[f"考点 {site} 卷型 {paper_type} 尚无生效报送，"
                            "请上传报送 CSV 后再试算"],
                ), 400
            qcounts = rc.question_totals(report_rows)
            report_source = "current_effective"
        else:
            qcounts = {}
    check = rc.evaluate_roster(roster, qcounts)
    return jsonify(
        ok=check["ok"], report_source=report_source,
        roster=roster, check=check, errors=check["errors"],
    )


@bp.post("/api/rosters")
def api_save_roster():
    """单独录入/更换名册。

    若该考点+卷型已有现行报送，按「本次生效时另一份现行数据」核对；
    核对不通过整笔退回、保留旧名册。尚无报送时先存名册（不发布汇总版本）。
    """
    try:
        roster, filename, source = _read_roster_input(allow_file_fallback=True)
    except logic.ValidationError as e:
        return jsonify(ok=False, errors=e.errors), 400
    site, paper_type = roster["site"], roster["paper_type"]
    delay = _roster_check_delay()
    conn = get_db()

    # 校验阶段在卷型锁/写事务之外：核对（含演示延时）不阻塞其他考点报送。
    pre_rows = roster_service.get_effective_report_rows(conn, site, paper_type)
    pre_check = None
    if pre_rows:
        pre_check = rc.evaluate_roster(
            roster, rc.question_totals(pre_rows), delay=delay
        )
        if not pre_check["ok"]:
            return _roster_error_response(rc.RosterCheckError(pre_check))

    with _paper_lock(paper_type):
        conn.execute("BEGIN IMMEDIATE")
        try:
            current_rows = roster_service.get_effective_report_rows(
                conn, site, paper_type
            )
            check = None
            current_report_id = None
            if current_rows:
                # 提交时刻的权威复核：锁住后重读现行报送，避免校验-写入间隙的并发变化。
                check = rc.evaluate_roster(roster, rc.question_totals(current_rows))
                if not check["ok"]:
                    raise rc.RosterCheckError(check)
                current_report_id = roster_service.get_effective_report_id(
                    conn, site, paper_type
                )
            roster_id = roster_service.save_roster(
                conn, site, paper_type, roster, source=source, filename=filename
            )
            roster_service.insert_check(
                conn, site, paper_type, roster_id, current_report_id,
                "roster_only",
                check if check is not None else {"ok": True, "reason": "no_report",
                                                 "roster_total": sum(
                                                     c["attendance"]
                                                     for c in roster["categories"]),
                                                 "report_total": None,
                                                 "question_counts": {},
                                                 "question_eligible": {},
                                                 "violations": [],
                                                 "allocation": None, "errors": []},
            )
            conn.commit()
        except rc.RosterCheckError as e:
            conn.rollback()
            return _roster_error_response(e)
        except Exception:
            conn.rollback()
            raise
    return jsonify(
        ok=True, roster_id=roster_id, roster=roster,
        check=rc.compact_check(check) if check is not None else None,
        message="名册已生效" + ("，并与当前生效报送核对通过" if check is not None
                             else "（当前尚无报送，可稍后在考点报送中校验）"),
    )


@bp.post("/api/joint-submissions")
def api_joint_submission():
    """名册 + 报送一并提交：两者互相核对通过后，在同一事务内一起生效，
    随后重算并发布一个新版汇总。任一校验/写入失败则全部保留原状。"""
    try:
        roster, roster_filename, _rsrc = _read_roster_input(
            allow_file_fallback=False
        )
        f = request.files.get("file")
        if f is None or not f.filename:
            return jsonify(ok=False, errors=["缺少报送 CSV 文件 file"]), 400
        report_rows = logic.parse_report_csv(f)
    except logic.ValidationError as e:
        return jsonify(ok=False, errors=e.errors), 400
    site, paper_type = roster["site"], roster["paper_type"]
    delay = _roster_check_delay()
    conn = get_db()

    # 外层预校验（不持锁）：对照表覆盖 + 名册/报送核对，失败直接退回、不写任何数据。
    try:
        logic.validate_report_mapping(conn, paper_type, report_rows)
    except logic.ValidationError as e:
        return jsonify(ok=False, errors=e.errors), 400
    pre_check = rc.evaluate_roster(
        roster, rc.question_totals(report_rows), delay=delay
    )
    if not pre_check["ok"]:
        return _roster_error_response(rc.RosterCheckError(pre_check))

    roster_id = report_id = None
    check = None
    with _paper_lock(paper_type):
        conn.execute("BEGIN IMMEDIATE")
        try:
            # 锁内权威复核（对照可能在预校验后被更换）。
            logic.validate_report_mapping(conn, paper_type, report_rows)
            check = rc.evaluate_roster(roster, rc.question_totals(report_rows))
            if not check["ok"]:
                raise rc.RosterCheckError(check)
            roster_id = roster_service.save_roster(
                conn, site, paper_type, roster, source="joint",
                filename=roster_filename,
            )
            report_id = logic.insert_report(
                conn, site, paper_type, report_rows, f.filename
            )
            roster_service.insert_check(
                conn, site, paper_type, roster_id, report_id, "joint", check
            )
            conn.commit()
        except rc.RosterCheckError as e:
            conn.rollback()
            return _roster_error_response(e)
        except logic.ValidationError as e:
            conn.rollback()
            return jsonify(ok=False, errors=e.errors), 400
        except Exception:
            conn.rollback()
            raise

        _mvid, contrib, warnings = logic.compute_contribution(conn, paper_type)
        conn.execute("BEGIN IMMEDIATE")
        try:
            vid = logic.store_state_and_publish(
                conn, paper_type, _mvid, contrib, warnings,
                "joint_submission",
                {
                    "site": site,
                    "paper_type": paper_type,
                    "roster_id": roster_id,
                    "report_id": report_id,
                    "roster_filename": roster_filename,
                    "report_filename": f.filename,
                    "roster_check": rc.compact_check(check),
                },
            )
            conn.commit()
        except Exception:
            conn.rollback()
            raise
    return jsonify(
        ok=True, roster_id=roster_id, report_id=report_id, version_id=vid,
        warnings=warnings, roster_check=rc.compact_check(check),
    )
