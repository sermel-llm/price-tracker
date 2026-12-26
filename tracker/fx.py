"""Курс доллара ЦБ РФ и пересчёт цен магазинов в долларах в рубли.

Курс берётся с cbr-xml-daily.ru (зеркало официальных курсов ЦБ в JSON) не чаще раза в день
и хранится в таблице fx_rate. Цена из долларов пересчитывается в момент проверки по курсу
этого дня; исходная цена и курс сохраняются в точке цены, поэтому история не «плывёт».
"""

import logging
from datetime import date, datetime

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from tracker.models import FxRate
from tracker.parsers.base import PriceResult

log = logging.getLogger(__name__)

CBR_URL = "https://www.cbr-xml-daily.ru/daily_json.js"
CURRENCIES = ("RUB", "USD")
SYMBOLS = {"RUB": "₽", "USD": "$"}


class FxError(Exception):
    pass


def currency_for(domain: str) -> str:
    """Валюта магазина по домену: amazon.com — доллары, остальные — рубли."""
    return "USD" if domain == "amazon.com" else "RUB"


def fetch_usd(client: httpx.Client | None = None) -> tuple[date, float]:
    """Свежий курс ЦБ: (дата курса, рублей за доллар)."""
    try:
        response = (client or httpx).get(CBR_URL, timeout=10)
        response.raise_for_status()
        data = response.json()
        usd = data["Valute"]["USD"]
        day = datetime.fromisoformat(data["Date"]).date()
        return day, float(usd["Value"]) / float(usd.get("Nominal", 1))
    except (httpx.HTTPError, ValueError, KeyError, TypeError) as e:
        raise FxError(f"курс ЦБ не получен: {e}") from e


def usd_rate(session: Session, today: date, client: httpx.Client | None = None) -> float:
    """Курс на сегодня: из базы, а если сегодня ещё не загружали — с сайта ЦБ.

    Сайт недоступен — последний известный курс; курса нет совсем — FxError.
    """
    latest = session.scalars(select(FxRate).order_by(FxRate.day.desc()).limit(1)).first()
    if latest is not None and latest.day >= today:
        return latest.usd
    try:
        day, value = fetch_usd(client)
    except FxError:
        if latest is not None:
            log.warning("курс ЦБ недоступен, беру за %s", latest.day)
            return latest.usd
        raise
    # ЦБ публикует курс заранее (в пятницу — на субботу–понедельник): считаем его сегодняшним
    day = max(day, today)
    row = session.get(FxRate, day) or FxRate(day=day, usd=value)
    row.usd = value
    session.add(row)
    session.flush()
    return value


def to_rub(cents: int | None, rate: float) -> int | None:
    """Центы → копейки по курсу (с округлением до копейки)."""
    return None if cents is None else round(cents * rate)


def convert(price: PriceResult, rate: float) -> PriceResult:
    """Цены парсера в долларах → в рублях (наличие не меняется)."""
    return PriceResult(
        regular_price=to_rub(price.regular_price, rate),
        sale_price=to_rub(price.sale_price, rate),
        availability=price.availability,
    )


def point_prices(
    session: Session, currency: str, price: PriceResult, today: date
) -> dict[str, object]:
    """Поля точки цены: рубли для минимумов и графика + исходная цена и курс для долларов."""
    fields: dict[str, object] = {
        "regular_price": price.regular_price,
        "sale_price": price.sale_price,
        "effective_price": price.effective_price,
    }
    if currency == "USD" and price.effective_price:
        rate = usd_rate(session, today)
        rub = convert(price, rate)
        fields = {
            "regular_price": rub.regular_price,
            "sale_price": rub.sale_price,
            "effective_price": rub.effective_price,
            "currency": "USD",
            "original_price": price.effective_price,
            "fx_rate": rate,
        }
    return fields
