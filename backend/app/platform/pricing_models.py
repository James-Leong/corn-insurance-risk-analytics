"""Wire types for the model team's v261220 service, separate from insurance quotes."""

import math
from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class Wire(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


InstrumentId = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_-]{0,39}$")]
Label = Annotated[
    str, Field(min_length=1, max_length=160, pattern=r"^[\p{L}\p{N}（）() ，、。；：:,.%％·_+-]+$")
]
Positive = Annotated[float, Field(gt=0)]
Amount = Annotated[float, Field(ge=0)]


class QuoteInput(Wire):
    instrument_id: InstrumentId
    strike_price: float = Field(ge=0.01, le=1e8)
    quantity: float = Field(ge=0.01, le=1e6)
    observation_days: int = Field(ge=1, le=252)
    expense_rate: float = Field(ge=0, le=0.30)
    risk_free_rate: float = Field(ge=-0.10, le=1)

    @field_validator("strike_price", "quantity", "expense_rate", "risk_free_rate", mode="before")
    @classmethod
    def precision(cls, value, info):
        if type(value) not in (Decimal, int, float):
            raise ValueError("需要数字")
        digits = 2 if info.field_name in ("strike_price", "quantity") else 4
        number = Decimal(str(value))
        if (
            not number.is_finite()
            or abs(number) > Decimal("1e8")
            or number != round(number, digits)
        ):
            raise ValueError("输入精度或范围无效")
        return float(value)


class Health(Wire):
    version: Literal["v1"]
    instruments: int = Field(gt=0)


class Parameters(Wire):
    paths: int = Field(ge=1, le=200000)
    seed: int = Field(ge=0, le=4294967295)
    trading_days: int = Field(ge=200, le=366)


class Instrument(Wire):
    instrument_id: InstrumentId
    name: Label
    symbol: Label
    unit: Label
    source_label: Label

    @model_validator(mode="after")
    def identity(self):
        if not all(s.strip() for s in (self.name, self.symbol, self.unit, self.source_label)):
            raise ValueError("缺少标的说明")
        return self


class Instruments(Wire):
    instruments: list[Instrument] = Field(min_length=1)
    model: Parameters

    @model_validator(mode="after")
    def unique(self):
        if len({i.instrument_id for i in self.instruments}) != len(self.instruments):
            raise ValueError("标的编号重复")
        return self


class Market(Instrument):
    initial_price: float = Field(gt=0, le=1e8)
    volatility: float = Field(ge=0, le=2)
    as_of: str

    @field_validator("as_of")
    @classmethod
    def valid_date(cls, value):
        if date.fromisoformat(value).isoformat() != value:
            raise ValueError("行情日期无效")
        return value


class Plan(Wire):
    mean_payout: Amount
    pure_premium: Amount
    premium: Amount
    premium_rate: Amount
    payout_probability: float = Field(ge=0, le=1)


class Example(Wire):
    prices: list[Positive] = Field(min_length=2, max_length=253)
    payout_a: Amount
    payout_b: Amount


class Band(Wire):
    day: int
    low: Positive
    median: Positive
    high: Positive


class Result(Wire):
    sum_insured: Positive
    term_years: Positive
    discount_factor: Positive
    a: Plan
    b: Plan
    examples: list[Example] = Field(min_length=1, max_length=8)
    band: list[Band] = Field(min_length=2, max_length=253)


def check_amount(actual, expected, *, atol=1e-12):
    if not math.isclose(actual, expected, rel_tol=1e-10, abs_tol=atol):
        raise ValueError("模型返回值与输入或计量口径不符")


class QuoteOutput(Wire):
    input: QuoteInput
    market: Market
    model: Parameters
    calculated_at: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d{1,9})?Z$")
    elapsed_ms: Amount
    result: Result

    @model_validator(mode="after")
    def reconcile(self):
        datetime.fromisoformat(self.calculated_at)
        x, market, model, r = self.input, self.market, self.model, self.result
        days = x.observation_days
        count = model.paths if market.volatility else 1
        if (
            market.instrument_id != x.instrument_id
            or len(r.band) != days + 1
            or len(r.examples) != min(count, 8)
        ):
            raise ValueError("标的或模拟窗口不符")
        check_amount(r.sum_insured, x.strike_price * x.quantity)
        check_amount(r.term_years, days / model.trading_days)
        check_amount(r.discount_factor, math.exp(-x.risk_free_rate * r.term_years))
        for plan in (r.a, r.b):
            check_amount(plan.pure_premium, plan.mean_payout * r.discount_factor)
            check_amount(plan.premium, plan.pure_premium / (1 - x.expense_rate))
            check_amount(plan.premium_rate, plan.premium / r.sum_insured)
            hits = plan.payout_probability * count
            check_amount(hits, round(hits))
            if (plan.mean_payout == 0) != (hits == 0) or plan.mean_payout > (
                r.sum_insured * plan.payout_probability * (1 + 1e-10)
            ):
                raise ValueError("赔款或触发比例不符")
        if r.a.mean_payout > r.b.mean_payout or r.a.payout_probability > r.b.payout_probability:
            raise ValueError("两种赔付规则不一致")
        if (days == 1 or market.volatility == 0) and r.a != r.b:
            raise ValueError("单日或零波动时两种方案必须相同")
        # Verify the marginal quantiles and the returned examples only. The full
        # simulation and the aggregate prices come exclusively from the Go engine.
        for day, point in enumerate(r.band):
            if day != point.day or not point.low <= point.median <= point.high:
                raise ValueError("分位区间异常")
            sd = market.volatility * math.sqrt(day / model.trading_days)
            for z, price in zip(
                (-1.6448536269514722, 0, 1.6448536269514722),
                (point.low, point.median, point.high),
                strict=True,
            ):
                check_amount(price, market.initial_price * math.exp(-0.5 * sd * sd + z * sd))
        for sample in r.examples:
            if len(sample.prices) != days + 1 or sample.prices[0] != market.initial_price:
                raise ValueError("示例路径与估值日不符")
            if not market.volatility and any(p != market.initial_price for p in sample.prices):
                raise ValueError("零波动路径应保持估值日价格")
            deficit = surplus = 0.0
            for price in sample.prices[1:]:
                diff = x.strike_price - price
                deficit += max(diff, 0)
                surplus += max(-diff, 0)
            check_amount(sample.payout_a, max(deficit - surplus, 0) / days * x.quantity, atol=1e-9)
            check_amount(sample.payout_b, deficit / days * x.quantity, atol=1e-9)
        for plan, field in ((r.a, "payout_a"), (r.b, "payout_b")):
            payouts = [getattr(example, field) for example in r.examples]
            hits = sum(value > 0 for value in payouts)
            total_hits = round(plan.payout_probability * count)
            if not hits <= total_hits <= hits + count - len(payouts):
                raise ValueError("路径触发数与赔付概率矛盾")
            if len(payouts) == count:
                check_amount(plan.mean_payout, math.fsum(payouts) / count, atol=1e-9)
        return self
