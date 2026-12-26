"""Тексты сообщений в Telegram (HTML). Только форматирование — никаких отправок."""

import html
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from tracker.models import Availability, Item, Source
from tracker.notify.telegram import escape
from tracker.pricing import best_price, needs_manual, threshold_price
from tracker.rules import Event, history_min, observing, previous_price

Buttons = list[tuple[str, str]]


@dataclass
class Message:
    text: str
    buttons: Buttons
    key: str | None = None  # защита от повторной отправки того же события


def rub(kopecks: int | None) -> str:
    if kopecks is None:
        return "—"
    return f"{kopecks // 100:,}".replace(",", " ") + " ₽"


def percent_change(new: int, old: int | None) -> str:
    """26 634 → 25 768: «−3,3%»."""
    if not old:
        return ""
    value = (new - old) / old * 100
    sign = "−" if value < 0 else "+"
    return f"{sign}{abs(value):.1f}%".replace(".", ",")


def _store_button(source: Source) -> tuple[str, str]:
    return (f"Открыть {source.domain}", source.url)


def urgent_low(event: Event) -> Message:
    """🔥 Новый исторический минимум — отправляется сразу (или после тихих часов)."""
    item, source = event.item, event.source
    lines = [
        "🔥 <b>Новый исторический минимум</b>",
        f"{escape(item.name)}: <b>{rub(event.price)}</b> на {escape(source.domain)}",
        f"был {rub(event.previous)}",
    ]
    details = []
    if event.previous:
        details.append(percent_change(event.price, event.previous))
    limit = threshold_price(item)
    if limit is not None:
        details.append("ниже порога ✅" if event.price <= limit else f"порог {rub(limit)}")
    if details:
        lines[-1] += " · " + " · ".join(details)
    return Message("\n".join(lines), [_store_button(source)], key=f"low:{item.id}:{event.price}")


def source_failing(event: Event) -> Message:
    source = event.source
    text = (
        f"⚠️ <b>{escape(source.domain)}</b> не проверяется {source.fail_streak} раза подряд\n"
        f"Товар: {escape(event.item.name)}\n"
        f"Причина: {escape(source.last_error or 'неизвестно')}"
    )
    since = source.last_success_at.date().isoformat() if source.last_success_at else "never"
    return Message(text, [_store_button(source)], key=f"failing:{source.id}:{since}")


def claude_token_expiring(until: date, days_left: int) -> Message:
    """Напоминание о перевыпуске токена Claude — раз в неделю в последний месяц."""
    when = "истёк" if days_left < 0 else f"истекает через {days_left} дн."
    text = (
        f"🔑 <b>Токен Claude {when}</b> ({until:%d.%m.%Y})\n"
        "Выпустите новый: <code>claude setup-token</code>, затем обновите "
        "CLAUDE_CODE_OAUTH_TOKEN и TRACKER_CLAUDE_TOKEN_ISSUED в .env и перезапустите сервис."
    )
    return Message(text, [], key=f"claude-token:{until}:{max(days_left, -1) // 7}")


def crawl_failed(error: str, when: datetime) -> Message:
    text = f"❌ <b>Обход не выполнен</b>\n{escape(error)}"
    return Message(text, [], key=f"crawl-failed:{when:%Y-%m-%dT%H}")


def plural(n: int, one: str, few: str, many: str) -> str:
    """plural(5, "день", "дня", "дней") → «5 дней»."""
    if n % 10 == 1 and n % 100 != 11:
        word = one
    elif 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14:
        word = few
    else:
        word = many
    return f"{n} {word}"


def history_span(days: int) -> str:
    """Сколько времени есть данные: «5 дней», «3 месяца», «2 года»."""
    days = max(days, 1)
    if days < 60:
        return plural(days, "день", "дня", "дней")
    if days < 730:
        return plural(days // 30, "месяц", "месяца", "месяцев")
    return plural(days // 365, "год", "года", "лет")


def link(text: str, url: str | None) -> str:
    """Ссылка в HTML Telegram; без адреса — просто текст."""
    if not url:
        return escape(text)
    return f'<a href="{html.escape(url, quote=True)}">{escape(text)}</a>'


def brand_line(perkd_url: str | None, public_url: str | None) -> str:
    """🟩 perkd / price-tracker — ссылки на perkd и рабочий сервер трекера."""
    return f"🟩 {link('perkd', perkd_url)} / {link('price-tracker', public_url)}"


# Дерево сводки: ветки товаров и продолжение ветки категории. Отступ — неразрывные
# пробелы, чтобы Telegram не схлопывал его; у последнего товара вместо │ — тоже пробел
BRANCH, LAST, PIPE = "├── ", "└── ", "│"
INDENT = "\u00a0" * 4


def item_url(item: Item, public_url: str | None) -> str | None:
    return f"{public_url.rstrip('/')}/items/{item.id}" if public_url else None


@dataclass
class DigestLine:
    item: Item
    changed: bool
    lines: list[str]  # строки под названием: ссылка, цена с динамикой, пояснения


def _trend(price: int, before: int | None) -> str:
    """«🟢 (уменьшилась на 500 ₽)» — сначала значок, в скобках — полная информация."""
    if not before:
        return ""
    if price < before:
        return f" 🟢 (уменьшилась на {rub(before - price)})"
    if price > before:
        return f" 🔴 (увеличилась на {rub(price - before)})"
    return " ⚪ (не изменилась)"


def _digest_line(item: Item, now: datetime, public_url: str | None) -> DigestLine | None:
    best = best_price(item)
    if best is None:
        return None
    price = best.price
    previous = previous_price(item, now)
    day_ago = previous[0] if previous else None
    all_time = history_min(item, None, now + timedelta(seconds=1))
    limit = threshold_price(item)
    fresh = observing(item, now)
    manual = [s.domain for s in item.sources if needs_manual(s)]

    # Сначала текст, потом значок: текст полный, значок лишь дополняет
    lines = []
    if url := item_url(item, public_url):
        lines.append(escape(url))
    lines.append(rub(price) + _trend(price, day_ago))
    if fresh:
        lines.append(f"{escape(fresh[0].upper() + fresh[1:])} 🆕")
    if manual:
        lines.append(f"Нужен ручной ввод ({escape(', '.join(manual))}) ⚠️")
    if best.point.availability != Availability.IN_STOCK:
        lines.append("Нигде нет в наличии 😥")
    if not fresh:
        if limit is not None and price <= limit:
            lines.append(f"Ниже порога {rub(limit)} ✅")
        if all_time is not None and price <= all_time:
            lines.append("Минимум за всё время 🔥")

    changed = not fresh and (
        bool(day_ago and day_ago != price) or (limit is not None and price <= limit)
    )
    return DigestLine(item, changed, lines)


def tree(lines: list[DigestLine]) -> list[str]:
    """Товары категории ветками: ├── название, под ним │ + строки товара с одинаковым
    отступом; между товарами — пустая строка ветки. У последнего └── только на названии."""
    out = []
    for number, line in enumerate(lines):
        last = number == len(lines) - 1
        out.append(f"{LAST if last else BRANCH}<b>{escape(line.item.name)}</b>")
        lead = ("\u00a0" if last else PIPE) + INDENT
        out += [lead + text for text in line.lines]
        if not last:
            out.append(PIPE)
    return out


def digest(
    items: list[Item],
    now: datetime,
    local_date: str,
    only_changes: bool,
    heartbeat: bool,
    perkd_url: str | None = None,
    public_url: str | None = None,
) -> Message | None:
    """Ежедневная сводка деревом по категориям. None — отправлять нечего."""
    lines = [line for item in items if (line := _digest_line(item, now, public_url))]
    shown = [line for line in lines if line.changed] if only_changes else lines
    # Подробности ошибок — на странице «События»; в сводке только их число и ссылка
    errors = sum(1 for i in items for s in i.sources if needs_manual(s))
    events_url = f"{public_url.rstrip('/')}/events" if public_url else None
    errors_line = f"⚠️ Ошибок: {errors}. {link('Подробности', events_url)}" if errors else ""
    brand = brand_line(perkd_url, public_url)
    key = f"digest:{local_date}:{now:%H%M}"
    if not shown:
        if not heartbeat:
            return None  # о сломанных источниках и так приходит отдельное сообщение
        text = f"✅ Трекер работает. За сутки изменений нет ({local_date})."
        return Message("\n".join(filter(None, [brand, text, errors_line])), [], key=key)

    parts = [f"{brand}\n<b>Ежедневная сводка цен — {local_date}</b>"]
    by_category: dict[str, list[DigestLine]] = {}
    for line in shown:
        by_category.setdefault(line.item.category.name, []).append(line)
    for category, category_lines in by_category.items():
        parts.append("\n".join([f"<b>{escape(category)}</b>", *tree(category_lines)]))
    if only_changes and len(shown) < len(lines):
        hidden = len(lines) - len(shown)
        parts.append(f"<i>Без изменений: {plural(hidden, 'товар', 'товара', 'товаров')}</i>")
    if errors_line:
        parts.append(errors_line)
    return Message("\n\n".join(parts), [], key=key)


def manual_reminder(items: list[Item], local_date: str, public_url: str | None) -> Message | None:
    """Раз в день: товары, у которых обход источника не проходит и цены вручную на сегодня нет.
    Важные — первыми."""
    waiting = [(i, [s.domain for s in i.sources if needs_manual(s)]) for i in items]
    waiting = [(i, d) for i, d in waiting if d]
    if not waiting:
        return None
    waiting.sort(key=lambda w: (not w[0].critical, w[0].name.casefold()))
    rows = []
    for number, (item, domains) in enumerate(waiting):
        star = "⭐ " if item.critical else ""
        branch = LAST if number == len(waiting) - 1 else BRANCH
        rows.append(
            f"{branch}{star}<b>{link(item.name, item_url(item, public_url))}</b> — "
            f"{escape(', '.join(domains))}"
        )
    text = "\n".join(
        [
            "✍️ <b>Нужен ручной ввод</b>",
            "Обход этих магазинов не проходит — введите цену или наличие в карточке товара:",
            *rows,
        ]
    )
    return Message(text, [], key=f"manual:{local_date}")
