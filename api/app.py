"""Flask REST API: Trigger Apache Hop ETL + query Staging/Business DBs."""
from __future__ import annotations

import hmac
import os
import platform
import subprocess
import sys
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from threading import Lock, Thread
from uuid import UUID

from flask import Flask, jsonify, request
from flask.json.provider import DefaultJSONProvider
from psycopg2 import pool
from psycopg2.extras import RealDictCursor
from werkzeug.exceptions import BadRequest, HTTPException

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from etl.config import load_settings  # noqa: E402

SETTINGS = load_settings()

_biz_pool: pool.ThreadedConnectionPool | None = None
_stg_pool: pool.ThreadedConnectionPool | None = None
_pool_lock = Lock()
_trigger_lock = Lock()
_last_trigger: dict = {"running": False, "last_result": None}


def _get_pool(which: str) -> pool.ThreadedConnectionPool:
    global _biz_pool, _stg_pool
    with _pool_lock:
        if which == "business":
            if _biz_pool is None:
                _biz_pool = pool.ThreadedConnectionPool(1, 8, **SETTINGS.business_db.connect_kwargs())
            return _biz_pool
        if _stg_pool is None:
            _stg_pool = pool.ThreadedConnectionPool(1, 5, **SETTINGS.staging_db.connect_kwargs())
        return _stg_pool


def query_db(which: str, sql_text: str, params: tuple = ()) -> list[dict]:
    p = _get_pool(which)
    conn = p.getconn()
    try:
        conn.set_session(readonly=True)
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(sql_text, params)
            rows = [dict(r) for r in cur.fetchall()]
        p.putconn(conn)
        return rows
    except Exception:
        p.putconn(conn, close=True)
        raise


def one_db(which: str, sql_text: str, params: tuple = ()) -> dict | None:
    rows = query_db(which, sql_text, params)
    return rows[0] if rows else None


def paging() -> tuple[int, int]:
    try:
        limit = int(request.args.get("limit", 50))
    except ValueError:
        limit = 50
    try:
        offset = int(request.args.get("offset", 0))
    except ValueError:
        offset = 0
    return max(1, min(limit, 200)), max(0, offset)


def _hop_run_executable() -> Path:
    hop_home = Path(SETTINGS.hop_home)
    if platform.system() == "Windows":
        return hop_home / "hop-run.bat"
    return hop_home / "hop-run.sh"


def _run_hop_workflow(triggered_by: str) -> dict:
    hop_run = _hop_run_executable()
    workflow_file = ROOT_DIR / "workflows" / "main_etl.hwf"
    cmd = [
        str(hop_run),
        "-j",
        SETTINGS.hop_project_name,
        "-r",
        SETTINGS.hop_run_config,
        "-f",
        str(workflow_file),
        "-p",
        f"TRIGGERED_BY={triggered_by}",
    ]
    if platform.system() != "Windows":
        cmd.extend(["-p", f"HOP_STEP_RUNNER={ROOT_DIR / 'scripts' / 'hop_step.sh'}"])
    proc = subprocess.run(
        cmd,
        cwd=str(ROOT_DIR),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=600,
    )
    tail = "\n".join((proc.stdout or "").splitlines()[-25:])
    return {
        "returncode": proc.returncode,
        "status": "success" if proc.returncode == 0 else "failed",
        "output_tail": tail,
    }


class JSONProvider(DefaultJSONProvider):
    @staticmethod
    def default(o):
        if isinstance(o, (datetime, date)):
            return o.isoformat()
        if isinstance(o, Decimal):
            return float(o)
        if isinstance(o, UUID):
            return str(o)
        return DefaultJSONProvider.default(o)


app = Flask(__name__)
app.json = JSONProvider(app)


@app.before_request
def _auth():
    if request.method == "OPTIONS":
        return ("", 204)
    if SETTINGS.api_key and request.path.startswith("/api/"):
        supplied = request.headers.get("X-API-Key", "")
        if not hmac.compare_digest(supplied.encode("utf-8"), SETTINGS.api_key.encode("utf-8")):
            return jsonify({"error": "unauthorized", "hint": "Send valid X-API-Key header"}), 401
    return None


@app.get("/")
def index():
    return jsonify(
        {
            "service": "luneva-etl-api",
            "endpoints": [
                "GET /health",
                "POST /api/v1/etl/trigger",
                "GET /api/v1/etl/trigger/status",
                "GET /api/v1/summary",
                "GET /api/v1/luneva-16",
                "GET /api/v1/luneva-16/<data_code>",
                "GET /api/v1/luneva-18",
                "GET /api/v1/luneva-18/<data_code>",
                "GET /api/v1/etl/runs",
                "GET /api/v1/etl/deltas",
                "GET /api/v1/etl/rejects",
                "GET /api/v1/etl/schema-drift",
            ],
        }
    )


@app.get("/health")
def health():
    try:
        one_db("staging", "SELECT 1 AS ok")
        one_db("business", "SELECT 1 AS ok")
        return jsonify({"status": "ok", "staging_db": "up", "business_db": "up"})
    except Exception as exc:
        return jsonify({"status": "error", "detail": str(exc)}), 503


@app.post("/api/v1/etl/trigger")
def trigger_etl():
    body = request.get_json(silent=True) or {}
    wait = bool(body.get("wait", False))
    triggered_by = str(body.get("triggered_by", "api")).strip() or "api"

    if not _trigger_lock.acquire(blocking=False):
        return jsonify({"status": "busy", "message": "An ETL run is already in progress"}), 409

    if wait:
        try:
            _last_trigger["running"] = True
            res = _run_hop_workflow(triggered_by)
            _last_trigger["last_result"] = res
            code = 200 if res["returncode"] == 0 else 500
            return jsonify(res), code
        finally:
            _last_trigger["running"] = False
            _trigger_lock.release()

    def _bg():
        try:
            _last_trigger["running"] = True
            _last_trigger["last_result"] = _run_hop_workflow(triggered_by)
        finally:
            _last_trigger["running"] = False
            _trigger_lock.release()

    Thread(target=_bg, daemon=True).start()
    return jsonify({"status": "accepted", "message": "Apache Hop main_etl.hwf started"}), 202


@app.get("/api/v1/etl/trigger/status")
def trigger_status():
    return jsonify(_last_trigger)


@app.get("/api/v1/summary")
def summary():
    biz_counts = one_db(
        "business",
        """
        SELECT
            (SELECT count(*) FROM public.luneva_16_orders) AS luneva_16_orders,
            (SELECT count(*) FROM public.luneva_18_orders) AS luneva_18_orders
        """,
    )
    stg_counts = one_db(
        "staging",
        """
        SELECT
            (SELECT count(*) FROM public.stg_luneva_16) AS stg_luneva_16,
            (SELECT count(*) FROM public.stg_luneva_18) AS stg_luneva_18,
            (SELECT count(*) FROM public.stg_schema_drift) AS schema_drift_events
        """,
    )
    last_run = one_db(
        "business",
        "SELECT * FROM public.etl_run_log ORDER BY run_id DESC LIMIT 1",
    )
    return jsonify({"business": biz_counts, "staging": stg_counts, "last_run": last_run})


def _list_orders(table: str, has_classification: bool):
    where, params = [], []
    q = request.args.get("q", "").strip()
    if q:
        where.append("(data_code ILIKE %s OR customer_name ILIKE %s OR phone_number ILIKE %s)")
        params.extend([f"%{q}%"] * 3)
    if sheet := request.args.get("sheet", "").strip():
        where.append("source_sheet = %s")
        params.append(sheet)
    if prod := request.args.get("product_name", "").strip():
        where.append("product_name ILIKE %s")
        params.append(f"%{prod}%")
    if staff := request.args.get("ads_staff_name", "").strip():
        where.append("ads_staff_name ILIKE %s")
        params.append(f"%{staff}%")
    if has_classification and (cls := request.args.get("classification", "").strip()):
        where.append("classification ILIKE %s")
        params.append(f"%{cls}%")

    clause = (" WHERE " + " AND ".join(where)) if where else ""
    limit, offset = paging()
    rows = query_db(
        "business",
        f"SELECT * FROM public.{table}{clause} ORDER BY id DESC LIMIT %s OFFSET %s",
        (*params, limit, offset),
    )
    total = one_db("business", f"SELECT count(*) AS count FROM public.{table}{clause}", tuple(params))
    return jsonify(
        {
            "data": rows,
            "meta": {"limit": limit, "offset": offset, "count": len(rows), "total": int(total["count"])},
        }
    )


@app.get("/api/v1/luneva-16")
def list_luneva_16():
    return _list_orders("luneva_16_orders", False)


@app.get("/api/v1/luneva-16/<data_code>")
def get_luneva_16(data_code: str):
    row = one_db("business", "SELECT * FROM public.luneva_16_orders WHERE data_code = %s", (data_code,))
    if not row:
        return jsonify({"error": "not_found", "data_code": data_code}), 404
    return jsonify(row)


@app.get("/api/v1/luneva-18")
def list_luneva_18():
    return _list_orders("luneva_18_orders", True)


@app.get("/api/v1/luneva-18/<data_code>")
def get_luneva_18(data_code: str):
    row = one_db("business", "SELECT * FROM public.luneva_18_orders WHERE data_code = %s", (data_code,))
    if not row:
        return jsonify({"error": "not_found", "data_code": data_code}), 404
    return jsonify(row)


@app.get("/api/v1/etl/runs")
def list_runs():
    limit, offset = paging()
    rows = query_db("business", "SELECT * FROM public.etl_run_log ORDER BY run_id DESC LIMIT %s OFFSET %s", (limit, offset))
    return jsonify({"data": rows})


@app.get("/api/v1/etl/deltas")
def list_deltas():
    limit, offset = paging()
    where, params = [], []
    if bid := request.args.get("batch_id", "").strip():
        try:
            UUID(bid)
        except ValueError:
            raise BadRequest("batch_id must be a UUID") from None
        where.append("batch_id = %s::uuid")
        params.append(bid)
    clause = (" WHERE " + " AND ".join(where)) if where else ""
    rows = query_db(
        "business",
        f"SELECT * FROM public.etl_delta_log{clause} ORDER BY delta_id DESC LIMIT %s OFFSET %s",
        (*params, limit, offset),
    )
    return jsonify({"data": rows})


@app.get("/api/v1/etl/rejects")
def list_rejects():
    limit, offset = paging()
    rows = query_db("business", "SELECT * FROM public.etl_rejects ORDER BY reject_id DESC LIMIT %s OFFSET %s", (limit, offset))
    return jsonify({"data": rows})


@app.get("/api/v1/etl/schema-drift")
def list_drift():
    limit, offset = paging()
    rows = query_db("business", "SELECT * FROM public.etl_schema_drift ORDER BY drift_id DESC LIMIT %s OFFSET %s", (limit, offset))
    return jsonify({"data": rows})


@app.errorhandler(HTTPException)
def handle_http_err(err: HTTPException):
    return jsonify({"error": err.name, "message": err.description}), err.code


if __name__ == "__main__":
    app.run(host=SETTINGS.api_host, port=SETTINGS.api_port, debug=False)
