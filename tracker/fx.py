"""Курс доллара ЦБ РФ и пересчёт цен магазинов в долларах в рубли.

Курс берётся с cbr-xml-daily.ru (зеркало официальных курсов ЦБ в JSON) не чаще раза в день
и хранится в таблице fx_rate. Цена из долларов пересчитывается в момент проверки по курсу
этого дня; исходная цена и курс сохраняются в точке цены, поэтому история не «плывёт».
"""

import logging
from dataclasses import dataclass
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


@dataclass
class Rates:
    day: date  # на какую дату курс ЦБ
    usd: float  # рублей за доллар
    eur: float | None  # рублей за евро


def fetch_rates(client: httpx.Client | None = None) -> Rates:
    """Свежий курс ЦБ: доллар и евро."""
    try:
        response = (client or httpx).get(CBR_URL, timeout=10)
        response.raise_for_status()
        data = response.json()
        valute = data["Valute"]

        def rate(code: str) -> float | None:
            v = valute.get(code)
            return float(v["Value"]) / float(v.get("Nominal", 1)) if v else None

        usd = rate("USD")
        if usd is None:
            raise KeyError("USD")
        return Rates(datetime.fromisoformat(data["Date"]).date(), usd, rate("EUR"))
    except (httpx.HTTPError, ValueError, KeyError, TypeError) as e:
        raise FxError(f"курс ЦБ не получен: {type(e).__name__}: {e}") from e


def _rub2(value: float) -> str:
    return f"{value:.2f}".replace(".", ",") + " ₽"


def latest(session: Session) -> FxRate | None:
    return session.scalars(select(FxRate).order_by(FxRate.day.desc()).limit(1)).first()


def sync(session: Session, today: date, client: httpx.Client | None = None) -> FxRate:
    """Загрузить курс ЦБ и сохранить; итог — в настройках и в журнале (не в Telegram).

    Ошибка — FxError (тоже записывается в журнал).
    """
    from tracker.models import NotificationLog, NotificationStatus, utcnow
    from tracker.notify.service import app_settings

    settings = app_settings(session)
    settings.fx_synced_at = utcnow()
    try:
        rates = fetch_rates(client)
    except FxError as e:
        settings.fx_error = str(e)
        session.add(
            NotificationLog(
                kind="fx_error",
                text=f"Курс ЦБ: ошибка синхронизации — {e}",
                status=NotificationStatus.LOCAL,
            )
        )
        session.flush()
        raise
    # ЦБ публикует курс заранее (в пятницу — на субботу–понедельник): считаем его сегодняшним
    day = max(rates.day, today)
    row = session.get(FxRate, day) or FxRate(day=day, usd=rates.usd)
    row.usd, row.eur, row.manual = rates.usd, rates.eur, False
    session.add(row)
    settings.fx_error = None
    text = f"Курс ЦБ синхронизирован: $ {_rub2(rates.usd)}"
    if rates.eur:
        text += f", € {_rub2(rates.eur)}"
    session.add(NotificationLog(kind="fx", text=text, status=NotificationStatus.LOCAL))
    session.flush()
    return row


def set_manual(session: Session, today: date, usd: float, eur: float | None) -> FxRate:
    """Курс, введённый вручную, — на сегодня; запись в журнал."""
    from tracker.models import NotificationLog, NotificationStatus

    row = session.get(FxRate, today) or FxRate(day=today, usd=usd)
    row.usd, row.eur, row.manual = usd, eur, True
    session.add(row)
    text = f"Курс введён вручную: $ {_rub2(usd)}" + (f", € {_rub2(eur)}" if eur else "")
    session.add(NotificationLog(kind="fx", text=text, status=NotificationStatus.LOCAL))
    session.flush()
    return row


def usd_rate(session: Session, today: date, client: httpx.Client | None = None) -> float:
    """Курс на сегодня: из базы, а если сегодня ещё не загружали — с сайта ЦБ.

    Сайт недоступен — последний известный курс; курса нет совсем — FxError.
    """
    known = latest(session)
    if known is not None and known.day >= today:
        return known.usd
    try:
        return sync(session, today, client).usd
    except FxError:
        if known is not None:
            log.warning("курс ЦБ недоступен, беру за %s", known.day)
            return known.usd
        raise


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
