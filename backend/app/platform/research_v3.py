"""Project-scoped historical five-session price experiments."""

import json
import math
from contextlib import closing
from datetime import date, datetime, timedelta, timezone, UTC
from functools import cache, partial
from statistics import fmean, pstdev
from typing import Literal
from uuid import uuid4

from fastapi import HTTPException
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, field_validator, model_validator

from app.platform import research, store

DATES = [f"2026-10-{d}" for d in range(19, 24)]
# Canonical hashes of the verified offline extracts, including the trading
# calendar and the parent parquet file's SHA-256. A release must pin both.
MARKET_HASHES = {
    "C2611": "0670230d54e9018596564702d07749748343464b0a7529dd7cdba3acc692361f",
    "C2701": "fc52e64f40eeaab8b8bc3a75f15de78d2942190ff710d90e48fc9fdca6001d5f",
}
MODELS = {"ridge": "标准化岭回归", "knn": "相似窗口近邻"}
FACTORS = {"level": "当日价格", "change": "窗口涨跌额", "gap": "价格减均线", "risk": "日变动标准差"}
WARNING = "UQER 离线日行情，假设交易日 18:00 已可得，原始发布时间未核实。仅作历史研究，不能替代报价或期望赔款。"
REPLAY_WARNING = "历史日行情假设交易日 18 时可得，原始发布时间未核实。仅供回放。"


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, allow_inf_nan=False)


class Sample(Input):
    ticker: Literal["C2701", "C2611"] = "C2701"
    price_field: Literal["settlePrice", "closePrice"] = "settlePrice"
    start_date: date = date(2026, 1, 19)
    cutoff: date = date(2026, 10, 16)

    @field_validator("start_date", "cutoff", mode="before")
    @classmethod
    def calendar_date(cls, value):
        if isinstance(value, date):
            return value
        if not isinstance(value, str) or date.fromisoformat(value).isoformat() != value:
            raise ValueError("日期须为 YYYY-MM-DD")
        return value


class Settings(Input):
    model_id: Literal["ridge", "knn"] = "ridge"
    factors: list[Literal["level", "change", "gap", "risk"]] = Field(
        default=["level", "change", "gap"], min_length=1, max_length=4
    )
    window: int = Field(default=5, ge=2, le=30, strict=True)
    alpha: float | None = Field(default=None, ge=0.001, le=1000, strict=True)
    neighbors: int | None = Field(default=None, ge=1, le=20, strict=True)
    folds: int = Field(default=8, ge=3, le=16, strict=True)

    @model_validator(mode="after")
    def validate_model(self):
        if any(getattr(self, key) is None for key in self.model_fields_set):
            raise ValueError("已指定的参数不可为空")
        if len(set(self.factors)) != len(self.factors):
            raise ValueError("请勿重复选择因子")
        if self.model_id == "ridge":
            if self.neighbors is not None:
                raise ValueError("岭回归不使用近邻数")
            if self.alpha is None:
                self.alpha = 1
        else:
            if self.alpha is not None:
                raise ValueError("近邻算法不使用正则强度")
            if self.neighbors is None:
                self.neighbors = 8
        return self


class Run(Input):
    dataset_id: str = Field(min_length=1, max_length=80)
    settings: Settings


class Report(Input):
    name: str = Field(min_length=1, max_length=80)
    conclusion: str = Field(min_length=1, max_length=500)
    run_id: str = Field(min_length=1, max_length=80)


class ForecastReport(Report):
    share_scope: Literal["private", "team"] = "private"


class Forecast(Sample):
    as_of: AwareDatetime | None = None
    judgment_id: str | None = Field(default=None, min_length=1, max_length=80)
    availability_mode: Literal["platform_available"] = "platform_available"

    @field_validator("ticker", mode="before")
    @classmethod
    def canonical_ticker(cls, value):
        return value.upper() if isinstance(value, str) else value


def freeze(source: dict, query: Sample):
    field = query.price_field
    cutoff = query.cutoff.isoformat()
    rows = source["rows"]
    dates = source["dates"]
    if dates != sorted(set(dates)) or [r["date"] for r in rows] != dates:
        raise ValueError("交易日历与行情不一致，禁止跳日补值")
    if query.start_date > query.cutoff:
        raise ValueError("样本起始日不能晚于截至日")
    if cutoff not in dates or dates.index(cutoff) + 5 >= len(rows):
        raise ValueError("请选择真实交易日，且其后须有五个完整采价日")
    end = dates.index(cutoff) + 1

    def select(bars):
        result = []
        for bar in bars:
            v = bar.get(field)
            if (
                isinstance(v, bool)
                or not isinstance(v, (int, float))
                or not math.isfinite(v)
                or v <= 0
            ):
                raise ValueError(f"{bar['date']} 价格缺失或异常，不能补零")
            result.append({"date": bar["date"], "value": v})
        return result

    history = select([r for r in rows[:end] if r["date"] >= query.start_date.isoformat()])
    if len(history) < 5:
        raise ValueError("至少需要五个历史交易日，请提前起始日")
    sample = {
        **query.model_dump(mode="json"),
        "history": history,
        "as_of": cutoff + "T18:00:00+08:00",
        "target_dates": dates[end : end + 5],
        "data_version": source["data_version"],
        "unit": "CNY/tonne",
        "aggregation": "arithmetic_mean",
        "warning": WARNING,
    }
    return {
        **sample,
        "content_hash": research._hash(sample),
        "holdout": select(rows[end : end + 5]),
    }


def features(prices, i, settings):
    start = i - settings.window
    values = {
        "level": prices[i],
        "change": prices[i] - prices[start],
        "gap": prices[i] - fmean(prices[start + 1 : i + 1]),
        "risk": pstdev(prices[j] - prices[j - 1] for j in range(start + 1, i + 1)),
    }
    return [values[key] for key in settings.factors]


def predict(history, s):
    """Fit forward mean changes. All training labels mature by the origin."""
    prices = [r["value"] for r in history]
    origins = range(s.window, len(prices) - 5)
    if len(origins) < 20:
        raise ValueError(
            f"至少需要 {s.window + 25 + s.folds * 5} 个历史交易日，请增加样本或缩短窗口"
        )
    x = [features(prices, i, s) for i in origins]
    y = [fmean(prices[i + 1 : i + 6]) - prices[i] for i in origins]
    stats = [(fmean(col), pstdev(col) or 1) for col in zip(*x, strict=True)]

    def scale(row):
        return [(v - m) / sd for v, (m, sd) in zip(row, stats, strict=True)]

    train = [scale(row) for row in x]
    raw = features(prices, len(prices) - 1, s)
    target = scale(raw)
    if s.model_id == "ridge":
        cols = list(zip(*train, strict=True))
        matrix = [
            [math.sumprod(a, b) + (s.alpha if j == k else 0) for k, b in enumerate(cols)]
            for j, a in enumerate(cols)
        ]
        weights = research._solve(matrix, [math.sumprod(col, y) for col in cols])
        change = fmean(y) + math.sumprod(target, weights)
    else:
        nearest = sorted(origins, key=lambda i: math.dist(target, train[i - s.window]))[
            : s.neighbors
        ]
        change = fmean(y[i - s.window] for i in nearest)
    value = prices[-1] + change
    if not math.isfinite(value) or value <= 0:
        raise ValueError("模型价格异常，请检查样本或参数")
    return {
        "prediction": round(value, 4),
        "baseline": fmean(prices[-5:]),
        "factor_values": dict(zip(s.factors, raw, strict=True)),
        "training_count": len(x),
        "last_training_origin": history[origins[-1]]["date"],
        "training_end": history[-1]["date"],
    }


def calculate(sample, settings):
    history = sample["history"]
    validation = []
    for fold in range(settings.folds, 0, -1):
        end = len(history) - fold * 5
        if sample.get("kind") == "forecast" and end > 0:
            # A late backfill cannot be used at an earlier rolling origin.
            origin = _time(history[end - 1]["date"] + sample["as_of"][10:])
            if any(
                max(_time(b["source_published_at"]), _time(b["first_seen_at"])) > origin
                for b in history[:end]
            ):
                raise ValueError("验证窗口包含当时尚不可得的历史行情，请调整验证期")
        row = predict(history[: max(0, end)], settings)
        validation.append(
            {
                **row,
                "start": history[end]["date"],
                "end": history[end + 4]["date"],
                "actual": fmean(r["value"] for r in history[end : end + 5]),
            }
        )

    def score(key):
        errors = [r[key] - r["actual"] for r in validation]
        return {
            "mae": round(fmean(map(abs, errors)), 4),
            "rmse": round(math.sqrt(fmean(e * e for e in errors)), 4),
        }

    return {
        **predict(history, settings),
        "settings": settings.model_dump(exclude_none=True),
        "model_id": settings.model_id,
        "model_name": MODELS[settings.model_id],
        "model_version": "local-1.0",
        "status": "succeeded",
        "validation": validation,
        "metrics": {"model": score("prediction"), "baseline": score("baseline")},
    }


def invalid_record():
    return HTTPException(409, detail={"message": "研究记录或来源校验失败，请核对数据版本后重试"})


def record_hash(record):
    # MySQL JSON may round a binary float by one ULP during serialization.
    # Compare at a precision well above the four published decimal places.
    def canonical(value):
        if isinstance(value, float):
            return float(format(value, ".12g"))
        if isinstance(value, dict):
            return {k: canonical(v) for k, v in value.items()}
        if isinstance(value, list):
            return [canonical(v) for v in value]
        return value

    return research._hash(canonical(record))


def validate_result(item, kind):
    """Validate links even on legacy records written before record checksums."""
    links = ("dataset_id", "run_id") if kind == "report" else ("dataset_id",)
    if any(not isinstance(item.get(k), str) or not item[k].strip() for k in links):
        raise invalid_record()
    settings = Settings.model_validate(item["settings"])
    if item["status"] != "succeeded" or item["model_id"] != settings.model_id:
        raise invalid_record()
    if any(not math.isfinite(item[k]) or item[k] <= 0 for k in ("prediction", "baseline")):
        raise invalid_record()
    for group in ("baseline", "model"):
        for field in ("mae", "rmse"):
            value = item["metrics"][group][field]
            if not math.isfinite(value) or value < 0:
                raise invalid_record()
    if kind == "run" and len(item["validation"]) != settings.folds:
        raise invalid_record()
    if kind == "report":
        Report(name=item["name"], conclusion=item["conclusion"], run_id=item["run_id"])
        if item.get("kind") == "forecast":
            if item.get("eligible") is not False or "fixings" in item or "actual" in item:
                raise invalid_record()
            return
        if len(item["fixings"]) != 5 or item["eligible"] != compatible(item):
            raise invalid_record()
        if [bar["date"] for bar in item["fixings"]] != item["target_dates"]:
            raise invalid_record()
        if item["actual"] != fmean(bar["value"] for bar in item["fixings"]):
            raise invalid_record()


def matches_original_run(load, item, checksum):
    """Verify an early full-precision checksum after a MySQL JSON round trip."""
    sample = load("dataset", item["dataset_id"], item["project_id"])
    recomputed = calculate(public_sample(sample), Settings.model_validate(item["settings"]))
    original = {**item, **recomputed, "settings": item["settings"]}
    return (checksum is None or research._hash(original) == checksum) and record_hash(
        original
    ) == record_hash(item)


def verify_sample(item, load):
    """Rebuild both partitions from the pinned series, without fitting on holdout."""
    query = Sample.model_validate({k: item[k] for k in Sample.model_fields})
    try:
        source = load("market", "UQER-" + query.ticker, None)
    except HTTPException as exc:
        raise HTTPException(409, detail={"message": "受控行情缺失或版本校验失败"}) from exc
    expected = freeze(source, query)
    if item["history"] != expected["history"] or item["content_hash"] != expected["content_hash"]:
        raise HTTPException(409, detail={"message": "训练行情或冻结样本版本与受控数据不一致"})
    if item["holdout"] != expected["holdout"]:
        raise HTTPException(409, detail={"message": "五日留出采价与受控行情不一致"})
    # Compare the full input, including the cutoff, calendar, unit and field.
    if any(item[k] != value for k, value in expected.items()):
        raise invalid_record()


def unpack(raw, kind, key, project, load):
    try:
        item = json.loads(raw) if raw else None
        if not item or item.get("project_id") != project:
            raise HTTPException(404, detail={"message": "当前项目没有该记录，或历史行情尚未导入"})
        if kind == "market":
            if research._hash(item) != MARKET_HASHES.get(key.removeprefix("UQER-")):
                raise invalid_record()
            return item
        if item["id"] != key:
            raise invalid_record()
        # New records cover the full stored payload, including the held-out
        # observations. Preserve the public hash of training inputs separately.
        checksum = item.pop("_record_hash", None)
        if kind in ("report", "run"):
            validate_result(item, kind)
        if kind == "run":
            if checksum != record_hash(item) and not matches_original_run(load, item, checksum):
                raise invalid_record()
        elif checksum is not None and checksum != record_hash(item):
            raise invalid_record()
        if item.get("kind") == "forecast":
            if not checksum or not item.get("owner_id"):
                raise invalid_record()
            if kind == "dataset" and (
                "holdout" in item or not item["history"] or len(item["target_dates"]) != 5
            ):
                raise invalid_record()
        elif kind == "dataset":
            verify_sample(item, load)
        return item
    except (KeyError, TypeError, ValueError, AttributeError, OverflowError) as exc:
        raise invalid_record() from exc


def read(conn, kind, key, project=None):
    row = conn.execute(
        "SELECT payload FROM research_objects WHERE kind=? AND id=?", ("v3_" + kind, key)
    ).fetchone()
    return unpack(
        row["payload"] if row else None,
        kind,
        key,
        project,
        partial(read, conn),
    )


def save(conn, kind, item, project):
    record = {
        **item,
        "project_id": project,
        "created_at": research.now(),
        "version": 1,
        "id": kind.upper() + "-" + uuid4().hex[:16],
    }
    conn.execute(
        "INSERT INTO research_objects (id,kind,payload) VALUES (?,?,?)",
        (
            record["id"],
            "v3_" + kind,
            json.dumps(
                {**record, "_record_hash": record_hash(record)}, ensure_ascii=False, allow_nan=False
            ),
        ),
    )
    return record


def public_sample(item):
    result = {k: v for k, v in item.items() if k != "holdout"}
    if "holdout" in item:
        result["warning"] = REPLAY_WARNING
    return result


def dataset(query, project):
    with research.connection() as conn:
        source = read(conn, "market", "UQER-" + query.ticker)
        return public_sample(save(conn, "dataset", freeze(source, query), project))


def experiment(query, project):
    with research.connection() as conn:
        sample = read(conn, "dataset", query.dataset_id, project)
        result = calculate(public_sample(sample), query.settings)
        return save(conn, "run", {**result, "dataset_id": sample["id"]}, project)


def reveal(sample):
    return {"fixings": sample["holdout"], "actual": fmean(r["value"] for r in sample["holdout"])}


def compatible(item):
    return (
        item["ticker"] == "C2701"
        and item["price_field"] == "settlePrice"
        and item["target_dates"] == DATES
        and item["as_of"] == "2026-10-16T18:00:00+08:00"
        and item["unit"] == "CNY/tonne"
        and item["aggregation"] == "arithmetic_mean"
    )


def build_report(sample, run, query):
    common = {
        k: v
        for k, v in {**sample, **run}.items()
        if k not in {"holdout", "history", "validation", "id", "created_at"}
    }
    eligible = compatible(sample)
    return {
        **common,
        **query.model_dump(),
        "computed_at": run["created_at"],
        **reveal(sample),
        "eligible": eligible,
        "product_version": "DEMO-2026.1" if eligible else None,
        "scope": "仅限 C2701 合同五日结算均价历史讲解"
        if eligible
        else "仅供内部研究，采价口径与合同不符",
    }


def summary(item):
    return {**item, "report_id": item["id"]}


def report(query, project):
    with research.connection() as conn:
        run = read(conn, "run", query.run_id, project)
        sample = read(conn, "dataset", run["dataset_id"], project)
        return summary(save(conn, "report", build_report(sample, run, query), project))


def checked_inputs(item, project, load):
    linked = []
    for kind, label in (("dataset", "冻结样本"), ("run", "测算运行")):
        try:
            linked.append(load(kind, item[kind + "_id"], project))
        except HTTPException as exc:
            reason = "缺失或不可访问" if exc.status_code == 404 else exc.detail["message"]
            raise HTTPException(409, detail={"message": label + " · " + reason}) from exc
    sample, run = linked
    check_links(item, run, sample)
    return sample, run


def unavailable(key, reason):
    # Never publish an unchecked prediction, free text, or reference as usable.
    return {
        "id": key,
        "report_id": key,
        "name": "报告不可用",
        "status": "invalid",
        "scope": reason,
        "eligible": False,
    }


def reports(project, actor=None):
    records = {}

    @cache
    def load(kind, key, scope):
        return unpack(records.get(("v3_" + kind, key)), kind, key, scope, load)

    with closing(store.connect()) as conn:
        rows = conn.execute(
            "SELECT id,payload FROM research_objects WHERE kind='v3_report' "
            "AND JSON_EXTRACT(payload,'$.project_id')=JSON_EXTRACT(?, '$') ORDER BY sequence_no DESC",
            (json.dumps(project),),
        ).fetchall()
        items = []
        keys = set()
        for row in rows:
            try:
                if actor and not permitted(json.loads(row["payload"]), actor):
                    continue
                item = unpack(row["payload"], "report", row["id"], project, load)
                keys.update((item["run_id"], item["dataset_id"]))
                items.append(summary(item))
            except HTTPException as exc:
                items.append(unavailable(row["id"], exc.detail["message"]))
        if not keys:
            return {"items": items}

        # Fetch only referenced records in this project and the common market
        # extracts. Chunk large lists to stay below driver parameter limits.
        keys = sorted(keys)
        for offset in range(0, len(keys), 500):
            batch = keys[offset : offset + 500]
            marks = ",".join("?" for _ in batch)
            related = conn.execute(
                "SELECT kind,id,payload FROM research_objects WHERE kind IN ('v3_run','v3_dataset') "
                f"AND id IN ({marks}) AND JSON_EXTRACT(payload,'$.project_id')=JSON_EXTRACT(?, '$')",
                (*batch, json.dumps(project)),
            ).fetchall()
            records.update({(row["kind"], row["id"]): row["payload"] for row in related})
        for row in conn.execute(
            "SELECT id,payload FROM research_objects WHERE kind='v3_market'"
        ).fetchall():
            records["v3_market", row["id"]] = row["payload"]

    for i, item in enumerate(items):
        if item["status"] == "invalid":
            continue
        try:
            checked_inputs(item, project, load)
            if actor:
                items[i] = internal_summary(item)
        except HTTPException as exc:
            items[i] = unavailable(item["id"], exc.detail["message"])
    return {"items": items}


def detail(kind, key, project):
    with closing(store.connect()) as conn:
        item = read(conn, kind, key, project)
        if kind == "run":
            sample = read(conn, "dataset", item["dataset_id"], project)
            return {**item, "dataset": public_sample(sample)}
        sample, run = checked_inputs(item, project, partial(read, conn))
        return {**summary(item), "dataset": public_sample(sample), "validation": run["validation"]}


def check_links(item, run, sample):
    try:
        if item.get("kind") == "forecast":
            query = ForecastReport(**{k: item[k] for k in ForecastReport.model_fields})
            if (
                run["dataset_id"] != sample["id"]
                or item["run_id"] != run["id"]
                or item["owner_id"] != run["owner_id"]
            ):
                raise invalid_record()
            expected = forecast_document(sample, run, query)
            if record_hash({k: item[k] for k in expected}) != record_hash(expected):
                raise invalid_record()
            return
        query = Report(name=item["name"], conclusion=item["conclusion"], run_id=run["id"])
        if run["dataset_id"] != sample["id"] or run["status"] != "succeeded":
            raise invalid_record()
        expected = build_report(sample, run, query)
        archived = {k: item[k] for k in expected}
        # Prior records used a different label for an incompatible contract.
        if archived["scope"] == "仅内部研究，采价口径与演示合同不符":
            archived["scope"] = "仅供内部研究，采价口径与合同不符"
        if record_hash(archived) != record_hash(expected):
            raise invalid_record()
    except (KeyError, TypeError, ValueError) as exc:
        raise invalid_record() from exc


def report_for_proposal(project_id: str, report_id: str) -> dict:
    with closing(store.connect()) as conn:
        item = read(conn, "report", report_id, project_id)
        checked_inputs(item, project_id, partial(read, conn))
    if not (
        item["eligible"]
        and compatible(item)
        and item["product_version"] == "DEMO-2026.1"
        and item["status"] == "succeeded"
    ):
        raise HTTPException(422, detail={"message": "报告与指定产品的合约、字段或采价窗口不一致"})
    return summary(item)


def catalog():
    with closing(store.connect()) as conn:
        dates = {}
        for ticker in ("C2701", "C2611"):
            try:
                dates[ticker] = read(conn, "market", "UQER-" + ticker)["dates"]
            except HTTPException as exc:
                if exc.status_code != 404:
                    raise
        if not dates:
            raise HTTPException(404, detail={"message": "当前无可用研究行情，请核对合约与数据来源"})
    return {"dates": dates, "models": MODELS, "factors": FACTORS, "warning": WARNING}


def preview(query):
    with closing(store.connect()) as conn:
        source = read(conn, "market", "UQER-" + query.ticker)
        return public_sample(freeze(source, query))


def replay(key, project):
    with closing(store.connect()) as conn:
        run = read(conn, "run", key, project)
        return reveal(read(conn, "dataset", run["dataset_id"], project))


BEIJING = timezone(timedelta(hours=8))


def _calendar(conn, ticker):
    row = conn.execute(
        "SELECT payload FROM research_objects WHERE kind='v8_calendar' AND id=?",
        ("CALENDAR-" + ticker,),
    ).fetchone()
    if not row:
        return []
    item = json.loads(row["payload"])
    days = sorted(item["dates"])
    if (
        item["ticker"] != ticker
        or len(days) != len(set(days))
        or any(date.fromisoformat(d).isoformat() != d for d in days)
    ):
        raise ValueError("合约交易日历不一致")
    return days


def forecast_catalog(project):
    from app.platform.catalog_v8 import bases

    dates, calendars = {}, {}
    default_ticker = default_cutoff = None
    with closing(store.connect()) as conn:
        for ticker in ("C2701", "C2611"):
            calendar = _calendar(conn, ticker)
            if len(calendar) <= 5:
                continue
            calendars[ticker] = calendar
            observed = {
                str(row["trade_date"])
                for row in conn.execute(
                    "SELECT trade_date FROM market_daily_bars WHERE ticker=?", (ticker.lower(),)
                ).fetchall()
            }
            dates[ticker] = [d for d in calendar[:-5] if d in observed]
        for basis in bases(conn, project):
            product = basis["product"]
            ticker = product["ticker"].upper()
            cutoff = product["as_of"]
            if cutoff in dates.get(ticker, []):
                start = calendars[ticker].index(cutoff) + 1
                if calendars[ticker][start : start + 5] == product["fixing_dates"]:
                    default_ticker, default_cutoff = ticker, cutoff
                    break
    return {
        "dates": dates,
        "default_ticker": default_ticker,
        "default_cutoff": default_cutoff,
        "target_dates": calendars,
        "models": MODELS,
        "factors": FACTORS,
        "warning": "以平台可得的历史收盘价或结算价预测未来五个交易日均价。",
    }


def _time(value):
    if not isinstance(value, str) or len(value) <= 10:
        raise ValueError("行情缺少可核验的发布时间或首次可得时点")
    stamp = datetime.fromisoformat(value)
    if stamp.tzinfo is None:
        raise ValueError("行情时间须注明时区")
    return stamp.astimezone(BEIJING)


def _observations(conn, ticker, field, days, at):
    """Fetch only the requested partition. Calendar dates never supply labels."""
    from app.platform.market_clock_v8 import apply_times

    if not days:
        raise ValueError("当前期间无可用行情")
    rows = conn.execute(
        "SELECT trade_date,settle_price,close_price,payload FROM market_daily_bars WHERE ticker=? "
        "AND trade_date BETWEEN ? AND ? ORDER BY trade_date",
        (ticker.lower(), days[0], days[-1]),
    ).fetchall()
    if [str(r["trade_date"]) for r in rows] != days:
        raise ValueError("观察日行情不齐，请核对交易日历与数据来源")
    price_key = {"settlePrice": "settle_price", "closePrice": "close_price"}[field]
    history = []
    bars = apply_times(conn, [json.loads(row["payload"]) for row in rows])
    for row, bar in zip(rows, bars, strict=True):
        day = str(row["trade_date"])
        if (
            bar.get("date") != day
            or str(bar.get("ticker")).upper() != ticker
            or not bar.get("source_version")
        ):
            raise ValueError("合约、行情日期或来源版本不一致")
        if bar.get("publication_time_precision") in {"unverified", "date"}:
            raise ValueError(f"{day} 行情缺少经核实的发布时间")
        published = _time(bar.get("source_published_at"))
        available = _time(bar.get("first_seen_at"))
        if max(published, available) > at or published.date().isoformat() < day:
            raise ValueError(f"{day} 行情在所选时点尚不可用，请核对发布时间与首次可得时间")
        value = bar.get(price_key)
        if type(value) not in (int, float) or not math.isfinite(value) or value <= 0:
            raise ValueError(f"{day} 价格缺失或异常，不能补零")
        if row[price_key] is None or float(row[price_key]) != value:
            raise ValueError(f"{day} 行情数值与来源记录不一致")
        history.append(
            {
                "date": day,
                "value": value,
                "source_version": bar["source_version"],
                "source_published_at": published.isoformat(),
                "first_seen_at": available.isoformat(),
            }
        )
    return history


def forecast_sample(query, actor, persist):
    day = query.cutoff.isoformat()
    as_of = (query.as_of or _time(day + "T18:00:00+08:00")).astimezone(BEIJING)
    if as_of.date() != query.cutoff or query.start_date > query.cutoff or as_of > datetime.now(UTC):
        raise ValueError("请核对样本区间及北京时间截至日")
    with research.connection() as conn:
        dates = _calendar(conn, query.ticker)
        if day not in dates or dates.index(day) + 5 >= len(dates):
            raise ValueError("截至日或后五个交易日缺少日历，无法预测")
        end = dates.index(day) + 1
        history_days = [d for d in dates[:end] if d >= query.start_date.isoformat()]
        if len(history_days) < 5:
            raise ValueError("至少需要五个历史交易日")
        history = _observations(conn, query.ticker, query.price_field, history_days, as_of)
        sample = {
            **query.model_dump(mode="json", exclude_none=True),
            "kind": "forecast",
            "as_of": as_of.isoformat(),
            "history": history,
            "data_version": history[-1]["source_version"],
            "target_dates": dates[end : end + 5],
            "unit": "CNY/tonne",
            "aggregation": "arithmetic_mean",
            "warning": "仅使用截至时点已发布且平台可得的行情，预测均价仅供内部情景试算。",
        }
        if query.judgment_id:
            from app.platform.decision import judgment

            reference = judgment(conn, actor, query.judgment_id)
            if reference["ticker"].upper() != query.ticker or reference["as_of"] != day:
                raise HTTPException(409, detail={"message": "判断合约或截至日不匹配"})
        sample["content_hash"] = record_hash(sample)
        if not persist:
            return sample
        return save(conn, "dataset", {**sample, "owner_id": actor["id"]}, actor["project_id"])


def permitted(item, actor):
    if not isinstance(item, dict) or item.get("project_id") != actor["project_id"]:
        return False
    if item.get("owner_id") == actor["id"]:
        return True
    # Earlier historical records have no author and were shared within their project.
    legacy = "owner_id" not in item and item.get("kind") != "forecast"
    return "team" in actor["actions"] and (legacy or item.get("share_scope") == "team")


def require_visible(item, actor):
    if not permitted(item, actor):
        raise HTTPException(404, detail={"message": "研究记录不存在或不可访问"})


def _shared_input(conn, item, actor, field):
    """A team report allows reproducibility without granting access to sibling drafts."""
    if permitted(item, actor):
        return
    if "team" in actor["actions"]:
        project = actor["project_id"]
        rows = conn.execute(
            "SELECT id FROM research_objects WHERE kind='v3_report' "
            "AND JSON_EXTRACT(payload,'$.project_id')=JSON_EXTRACT(?, '$') "
            "AND JSON_EXTRACT(payload,'$.share_scope')=JSON_EXTRACT(?, '$') "
            "AND JSON_EXTRACT(payload,?)=JSON_EXTRACT(?, '$')",
            (json.dumps(project), json.dumps("team"), "$." + field, json.dumps(item["id"])),
        ).fetchall()
        for row in rows:
            try:
                report = read(conn, "report", row["id"], project)
                checked_inputs(report, project, partial(read, conn))
            except HTTPException:
                continue
            if report[field] == item["id"] and permitted(report, actor):
                return
    require_visible(item, actor)


def forecast_run(query, actor):
    with research.connection() as conn:
        sample = read(conn, "dataset", query.dataset_id, actor["project_id"])
        _shared_input(conn, sample, actor, "dataset_id")
        if sample.get("kind") != "forecast":
            raise ValueError("历史回放样本不可用于新预测，请按平台可得时点重新冻结")
        result = calculate(sample, query.settings)
        return save(
            conn,
            "run",
            {**result, "kind": "forecast", "dataset_id": sample["id"], "owner_id": actor["id"]},
            actor["project_id"],
        )


def forecast_document(sample, run, query):
    if sample.get("kind") != "forecast" or run.get("kind") != "forecast":
        raise invalid_record()
    common = {
        k: v
        for k, v in {**sample, **run}.items()
        if k not in {"history", "validation", "id", "created_at"}
    }
    return {
        **common,
        **query.model_dump(),
        "computed_at": run["created_at"],
        "eligible": False,
        "scope": "五日均价预测，限内部研究，不作为正式报价或合同采价。",
    }


def internal_summary(item):
    if item.get("kind") == "forecast":
        return summary(item)
    # Normalize display wording in the authorless archive, never in stored reports.
    conclusion = item["conclusion"]
    if "owner_id" not in item:
        conclusion = conclusion.replace("演示合同口径", "核对合同口径")
    return {
        **summary(item),
        "conclusion": conclusion,
        "warning": REPLAY_WARNING,
        "scope": "历史验证记录，仅供回放。",
        "eligible": False,
        "kind": "replay",
        "share_scope": "team",
        "product_version": None,
    }


def _authorized_run(conn, key, actor):
    project = actor["project_id"]
    run = read(conn, "run", key, project)
    _shared_input(conn, run, actor, "run_id")
    sample = read(conn, "dataset", run["dataset_id"], project)
    return run, sample


def forecast_report(query, actor):
    with research.connection() as conn:
        run = read(conn, "run", query.run_id, actor["project_id"])
        require_visible(run, actor)
        sample = read(conn, "dataset", run["dataset_id"], actor["project_id"])
        doc = forecast_document(sample, run, query)
        return summary(save(conn, "report", doc, actor["project_id"]))


def forecast_detail(kind, key, actor):
    with closing(store.connect()) as conn:
        if kind == "run":
            run, sample = _authorized_run(conn, key, actor)
            return {**run, "dataset": public_sample(sample)}
        item = read(conn, "report", key, actor["project_id"])
        require_visible(item, actor)
        sample, run = checked_inputs(item, actor["project_id"], partial(read, conn))
        return {
            **internal_summary(item),
            "dataset": public_sample(sample),
            "validation": run["validation"],
        }


def verify_forecast(key, actor, persist):
    with research.connection() as conn:
        run, sample = _authorized_run(conn, key, actor)
        if "holdout" in sample:
            return reveal(sample)
        previous = conn.execute(
            "SELECT id FROM research_objects WHERE kind='v3_verification' "
            "AND JSON_EXTRACT(payload,'$.run_id')=JSON_EXTRACT(?, '$')",
            (json.dumps(key),),
        ).fetchone()
        if previous:
            return read(conn, "verification", previous["id"], actor["project_id"])
        try:
            observations = _observations(
                conn,
                sample["ticker"],
                sample["price_field"],
                sample["target_dates"],
                datetime.now(UTC),
            )
        except ValueError as exc:
            raise HTTPException(
                409, detail={"message": "同期五日实值尚不完整，暂不能验证"}
            ) from exc
        actual = fmean(r["value"] for r in observations)
        result = {
            "run_id": key,
            "actual": actual,
            "fixings": observations,
            "prediction_error": round(run["prediction"] - actual, 4),
            "baseline_error": round(run["baseline"] - actual, 4),
        }
        if not persist:
            return result
        return save(conn, "verification", {**result, "owner_id": actor["id"]}, actor["project_id"])


def _matches_contract(sample, product):
    return (
        sample.get("kind") == "forecast"
        and product["ticker"].upper() == sample["ticker"]
        and product["price_field"] == sample["price_field"] == "settlePrice"
        and product["fixing_dates"] == sample["target_dates"]
        and product["as_of"] == sample["cutoff"]
        and _time(sample["as_of"])
        <= _time(product.get("cutoff_at", product["as_of"] + "T18:00:00+08:00"))
        and product.get("source_version", sample["data_version"]) == sample["data_version"]
        and sample["unit"] == "CNY/tonne"
        and sample["aggregation"] == "arithmetic_mean"
        and sample["availability_mode"] == "platform_available"
    )


def prediction_reference(conn, actor, report_id, product):
    """Resolve a private provenance link. Never add it to the published sales fields."""
    from app.platform.decision import judgment

    if (
        not actor.get("id")
        or not {"read", "research"}.issubset(actor.get("actions", ()))
        or actor.get("project_id") not in actor.get("project_ids", ())
    ):
        raise HTTPException(403, detail={"message": "无本项目研究授权"})
    project = actor["project_id"]
    report = read(conn, "report", report_id, project)
    if report.get("owner_id") != actor["id"]:
        raise HTTPException(404, detail={"message": "未找到本人预测报告"})
    sample, run = checked_inputs(report, project, partial(read, conn))
    if (
        not _matches_contract(sample, product)
        or sample["owner_id"] != actor["id"]
        or run["owner_id"] != actor["id"]
        or any(
            field in obj
            for obj in (sample, run, report)
            for field in ("actual", "fixings", "holdout")
        )
        or sample["history"][-1]["date"] != sample["cutoff"]
        or sample["target_dates"][0] <= sample["cutoff"]
    ):
        raise HTTPException(409, detail={"message": "本人预测版本与当前合同采价口径不一致"})
    judgment_id = sample.get("judgment_id")
    if judgment_id:
        source = judgment(conn, actor, judgment_id)
        if source["as_of"] != sample["cutoff"] or source["ticker"].upper() != sample["ticker"]:
            raise HTTPException(409, detail={"message": "判断与预测的合约或日期不一致"})
    return {
        "report_id": report["id"],
        "version": report["version"],
        "run_id": run["id"],
        "judgment_id": judgment_id,
    }


def forecast_scenario(key, actor):
    from app.platform import catalog_v8, core_v3

    with closing(store.connect()) as conn:
        run, sample = _authorized_run(conn, key, actor)
        if sample.get("kind") != "forecast":
            raise HTTPException(409, detail={"message": "含事后实值的报告仅供回放"})
        items = []
        for basis in catalog_v8.bases(conn, actor["project_id"]):
            product = basis["product"]
            if not _matches_contract(sample, product):
                continue
            for tons in product["tons_options"]:
                items.append(
                    {
                        "basis_id": basis["basis_id"],
                        "product_version": product["product_version"],
                        "guarantee_price": product["guarantee_price"],
                        "insured_tons": tons,
                        "payout": core_v3.calculate(product, tons, run["prediction"]),
                    }
                )
        if not items:
            raise HTTPException(
                409, detail={"message": "当前没有与预测合约、字段和观察期匹配的可售档位"}
            )
        return {
            "run_id": key,
            "prediction": run["prediction"],
            "target_dates": sample["target_dates"],
            "unit": sample["unit"],
            "items": items,
        }
