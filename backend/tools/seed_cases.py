"""Create isolated cases using the regular employee APIs and a separate event importer."""

import json
import os
import sys
from contextlib import closing
from http.client import HTTPConnection
from pathlib import Path
from urllib.parse import urlsplit

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.platform import receipts_v8, store
from app.platform.portal_v3 import digest
from tools.apply_receipts import apply_stages

CASES = {
    "completed": (
        "BASIS-2250",
        50,
        "CRM-001",
        (
            "accepted",
            "issued",
            "progress",
            "four",
            "five",
            "assessment",
            "approval",
            "partial",
            "paid",
        ),
    ),
    "issued": ("BASIS-2200", 100, "CRM-002", ("accepted", "issued")),
    "pending": ("BASIS-2250", 100, "CRM-001", ()),
    "documents": ("BASIS-2300", 50, "CRM-002", ("supplement1", "supplement2")),
    "price": ("BASIS-2200", 50, "CRM-001", ("changed",)),
    "proposal": ("BASIS-2250", 50, None, ()),
}


def request_id(case, action):
    return f"v8-initial-{case}-{action}"


def create_case(post, case, workspace):
    basis_id, tons, customer, stages = CASES[case]
    basis = next(x for x in workspace["bases"] if x["basis_id"] == basis_id)
    scope = {
        "planned_tons": 100,
        "region": basis["product"]["regions"][0],
        "sale_period": basis["product"]["sale_periods"][0],
    }
    rows = []
    for quantity in (50, 100):
        line = {"basis_id": basis_id, "insured_tons": quantity}
        q = post("/quotes", {**scope, **line, "request_id": request_id(case, f"quote-{quantity}")})
        if q["status"] != "quoted" or not q.get("quote_id"):
            raise ValueError("样本所需档位没有正式回价，停止准备")
        rows.append({**line, "quote_id": q["quote_id"]})
        if tons == quantity:
            selected = q
    plan = post(
        "/proposals",
        {
            "request_id": request_id(case, "save"),
            "quote_id": selected["quote_id"],
            "selected": {
                **scope,
                "insured_tons": tons,
                "basis_id": basis_id,
                **{k: selected[k] for k in ("product_version", "terms_version", "guarantee_price")},
            },
            "comparison": {
                **scope,
                "settlement_price": 2100,
                "local_price": 2100,
                "selected_basis_id": basis_id,
                "rows": rows,
            },
        },
    )
    plan_id = plan["proposal_id"]
    path = f"/proposals/{plan_id}/{plan['version']}"
    summary = {"proposal_id": plan_id, "version": plan["version"]}
    if customer:
        post(path + "/intent", {"customer_ref": customer, "request_id": request_id(case, "intent")})
        handoff = post(path + "/handoff", {"request_id": request_id(case, "handoff")})
        key = handoff["handoff_id"]
        summary["handoff_id"] = key
        if stages:
            results = apply_stages(key, stages, proposal_id=plan_id)
            if not all(x["accepted"] for x in results):
                raise ValueError(f"回执未获接收，请核对流水 {key}")
    return summary


def seed(call):
    session = call(
        "POST",
        "/session",
        {"username": os.environ["V8_USERNAME"], "password": os.environ["V8_PASSWORD"]},
    )
    token = session["token"]
    try:
        with closing(store.connect()) as conn:
            matched = conn.execute(
                "SELECT persona FROM v3_sessions WHERE token_hash=?", (digest(token),)
            ).fetchone()
        if not matched or matched["persona"] != "EMP-001" or session["user"]["id"] != "EMP-001":
            raise ValueError("本次会话与指定开发库或初始员工不匹配")
        workspace = call("GET", "/workspace", None, token)
        if workspace["project_id"] != "PRJ-001":
            raise ValueError("初始业务项目不匹配")

        def post(path, body):
            return call("POST", path, body, token)

        return {name: create_case(post, name, workspace) for name in CASES}
    finally:
        call("DELETE", "/session", None, token)


def main():
    receipts_v8.require_isolation(seed=True)
    url = urlsplit(os.environ["V8_API_URL"])
    if not (
        url.scheme == "http"
        and url.hostname == "127.0.0.1"
        and url.port
        and url.path in ("", "/")
        and not url.username
        and not url.query
        and not url.fragment
    ):
        raise ValueError("仅允许使用隔离实例的本地 API 根地址")

    def call(method, path, data=None, token=None):
        with closing(HTTPConnection(url.hostname, url.port, timeout=20)) as client:
            headers = {"Content-Type": "application/json"}
            if token:
                headers["Authorization"] = "Bearer " + token
            body = json.dumps(data) if data is not None else None
            client.request(method, "/api/v3" + path, body, headers)
            response = client.getresponse()
            if response.status not in (200, 204):
                raise RuntimeError(
                    f"{method} {path} 返回 {response.status}，请核对初始授权、目录和渠道"
                )
            return json.loads(response.read()) if response.status == 200 else None

    print(json.dumps(seed(call), ensure_ascii=False))


if __name__ == "__main__":
    main()
