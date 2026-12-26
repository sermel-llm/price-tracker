"""Расчёты по ценам: последняя точка источника, лучшая цена товара, порог."""

import math
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

from tracker.models import Availability, Item, PricePoint, Source, SourceMethod, ThresholdType
from tracker.settings import get_settings


def latest_point(source: Source) -> PricePoint | None:
    """Последняя успешная (без ошибки) точка цены источника.

    Цена, введённая вручную, действует только в день ввода (по местному времени).
    """
    today = local_today()
    points = [
        p
        for p in source.prices
        if p.error is None
        and p.effective_price
        and (p.method != SourceMethod.MANUAL or _local_date(p.checked_at, _zone()) == today)
    ]
    return max(points, key=lambda p: _aware(p.checked_at), default=None)


def _zone() -> ZoneInfo:
    return ZoneInfo(get_settings().timezone)


def local_today() -> date:
    return datetime.now(_zone()).date()


def _aware(moment: datetime) -> datetime:
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


def current_point(source: Source) -> PricePoint | None:
    """Актуальная цена источника: последняя удачная точка, но не у источника с ошибкой.

    Пока последний обход источника неудачен, его старая цена устарела и в лучшую цену
    не идёт — кроме цены, введённой вручную сегодня.
    """
    shown = availability_point(source)
    if shown is not None and shown.method == SourceMethod.MANUAL and not shown.effective_price:
        return None  # сегодня вручную отмечено «нет в наличии» без цены
    point = latest_point(source)
    if point is None or not source.last_error or point.method == SourceMethod.MANUAL:
        return point
    return None


def availability_point(source: Source) -> PricePoint | None:
    """Точка, по которой показываем наличие: последняя удачная проверка или ручной ввод
    сегодня — в том числе без цены («нет в наличии, цена не указана»)."""
    manual = manual_point_today(source)
    point = latest_point(source)
    if manual is None:
        return point
    if point is None or _aware(manual.checked_at) >= _aware(point.checked_at):
        return manual
    return point


def needs_manual(source: Source) -> bool:
    """Ошибка обхода, которую сегодня ещё не закрыли ручным вводом."""
    return bool(source.enabled and source.last_error and manual_point_today(source) is None)


def manual_point_today(source: Source) -> PricePoint | None:
    """Цена, введённая вручную сегодня, если есть."""
    today = local_today()
    return next(
        (
            p
            for p in source.prices
            if p.method == SourceMethod.MANUAL and _local_date(p.checked_at, _zone()) == today
        ),
        None,
    )


def last_known_point(source: Source) -> PricePoint | None:
    """Последняя цена источника в базе за всё время — для подсказки в окне ручного ввода.

    В отличие от latest_point учитывает и старые ручные цены; сегодняшнюю ручную —
    нет (её и так видно в поле, а «предыдущая» — та, что была до неё).
    """
    today = manual_point_today(source)
    points = [p for p in source.prices if p.error is None and p.effective_price and p is not today]
    return max(points, key=lambda p: _aware(p.checked_at), default=None)


@dataclass
class BestPrice:
    price: int
    source: Source
    point: PricePoint


def best_price(item: Item) -> BestPrice | None:
    """Минимальная фактическая цена среди включённых источников в наличии.

    Подозрительные точки и устаревшие цены источников с ошибкой не участвуют.
    Если ни один источник не в наличии —
    берётся минимум среди всех (лучше показать цену, чем ничего).
    """
    candidates = []
    for source in item.sources:
        point = current_point(source)
        if source.enabled and point and not point.suspicious:
            candidates.append(BestPrice(point.effective_price, source, point))
    in_stock = [c for c in candidates if c.point.availability == Availability.IN_STOCK]
    return min(in_stock or candidates, key=lambda c: c.price, default=None)


def all_time_low(item: Item) -> BestPrice | None:
    """Исторический минимум товара: самая низкая цена в наличии за всё время."""
    points = [
        BestPrice(p.effective_price, source, p)
        for source in item.sources
        for p in source.prices
        if p.error is None
        and p.effective_price
        and not p.suspicious
        and p.availability == Availability.IN_STOCK
    ]
    return min(points, key=lambda c: (c.price, c.point.checked_at), default=None)


def threshold_price(item: Item) -> int | None:
    """Порог в копейках: цена, ниже которой товар попадает в уведомления.

    rub — абсолютная цена; percent — снижение от цены на момент сохранения порога
    (она хранится в baseline_price)
    (threshold_value в сотых долях процента: 750 = 7,5%).
    """
    if item.threshold_type is None or item.threshold_value is None:
        return None
    if item.threshold_type == ThresholdType.RUB:
        return item.threshold_value
    if item.baseline_price is None:
        return None
    raw = item.baseline_price * (10000 - item.threshold_value) / 10000
    return round(raw / 100) * 100  # до целых рублей: копейки в пороге не нужны


def daily_minimums(item: Item, timezone: str, today: date | None = None) -> list[dict]:
    """Минимальная цена товара «по рынку» за каждый день (местное время) и где она была.

    Учитываются все удачные проверки всех включённых источников за день. Если у магазина
    в этот день удачных проверок не было (обход ещё впереди или не запускался), берётся
    его последняя цена — пока после неё не было ошибки обхода (как у текущей цены).
    Иначе утром одна ручная цена становилась «минимумом дня», хотя другой магазин со
    вчерашнего вечера дешевле. Ручная цена действует только в день ввода и не
    переносится. Если в какой-то день товара нигде не было в наличии — берётся минимум
    среди всех (с пометкой). Подозрительные точки не участвуют.

    Дни без проверок (расписание не запускалось) заполняются перенесённой ценой, и
    линия доходит до сегодняшнего дня, пока цена действует.
    """
    return [day["min"] for day in _market_days(item, timezone, today) if day["min"]]


def _market_days(item: Item, timezone: str, today: date | None) -> list[dict]:
    """По каждому дню от первой цены до сегодня: минимум по рынку и цена каждого магазина."""
    tz = ZoneInfo(timezone)
    # по магазину: день → удачные точки этого дня; и все точки по времени (для переноса)
    per_source: dict[Source, tuple[dict[date, list[PricePoint]], list[PricePoint]]] = {}
    for source in item.sources:
        if not source.enabled:
            continue
        days: dict[date, list[PricePoint]] = defaultdict(list)
        for point in source.prices:
            if point.error is None and point.effective_price and not point.suspicious:
                days[_local_date(point.checked_at, tz)].append(point)
        per_source[source] = (days, sorted(source.prices, key=lambda p: _aware(p.checked_at)))

    def carried(points: list[PricePoint], day: date) -> PricePoint | None:
        """Последняя цена магазина к концу дня day, если после неё не было ошибки."""
        last = None
        for point in points:
            if _local_date(point.checked_at, tz) > day:
                break
            if point.error is not None:
                last = None  # обход сломался — старая цена больше не текущая
            elif (
                point.effective_price
                and not point.suspicious
                and point.method != SourceMethod.MANUAL
            ):
                last = point
        return last

    seen = sorted({day for days, _ in per_source.values() for day in days})
    if not seen:
        return []
    today = today or datetime.now(tz).date()
    last_day = max(seen[-1], today)
    result = []
    day = seen[0]
    while day <= last_day:
        entries: list[tuple[PricePoint, Source]] = []
        stores: dict[Source, float] = {}
        for source, (days, points) in per_source.items():
            if day in days:
                todays = days[day]
                entries.extend((p, source) for p in todays)
                stores[source] = min(p.effective_price for p in todays) / 100
            elif (point := carried(points, day)) is not None:
                entries.append((point, source))
                stores[source] = point.effective_price / 100
        minimum = None
        if entries:
            in_stock = [e for e in entries if e[0].availability == Availability.IN_STOCK]
            point, source = min(in_stock or entries, key=lambda e: e[0].effective_price)
            minimum = {
                "date": day.isoformat(),
                "price": point.effective_price / 100,
                "store": source.domain,
                "in_stock": bool(in_stock),
            }
        result.append({"date": day, "min": minimum, "stores": stores})
        day += timedelta(days=1)
    return result


def domain_key(source: Source) -> tuple:
    """Порядок источников: по алфавиту, сначала латинские домены, затем кириллические."""
    name = source.domain.lower()
    return (not name[:1].isascii(), name, source.id or 0)


def market_average(item: Item) -> tuple[int, int] | None:
    """Средняя цена по рынку: среднее всех удачных цен в наличии (и ручных) всех источников
    (копейки, с округлением вверх до рубля) и за сколько дней есть данные."""
    points = [
        p
        for s in item.sources
        if s.enabled
        for p in s.prices
        if p.error is None
        and p.effective_price
        and not p.suspicious
        and p.availability == Availability.IN_STOCK
    ]
    if not points:
        return None
    mean = sum(p.effective_price for p in points) / len(points)
    tz = _zone()
    days = {_local_date(p.checked_at, tz) for p in points}
    return math.ceil(mean / 100) * 100, (max(days) - min(days)).days + 1


def chart_data(item: Item, timezone: str, today: date | None = None) -> dict:
    """Данные графика: дневной минимум по рынку, цены магазинов, порог, базовая цена (₽)."""
    limit = threshold_price(item)
    market = [d for d in _market_days(item, timezone, today) if d["min"]]
    shown = [
        s
        for s in sorted(item.sources, key=domain_key)
        if s.enabled and any(s in d["stores"] for d in market)
    ]
    # Две ссылки одного магазина различаются номером: nix.ru (1), nix.ru (2)
    counts = defaultdict(int)
    for s in shown:
        counts[s.domain] += 1
    seen: dict[str, int] = defaultdict(int)
    stores = []
    for s in shown:
        seen[s.domain] += 1
        label = f"{s.domain} ({seen[s.domain]})" if counts[s.domain] > 1 else s.domain
        stores.append({"id": s.id, "domain": label, "prices": [d["stores"].get(s) for d in market]})
    return {
        "days": [d["min"] for d in market],
        "stores": stores,
        "threshold": limit / 100 if limit else None,
        "baseline": item.baseline_price / 100 if item.baseline_price else None,
    }


def _local_date(moment: datetime, tz: ZoneInfo) -> date:
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return moment.astimezone(tz).date()
