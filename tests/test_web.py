from datetime import datetime
from pathlib import Path

import pytest
import respx
from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker

from tracker.app import app, format_rub, get_session
from tracker.db import Base, make_engine
from tracker.models import Category, Item, NotificationLog


@pytest.fixture
def client(tmp_path):
    # Отдельная БД-файл на каждый тест: TestClient работает в другом потоке
    engine = make_engine(f"sqlite:///{tmp_path / 'test.db'}")
    Base.metadata.create_all(engine)
    TestSession = sessionmaker(bind=engine, expire_on_commit=False)
    with TestSession() as session:
        session.add(Item(name="SSD Samsung 9100 Pro", category=Category(name="Накопители")))
        session.commit()

    def override():
        with TestSession() as session:
            yield session

    app.dependency_overrides[get_session] = override
    yield TestClient(app)
    app.dependency_overrides.clear()


def test_index_lists_items(client):
    response = client.get("/")
    assert response.status_code == 200
    assert "Накопители" in response.text
    assert "SSD Samsung 9100 Pro" in response.text


def test_create_category_and_item(client):
    response = client.post("/categories", data={"name": "  Память  "})
    assert response.status_code == 200  # TestClient сам прошёл по редиректу на /
    assert "Память" in response.text

    client.post("/categories", data={"name": "Память"})  # дубль игнорируется
    assert client.get("/").text.count("<h2>Память</h2>") == 1


def test_create_item(client):
    response = client.post("/items", data={"name": "Crucial 16GB", "category_id": 1})
    assert "Crucial 16GB" in response.text


def test_empty_name_rejected(client):
    assert client.post("/categories", data={"name": ""}).status_code == 422


def test_item_page(client):
    response = client.get("/items/1")
    assert response.status_code == 200
    assert "SSD Samsung 9100 Pro" in response.text
    assert "Накопители" in response.text


def test_item_not_found(client):
    assert client.get("/items/999").status_code == 404


def test_delete_item(client):
    response = client.post("/items/1/delete")
    assert "SSD Samsung 9100 Pro" not in response.text
    assert client.get("/items/1").status_code == 404


KNS = "https://www.kns.ru/product/ssd/"
KNS_HTML = (Path(__file__).parent / "fixtures" / "kns_1.html").read_text(encoding="utf-8")


@respx.mock
def test_add_source_scans_and_sets_baseline(client):
    respx.get(KNS).respond(200, text=KNS_HTML)
    response = client.post("/items/1/sources", data={"url": KNS})
    assert response.status_code == 200
    page = response.text
    assert "kns.ru" in page
    assert "36 518 ₽" in page  # обычная цена зачёркнута
    assert "33 198 ₽" in page  # цена со скидкой — она же базовая
    assert "в наличии" in page


@respx.mock
def test_add_source_failure_is_not_saved(client):
    respx.get(KNS).respond(403)
    response = client.post("/items/1/sources", data={"url": KNS})
    assert response.status_code == 400
    assert "HTTP 403" in response.text
    assert "Пока нет источников" in response.text


@respx.mock
def test_duplicate_source_rejected(client):
    respx.get(KNS).respond(200, text=KNS_HTML)
    client.post("/items/1/sources", data={"url": KNS})
    response = client.post("/items/1/sources", data={"url": KNS})
    assert "уже добавлена" in response.text


def test_bad_url_rejected(client):
    response = client.post("/items/1/sources", data={"url": "kns.ru/x"})
    assert "http://" in response.text


@respx.mock
def test_delete_source(client):
    respx.get(KNS).respond(200, text=KNS_HTML)
    client.post("/items/1/sources", data={"url": KNS})
    response = client.post("/sources/1/delete")
    assert "Пока нет источников" in response.text


def test_format_rub():
    assert format_rub(1299000) == "12 990 ₽"
    assert format_rub(129950) == "1 299,50 ₽"
    assert format_rub(None) == "—"


def test_threshold_settings(client):
    response = client.post(
        "/items/1/settings",
        data={"threshold_type": "percent", "threshold_value": "7,5", "in_digest": "true"},
    )
    assert response.status_code == 200
    assert 'value="7,5"' in response.text

    data = {"threshold_type": "rub", "threshold_value": "25 000"}
    response = client.post("/items/1/settings", data=data)
    assert "25 000 ₽ или ниже" in response.text
    assert "Отслеживается" in response.text  # без поля in_digest отслеживание не меняется


def test_threshold_settings_validation(client):
    data = {"threshold_type": "percent", "threshold_value": "150"}
    response = client.post("/items/1/settings", data=data)
    assert response.status_code == 400
    assert "от 0 до 100" in response.text


@respx.mock
def test_index_shows_best_price(client):
    respx.get(KNS).respond(200, text=KNS_HTML)
    client.post("/items/1/sources", data={"url": KNS})
    page = client.get("/").text
    assert "33 198 ₽" in page
    assert "kns.ru" in page


def test_format_local():
    from tracker.app import format_local

    assert format_local(datetime(2026, 11, 30, 10, 46)) == "30.11 13:46"  # UTC → Москва
    assert format_local(None) == "—"


def test_format_percent():
    from tracker.app import format_percent

    assert format_percent(750) == "7,5"
    assert format_percent(1000) == "10"


@respx.mock
def test_item_page_has_chart(client):
    assert "График появится" in client.get("/items/1").text
    respx.get(KNS).respond(200, text=KNS_HTML)
    page = client.post("/items/1/sources", data={"url": KNS}).text
    assert 'id="price-chart"' in page
    assert client.get("/static/chart.umd.min.js").status_code == 200


SETTINGS_FORM = {
    "crawl_times": "8:00, 20:00,14:00",
    "digest_times": "20:30",
    "quiet_start": "23:00",
    "quiet_end": "08:00",
    "llm_daily_limit": "5",
    "heartbeat": "true",
}


def test_settings_defaults(client):
    page = client.get("/settings").text
    assert 'value="08:00, 14:00, 20:00"' in page
    assert 'value="20"' in page


def test_settings_save_normalizes_times(client):
    page = client.post("/settings", data=SETTINGS_FORM).text
    assert "Сохранено" in page
    assert 'value="08:00, 14:00, 20:00"' in page
    assert 'value="5"' in page
    assert page.count("checked") == 1  # heartbeat включён, «только изменения» — нет


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("crawl_times", "25:00", "время обходов"),
        ("digest_times", "вечером", "время сводки"),
        ("quiet_start", "23:00, 01:00", "тихие часы"),
    ],
)
def test_settings_validation(client, field, value, message):
    response = client.post("/settings", data={**SETTINGS_FORM, field: value})
    assert response.status_code == 400
    assert message in response.text
    assert 'value="08:00, 14:00, 20:00"' in client.get("/settings").text  # ничего не сохранилось


def test_crawl_button(client, monkeypatch):
    calls = []
    monkeypatch.setattr("tracker.app.run_crawl_in_background", lambda *a: calls.append(a))
    page = client.post("/crawl").text
    assert calls == [()]
    assert "Обновить сейчас" in page


def test_export_import_via_web(client):
    client.post("/items/1/settings", data={"threshold_type": "rub", "threshold_value": "25000"})
    response = client.get("/export.toml")
    assert response.status_code == 200
    assert "attachment" in response.headers["content-disposition"]
    assert 'threshold = "25000"' in response.text

    text = response.text.replace("SSD Samsung 9100 Pro", "SSD Новый")
    files = {"file": ("items.toml", text.encode(), "application/toml")}
    page = client.post("/import", files=files).text
    assert "новых товаров 1" in page
    assert "SSD Новый" in client.get("/").text


def test_import_error_rolls_back(client):
    bad = (
        '[[item]]\nname = "X"\ncategory = "Импортная"\nthreshold = "1000"\n\n'
        '[[item]]\nname = "Y"\ncategory = "Z"\nthreshold = "abc"'
    )
    page = client.post("/import", files={"file": ("x.toml", bad.encode())}).text
    assert "Импорт не выполнен" in page
    assert "Импортная" not in client.get("/").text  # первый товар тоже не сохранился


def test_delete_empty_category(client):
    client.post("/categories", data={"name": "Пустая"})
    assert "Категория пустая." in client.get("/").text
    page = client.post("/categories/2/delete").text
    assert "<h2>Пустая</h2>" not in page and "<h2>Накопители</h2>" in page


@respx.mock
def test_add_source_cleans_url(client):
    respx.get(KNS).respond(200, text=KNS_HTML)
    page = client.post("/items/1/sources", data={"url": KNS + "?utm_source=google#top"}).text
    assert f'href="{KNS}"' in page


def test_telegram_test_button_without_token(client, monkeypatch):
    from tracker.settings import get_settings

    monkeypatch.setenv("TRACKER_TELEGRAM_BOT_TOKEN", "")
    get_settings.cache_clear()
    try:
        page = client.get("/settings").text
        assert "Бот не настроен" in page
        page = client.post("/settings/telegram-test").text
        assert "не настроен" in page
    finally:
        get_settings.cache_clear()


def test_version_in_footer(client):
    from tracker import __version__

    assert f"price-tracker {__version__}" in client.get("/").text


def test_add_source_offers_claude_when_parser_fails(client, monkeypatch):
    from tracker.llm import parse_reply

    url = "https://shop.example/p/1"
    page = "<html><body>Цена 4 990 ₽</body></html>"

    class Fake:
        available = True

        def __init__(self, session):
            pass

        def __call__(self, u, h):
            return parse_reply('{"regular_price": 4990}')

    monkeypatch.setattr("tracker.app.Extractor", Fake)
    client.post("/categories", data={"name": "Инструмент"})
    client.post("/items", data={"name": "Дрель", "category_id": 1})
    with respx.mock:
        respx.get(url).respond(200, text=page)
        r = client.post("/items/1/sources", data={"url": url})
        assert "Попробовать через Claude" in r.text
        r = client.post("/items/1/sources", data={"url": url, "use_llm": "true"})
    assert r.status_code == 200
    page_html = client.get("/items/1").text
    assert (
        'title="Цену извлекает Claude (так настроено у источника)"' in page_html
        and format_rub(499000) in page_html
    )


def test_settings_shows_claude_status(client):
    assert "Claude не подключён" in client.get("/settings").text


def test_style_assets_are_served(client):
    for path in ("/static/perkd.css", "/static/icons.svg", "/static/fonts/Geist-Variable.woff2"):
        assert client.get(path).status_code == 200, path
    page = client.get("/").text
    assert "/static/perkd.css" in page and 'href="/static/icons.svg?v=' in page


def test_events_page_and_journal(client):
    from tracker.app import journal_text
    from tracker.models import NotificationLog

    urgent = NotificationLog(
        kind="urgent", key="k1", text="🔥 <b>Новый исторический минимум</b>\nSSD: <b>25 768 ₽</b>"
    )
    digest = NotificationLog(kind="digest", key="k2", text="📊 <b>Сводка цен — 30.11</b>\n\nSSD")
    assert journal_text(urgent) == "Новый исторический минимум · SSD: 25 768 ₽"
    assert journal_text(digest) == "Сводка цен — 30.11"
    assert client.get("/events").status_code == 200
    assert "Сообщений пока не было" in client.get("/events").text


def test_format_delta():
    from tracker.app import delta_percent, format_delta

    assert format_delta(delta_percent(2576800, 2663400)) == "−3,3%"
    assert format_delta(delta_percent(110, 100)) == "+10,0%"
    assert format_delta(delta_percent(None, 100)) == "—"


def test_favicon_is_public(client):
    assert client.get("/favicon.ico").headers["content-type"] == "image/vnd.microsoft.icon"
    assert client.get("/static/favicon.svg").status_code == 200
    assert 'rel="icon"' in client.get("/").text


def test_index_columns_and_trend(client):
    from tracker.app import trend

    client.post("/categories", data={"name": "ПК"})
    page = client.get("/").text
    for column in ["Текущая цена", "Динамика", "Ист. минимум", "Отслеживание", "Ошибки"]:
        assert column in page or "В категории пока нет товаров" in page
    assert 'class="badge ok"' in trend(-2.6) and "2,6%" in trend(-2.6)
    assert 'class="badge err"' in trend(18.4) and "trending-up" in trend(18.4)
    assert "faint" in trend(None)


def test_track_toggle(client):
    page = client.post("/items/1/track", data={"on": "false"}, follow_redirects=True).text
    assert "Отслеживать" in page and 'action="/items/1/settings"' not in page
    page = client.post("/items/1/track", data={"on": "true"}, follow_redirects=True).text
    assert "Отслеживается" in page and "Цена не выше" in page


def test_settings_panels_and_claude_limit(client, monkeypatch, tmp_path):
    from datetime import date, timedelta

    from tracker import backup
    from tracker.settings import get_settings

    page = client.get("/settings").text
    for panel in ['id="schedule"', 'id="toml"', 'id="telegram"', 'id="claude"', 'id="github"']:
        assert panel in page
    assert page.index('id="schedule"') < page.index('id="toml"') < page.index('id="telegram"')

    page = client.post("/settings/llm", data={"llm_daily_limit": "7"}, follow_redirects=True).text
    assert "из 7" in page or 'value="7"' in page

    issued = date.today() - timedelta(days=350)
    monkeypatch.setenv("TRACKER_CLAUDE_TOKEN_ISSUED", issued.isoformat())
    monkeypatch.setenv("TRACKER_BACKUP_GIT_REMOTE", "git@github.com:me/data.git")
    get_settings.cache_clear()
    settings = get_settings()
    settings.backup_dir.mkdir(parents=True, exist_ok=True)
    backup.write_git_status(settings, ok=True)
    backup.write_git_status(settings, ok=False, error="git push: denied")
    status = backup.read_git_status(settings)
    assert status["ok"] is False and status["last_ok_at"] is not None
    page = client.get("/settings").text
    assert "git@github.com:me/data.git" in page and "git push: denied" in page


def test_journal_skips_brand_line():
    from tracker.app import journal_text

    row = NotificationLog(
        kind="digest",
        text='🟩 <a href="x">perkd</a> / price-tracker\n<b>Ежедневная сводка цен — 05.12</b>',
    )
    assert journal_text(row) == "Ежедневная сводка цен — 05.12"


def test_empty_threshold_value_clears_threshold(client):
    client.post("/items/1/settings", data={"threshold_type": "rub", "threshold_value": "25 000"})
    page = client.post(
        "/items/1/settings",
        data={"threshold_type": "rub", "threshold_value": " "},
        follow_redirects=True,
    ).text
    assert "Порог не задан" in page


def test_percent_threshold_from_price_at_save(client):
    from tracker.models import Availability, PricePoint, Source
    from tracker.pricing import threshold_price

    session = next(app.dependency_overrides[get_session]())  # тестовая БД, не настоящая
    item = session.get(Item, 1)
    source = Source(url="https://kns.ru/x", domain="kns.ru")
    source.prices.append(PricePoint(effective_price=2576800, availability=Availability.IN_STOCK))
    item.sources.append(source)
    item.baseline_price = 2663400  # старая «базовая» не должна влиять
    session.commit()

    client.post("/items/1/settings", data={"threshold_type": "percent", "threshold_value": "10"})
    page = client.get("/items/1").text
    assert "от 25 768 ₽ на момент сохранения" in page.replace("\xa0", " ")
    assert "базов" not in page.lower()
    session.expire_all()
    assert threshold_price(session.get(Item, 1)) == 2319100  # 25 768 − 10% ≈ 23 191


def test_empty_token_date_means_not_set(monkeypatch):
    from tracker.settings import Settings

    monkeypatch.setenv("TRACKER_CLAUDE_TOKEN_ISSUED", "")
    assert Settings().claude_token_issued is None


def _broken_source(client):
    from tracker.models import Availability, PricePoint, Source

    session = next(app.dependency_overrides[get_session]())  # тестовая БД
    item = session.get(Item, 1)
    ok = Source(url="https://ok.ru/x", domain="ok.ru")
    ok.prices.append(PricePoint(effective_price=3000000, availability=Availability.IN_STOCK))
    broken = Source(url="https://dns.ru/x", domain="dns.ru", last_error="HTTP 401", fail_streak=3)
    item.sources += [ok, broken]
    session.commit()
    return session, broken.id


def test_manual_price_counts_in_best_and_replaces_same_day(client):
    from tracker.models import PricePoint, SourceMethod
    from tracker.pricing import best_price

    session, source_id = _broken_source(client)
    page = client.get("/items/1").text
    assert f'action="/sources/{source_id}/manual"' in page  # поле только у источника с ошибкой
    assert page.count('<div popover id="manual-') == 1 and "Добавить вручную" in page

    client.post(f"/sources/{source_id}/manual", data={"price": "28 990"})
    client.post(f"/sources/{source_id}/manual", data={"price": "27 500"})  # тот же день — замена
    session.expire_all()
    manual = session.query(PricePoint).filter_by(method=SourceMethod.MANUAL).all()
    assert [p.effective_price for p in manual] == [2750000]
    best = best_price(session.get(Item, 1))
    assert best.price == 2750000 and best.source.domain == "dns.ru"
    page = client.get("/items/1").text
    assert "Введено вручную" in page and 'value="27 500"' in page.replace("\xa0", " ")


def test_manual_price_validation_and_expiry(client, monkeypatch):
    from datetime import timedelta

    from tracker import pricing

    session, source_id = _broken_source(client)
    response = client.post(f"/sources/{source_id}/manual", data={"price": "abc"})
    assert response.status_code == 400 and "укажите цену" in response.text

    client.post(f"/sources/{source_id}/manual", data={"price": "1 000"})
    session.expire_all()
    assert pricing.best_price(session.get(Item, 1)).price == 100000
    tomorrow = pricing.local_today() + timedelta(days=1)
    monkeypatch.setattr(pricing, "local_today", lambda: tomorrow)
    session.expire_all()
    assert (
        pricing.best_price(session.get(Item, 1)).price == 3000000
    )  # вчерашняя ручная не действует


def test_manual_price_can_be_deleted(client):
    from tracker.pricing import best_price

    session, source_id = _broken_source(client)
    client.post(f"/sources/{source_id}/manual", data={"price": "1 000"})
    assert f"/sources/{source_id}/manual/delete" in client.get("/items/1").text
    client.post(f"/sources/{source_id}/manual/delete")
    session.expire_all()
    assert best_price(session.get(Item, 1)).price == 3000000


def test_crawl_item_and_category(client, monkeypatch):
    calls = []
    monkeypatch.setattr("tracker.app.run_crawl_in_background", lambda *a: calls.append(a))
    client.post("/items/1/crawl")
    client.post("/categories/1/crawl")
    assert calls == [
        ({1}, "товара «SSD Samsung 9100 Pro»", "item:1"),
        ({1}, "категории «Накопители»", "category:1"),
    ]
    assert client.post("/categories/99/crawl").status_code == 404


def test_crawl_status(client):
    status = client.get("/crawl/status").json()
    assert status["running"] is False
    assert {"done", "total", "scope", "key", "finished_ago"} <= status.keys()


def test_rename_item_and_category(client):
    client.post("/items/1/rename", data={"name": "  SSD 9100 Pro 2TB "})
    client.post("/items/1/rename", data={"name": "   "})  # пустое — без изменений
    assert '<h1 title="SSD 9100 Pro 2TB">SSD 9100 Pro 2TB</h1>' in client.get("/items/1").text

    client.post("/categories", data={"name": "Память"})
    client.post("/categories/1/rename", data={"name": "Память"})  # занято — без изменений
    client.post("/categories/1/rename", data={"name": "SSD"})
    page = client.get("/").text
    assert "<h2>SSD</h2>" in page and "<h2>Память</h2>" in page


def test_item_image_upload_and_delete(client):
    from test_images import png

    assert client.get("/items/1/image").status_code == 404
    client.post("/items/1/image", files={"file": ("a.png", png(), "image/png")})
    response = client.get("/items/1/image")
    assert response.status_code == 200 and response.headers["content-type"] == "image/webp"
    assert (
        client.get(
            "/items/1/image", headers={"If-None-Match": response.headers["etag"]}
        ).status_code
        == 304
    )
    assert "/items/1/image?v=" in client.get("/").text  # миниатюра в списке

    page = client.post("/items/1/image", files={"file": ("a.png", b"oops", "image/png")}).text
    assert "это не картинка" in page

    client.post("/items/1/image/delete")
    assert client.get("/items/1/image").status_code == 404


def test_manual_price_popover_suggests_previous_price(client):
    from tracker.models import PricePoint, Source

    session = next(app.dependency_overrides[get_session]())
    source = Source(item_id=1, url="https://www.dns-shop.ru/p/", domain="dns-shop.ru", enabled=True)
    source.last_error = "HTTP 401"
    session.add(source)
    session.add(
        PricePoint(
            source=source,
            checked_at=datetime(2026, 12, 1),
            regular_price=2599900,
            effective_price=2599900,
        )
    )
    session.commit()
    page = client.get("/items/1").text
    assert "autofocus" in page
    assert "Предыдущая цена: <strong>25 999 ₽</strong></span>" in page
    assert "f.value = '25 999'" in page


def test_only_running_scope_button_spins(client, monkeypatch):
    import tracker.crawl as crawl_module

    monkeypatch.setattr("tracker.app.is_crawl_running", lambda: True)
    monkeypatch.setattr(crawl_module, "progress", crawl_module.Progress(key="category:1"))
    page = client.get("/").text
    assert 'class="btn ghost sm spinning" data-crawl-btn="category:1"' in page
    assert 'class="btn primary" data-crawl-btn="all" disabled' in page


@respx.mock
def test_add_source_without_check_when_shop_blocks(client):
    url = "https://www.onlinetrade.ru/catalogue/ps5-1.html"
    respx.get(url).respond(403)
    page = client.post("/items/1/sources", data={"url": url}).text
    assert "Добавить без проверки" in page

    response = client.post(
        "/items/1/sources",
        data={"url": url, "manual": "true", "reason": "HTTP 403: сайт блокирует запросы"},
        follow_redirects=False,
    )
    assert response.status_code == 303 and "?enter=" in response.headers["location"]
    page = client.get("/items/1").text
    assert "onlinetrade.ru" in page and "HTTP 403: сайт блокирует запросы" in page
    assert "Добавить вручную" in page


def test_manual_price_with_availability(client):
    from tracker.models import PricePoint, Source

    session = next(app.dependency_overrides[get_session]())
    source = Source(item_id=1, url="https://www.mvideo.ru/p/1", domain="mvideo.ru", enabled=True)
    source.last_error = "капча"
    session.add(source)
    session.commit()
    client.post(
        f"/sources/{source.id}/manual", data={"price": "97 778", "availability": "out_of_stock"}
    )
    session.expire_all()
    point = session.query(PricePoint).filter_by(source_id=source.id).one()
    assert point.availability == "out_of_stock" and point.effective_price == 9777800
    page = client.get("/items/1").text
    assert 'title="Введено вручную, действует сегодня">Нет в наличии</span>' in page
    assert 'value="out_of_stock" checked' in page  # окно помнит выбранное наличие


def test_category_collapse_and_order(client):
    client.post("/categories", data={"name": "Память"})
    client.post("/categories", data={"name": "Видеокарты"})  # новые — в конец, не по алфавиту
    page = client.get("/").text
    assert (
        page.index("<h2>Накопители</h2>")
        < page.index("<h2>Память</h2>")
        < page.index("<h2>Видеокарты</h2>")
    )
    client.post("/categories/3/move", data={"direction": "up"})
    page = client.get("/").text
    assert page.index("<h2>Видеокарты</h2>") < page.index("<h2>Память</h2>")
    client.post("/categories/1/move", data={"direction": "up"})  # уже первая — без изменений
    page = client.get("/").text
    assert page.index("<h2>Накопители</h2>") < page.index("<h2>Видеокарты</h2>")

    client.post("/categories/1/collapse", data={"collapsed": "true"})
    assert 'class="card panel category collapsed" id="category-1"' in client.get("/").text
    client.post("/categories/1/collapse", data={"collapsed": "false"})
    assert 'class="card panel category" id="category-1"' in client.get("/").text


def test_bulk_tracking_and_critical(client):
    client.post("/items", data={"name": "RAM", "category_id": 1})
    client.post("/items/track-bulk", data={"item_ids": ["1", "2"]})  # без on — отключить
    page = client.get("/").text
    assert page.count('data-track="off"') == 2
    client.post("/items/track-bulk", data={"item_ids": ["2"], "on": "true"})
    page = client.get("/").text
    assert page.count('data-track="off"') == 1 and page.count('data-track="on"') == 1

    client.post("/items/1/critical", data={"on": "true"})
    assert 'class="critical"' in client.get("/").text.split('data-item="1"')[1][:80]
    client.post("/items/1/critical")
    assert 'class="critical"' not in client.get("/").text.split('data-item="1"')[1][:80]


def test_toml_keeps_critical_flag(client):
    client.post("/items/1/critical", data={"on": "true"})
    assert "critical = true" in client.get("/export.toml").text


def test_delete_category_with_items(client):
    from tracker.models import Item, Source

    session = next(app.dependency_overrides[get_session]())
    session.add(Source(item_id=1, url="https://www.kns.ru/x/", domain="kns.ru", enabled=True))
    session.commit()
    page = client.get("/").text
    assert "по всем товарам категории (1 товар)" in page  # окно подтверждения называет число
    client.post("/categories/1/delete")
    session.expire_all()
    assert session.query(Item).count() == 0 and session.query(Source).count() == 0
    assert "<h2>Накопители</h2>" not in client.get("/").text


def test_critical_items_first_alphabetically(client):
    for name in ("Яблоко", "Банан", "Апельсин"):
        client.post("/items", data={"name": name, "category_id": 1})
    client.post("/items/2/critical", data={"on": "true"})  # Яблоко
    client.post("/items/3/critical", data={"on": "true"})  # Банан
    page = client.get("/").text
    order = [page.index(f'data-item="{i}"') for i in (3, 2, 1, 4)]
    assert order == sorted(order)  # Банан, Яблоко (важные по алфавиту), затем SSD, Апельсин


def test_bulk_critical_and_delete(client):
    from tracker.models import Item

    client.post("/items", data={"name": "RAM", "category_id": 1})
    client.post("/items", data={"name": "CPU", "category_id": 1})
    client.post("/items/critical-bulk", data={"item_ids": ["1", "2"], "on": "true"})
    session = next(app.dependency_overrides[get_session]())
    assert [i.critical for i in session.query(Item).order_by(Item.id)] == [True, True, False]
    client.post("/items/delete-bulk", data={"item_ids": ["2", "3"]})
    session.expire_all()
    assert [i.id for i in session.query(Item)] == [1]


def test_background_actions_return_page(client):
    headers = {"X-Return": "page"}
    response = client.post(
        "/categories", data={"name": "Фон"}, headers=headers, follow_redirects=False
    )
    assert response.status_code == 200 and "<h2>Фон</h2>" in response.text
    response = client.post(
        "/items",
        data={"name": "Фоновый товар", "category_id": 2},
        headers=headers,
        follow_redirects=False,
    )
    assert response.status_code == 200 and "Фоновый товар" in response.text
    response = client.post("/categories/2/delete", headers=headers, follow_redirects=False)
    assert response.status_code == 200 and "<h2>Фон</h2>" not in response.text
    assert (
        client.post("/categories", data={"name": "Обычный"}, follow_redirects=False).status_code
        == 303
    )


def test_manual_out_of_stock_without_price(client):
    """Нет в наличии, цена не указана: магазин выпадает из лучшей цены, ошибка закрыта."""
    from tracker.models import PricePoint
    from tracker.pricing import best_price, needs_manual

    session, source_id = _broken_source(client)
    assert "badge err" in client.get("/").text  # ошибка видна на главной
    response = client.post(f"/sources/{source_id}/manual", data={"price": ""})
    assert response.status_code == 400 and "укажите цену" in response.text  # в наличии — нужна
    client.post(f"/sources/{source_id}/manual", data={"price": "", "availability": "out_of_stock"})
    session.expire_all()
    point = session.query(PricePoint).filter_by(source_id=source_id).one()
    assert point.effective_price is None and point.availability == "out_of_stock"
    item = session.get(Item, 1)
    assert best_price(item).source.domain == "ok.ru"
    assert not any(needs_manual(s) for s in item.sources)
    assert "badge err" not in client.get("/").text  # счётчик ошибок снят
    page = client.get("/items/1").text
    assert 'title="Введено вручную, действует сегодня">Нет в наличии</span>' in page
    assert 'title="Введено вручную: цена не указана">—</span>' in page
    # «0 ₽» при «Нет в наличии» — то же, что пустая цена
    client.post(f"/sources/{source_id}/manual", data={"price": "0", "availability": "out_of_stock"})
    session.expire_all()
    point = session.query(PricePoint).filter_by(source_id=source_id).one()
    assert point.effective_price is None


def test_claude_price_availability_can_be_corrected(client):
    """У цены, которую нашёл Claude, наличие правится вручную — до следующей проверки."""
    from tracker.models import Availability, PricePoint, Source, SourceMethod
    from tracker.pricing import best_price

    session = next(app.dependency_overrides[get_session]())
    source = Source(item_id=1, url="https://shop.ru/x", domain="shop.ru", method=SourceMethod.LLM)
    source.prices.append(
        PricePoint(
            effective_price=2000000,
            regular_price=2000000,
            availability=Availability.IN_STOCK,
            method=SourceMethod.LLM,
        )
    )
    session.add(source)
    session.commit()
    page = client.get("/items/1").text
    assert f'action="/sources/{source.id}/manual"' in page and 'value="20 000"' in page.replace(
        "\xa0", " "
    )
    client.post(f"/sources/{source.id}/manual", data={"price": "", "availability": "out_of_stock"})
    session.expire_all()
    assert (
        best_price(session.get(Item, 1)) is None
        or best_price(session.get(Item, 1)).source.domain != "shop.ru"
    )
    assert (
        'title="Введено вручную, действует сегодня">Нет в наличии</span>'
        in client.get("/items/1").text
    )


def test_item_page_average_and_history(client):
    from tracker.models import Availability, PricePoint, Source

    session = next(app.dependency_overrides[get_session]())  # тестовая БД
    item = session.get(Item, 1)
    source = Source(url="https://a.ru/1", domain="a.ru")
    source.prices += [
        PricePoint(
            effective_price=1000000, regular_price=1000000, availability=Availability.IN_STOCK
        ),
        PricePoint(error="капча"),
    ]
    item.sources.append(source)
    session.commit()
    page = client.get("/items/1").text.replace("\xa0", " ")
    assert "Средняя цена" in page and "за 1 день · цены в наличии" in page
    assert f'id="history-{source.id}"' in page and "капча" in page


def test_archive_item_and_source(client):
    from tracker.models import Availability, PricePoint, Source

    session = next(app.dependency_overrides[get_session]())  # тестовая БД
    item = session.get(Item, 1)
    source = Source(url="https://a.ru/1", domain="a.ru")
    source.prices.append(PricePoint(effective_price=500000, availability=Availability.IN_STOCK))
    item.sources.append(source)
    session.commit()

    client.post(f"/sources/{source.id}/archive", data={"on": "true"})
    session.expire_all()
    assert source.enabled is False
    page = client.get("/items/1").text
    assert "В архиве · 1" in page

    client.post(f"/sources/{source.id}/archive")
    session.expire_all()
    assert source.enabled is True

    client.post("/items/1/archive", data={"on": "true"})
    home = client.get("/").text
    assert "Архив" in home and "не проверяются, без уведомлений" in home
    assert "Товар в архиве" in client.get("/items/1").text
    client.post("/items/archive-bulk", data={"item_ids": ["1"]})
    client.post("/items/1/archive", data={"back": "home"})
    session.expire_all()
    assert session.get(Item, 1).archived is False


def test_changelog_and_help_pages(client):
    from tracker import __version__

    page = client.get("/changelog").text
    assert f'id="v{__version__}"' in page and "установлена" in page
    assert 'href="/changelog"' in client.get("/").text  # версия внизу — ссылка на журнал
    help_page = client.get("/help").text
    assert "Ошибки и ручной ввод" in help_page and 'class="on">Помощь' in help_page


@respx.mock
def test_amazon_source_in_dollars(client):
    import httpx

    from tracker import fx
    from tracker.models import PricePoint, Source

    respx.get(fx.CBR_URL).mock(
        return_value=httpx.Response(
            200, json={"Date": "2026-12-27T11:30:00+03:00", "Valute": {"USD": {"Value": 100.0}}}
        )
    )
    long = "https://www.amazon.com/Some-SSD/dp/B0ABCDEF12/ref=sr_1_1?th=1"
    client.post("/items/1/sources", data={"url": long, "manual": "true", "reason": "капча"})
    session = next(app.dependency_overrides[get_session]())
    source = session.query(Source).one()
    assert (source.url, source.currency) == ("https://www.amazon.com/dp/B0ABCDEF12", "USD")

    client.post(
        f"/sources/{source.id}/manual", data={"price": "129,99", "availability": "in_stock"}
    )
    session.expire_all()
    point = session.query(PricePoint).one()
    assert (point.original_price, point.effective_price, point.fx_rate) == (12999, 1299900, 100.0)
    page = client.get("/items/1").text.replace("\xa0", " ")
    assert "$129.99" in page and "≈ 12 999 ₽" in page

    client.post(f"/sources/{source.id}/settings", data={"currency": "RUB", "b2b": "true"})
    session.expire_all()
    assert (source.currency, source.b2b) == ("RUB", True)
    assert "Юрлица" in client.get("/items/1").text
    client.post(f"/sources/{source.id}/settings", data={"currency": "EUR", "method": "llm"})
    session.expire_all()
    assert source.currency == "EUR" and source.method == "llm"
    client.post(f"/sources/{source.id}/settings", data={"currency": "EUR", "method": "parser"})
    session.expire_all()
    assert source.method == "parser"


@respx.mock
def test_fx_card_and_manual_sync(client):
    import httpx

    from tracker import fx

    page = client.get("/settings").text
    assert "Курс валют ЦБ" in page and "Не загружен" in page
    respx.get(fx.CBR_URL).mock(
        return_value=httpx.Response(
            200,
            json={
                "Date": "2026-12-27T11:30:00+03:00",
                "Valute": {"USD": {"Value": 78.2}, "EUR": {"Value": 91.5}},
            },
        )
    )
    page = client.post("/settings/fx-sync").text
    assert "Синхронизирован" in page and "78,20 ₽" in page and "91,50 ₽" in page
    home = client.get("/").text
    assert "Курс ЦБ синхронизирован" in home and "ждёт отправки" not in home
    assert "только журнал" in client.get("/events").text
    respx.get(fx.CBR_URL).mock(return_value=httpx.Response(503))
    page = client.post("/settings/fx-sync").text
    assert "badge err" in page and "Ошибка" in page


def test_fx_manual_rate(client):
    from tracker.models import FxRate

    page = client.post("/settings/fx-manual", data={"usd": "абв"}).text
    assert "Укажите курс" in page
    page = client.post("/settings/fx-manual", data={"usd": "82,5", "eur": ""}).text
    assert "Введён вручную" in page and "82,50 ₽" in page
    session = next(app.dependency_overrides[get_session]())
    row = session.query(FxRate).one()
    assert (row.usd, row.eur, row.manual) == (82.5, None, True)
    assert "Курс введён вручную: $ 82,50 ₽" in client.get("/").text
