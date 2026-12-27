from datetime import date

import httpx
import pytest
import respx
from sqlalchemy.orm import Session

from tracker import fx
from tracker.db import Base, make_engine
from tracker.models import Availability, FxRate
from tracker.parsers import parse
from tracker.parsers.base import PriceResult
from tracker.parsers.sites.amazon import usd_cents
from tracker.urls import clean_url


@pytest.fixture
def session():
    engine = make_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        yield session


PAGE = """<html><body>
<div id="corePriceDisplay_desktop_feature_div">
  <span class="priceToPay"><span class="a-offscreen">$1,129.99</span></span>
  <span class="basisPrice"><span class="a-offscreen">$1,299.00</span></span>
</div>
<div id="availability"><span>In Stock</span></div>
<div class="similar"><span class="a-offscreen">$9.99</span></div>
</body></html>"""


def test_amazon_parser():
    result = parse("https://www.amazon.com/dp/B0ABCDEF12", PAGE)
    assert (result.regular_price, result.sale_price) == (129900, 112999)
    assert result.availability == Availability.IN_STOCK
    unavailable = PAGE.replace("In Stock", "Currently unavailable.")
    assert parse("https://amazon.com/dp/B0ABCDEF12", unavailable).availability == "out_of_stock"
    assert usd_cents(None) is None and usd_cents("$129") == 12900
    assert usd_cents("1.299,99 €") == 129999 and usd_cents("49,90\u00a0€") == 4990
    de = PAGE.replace("$1,129.99", "1.129,99 €").replace("$1,299.00", "1.299,00 €")
    de = de.replace("In Stock", "Auf Lager")
    result = parse("https://www.amazon.de/dp/B0ABCDEF12", de)
    assert (result.sale_price, result.availability) == (112999, "in_stock")


def test_amazon_url_is_shortened():
    long = "https://www.amazon.com/Samsung-SSD/dp/b0abcdef12/ref=sr_1_3?keywords=ssd&th=1"
    assert clean_url(long) == "https://www.amazon.com/dp/B0ABCDEF12"
    assert clean_url("https://www.amazon.com/gp/product/B0ABCDEF12?psc=1") == (
        "https://www.amazon.com/dp/B0ABCDEF12"
    )
    assert clean_url("https://kns.ru/product/x/?utm_source=a") == "https://kns.ru/product/x/"


def test_currency_by_domain():
    assert fx.currency_for("amazon.com") == "USD" and fx.currency_for("kns.ru") == "RUB"
    assert fx.currency_for("amazon.de") == "EUR"


@respx.mock
def test_usd_rate_fetched_once_and_stored(session):
    route = respx.get(fx.CBR_URL).mock(
        return_value=httpx.Response(
            200,
            json={
                "Date": "2026-12-27T11:30:00+03:00",
                "Valute": {"USD": {"Nominal": 1, "Value": 92.5}},
            },
        )
    )
    assert fx.usd_rate(session, date(2026, 12, 27)) == 92.5
    assert fx.usd_rate(session, date(2026, 12, 27)) == 92.5
    assert route.call_count == 1  # второй раз — из базы
    fields = fx.point_prices(session, "USD", PriceResult(regular_price=12999), date(2026, 12, 27))
    assert fields["effective_price"] == round(12999 * 92.5)  # 12 024,08 ₽
    assert (fields["original_price"], fields["currency"]) == (12999, "USD")
    assert fx.point_prices(session, "RUB", PriceResult(regular_price=500), date(2026, 12, 27)) == {
        "regular_price": 500,
        "sale_price": None,
        "effective_price": 500,
    }


@respx.mock
def test_usd_rate_falls_back_to_last_known(session):
    respx.get(fx.CBR_URL).mock(return_value=httpx.Response(503))
    session.add(FxRate(day=date(2026, 12, 20), usd=90.0))
    session.flush()
    assert fx.usd_rate(session, date(2026, 12, 27)) == 90.0


@respx.mock
def test_sync_logs_to_journal_not_telegram(session):
    from tracker.models import AppSettings, NotificationLog

    session.add(AppSettings(id=1))
    respx.get(fx.CBR_URL).mock(
        return_value=httpx.Response(
            200,
            json={
                "Date": "2026-12-27T11:30:00+03:00",
                "Valute": {"USD": {"Value": 78.2}, "EUR": {"Value": 91.5}},
            },
        )
    )
    row = fx.sync(session, date(2026, 12, 27))
    assert (row.usd, row.eur) == (78.2, 91.5)
    entry = session.query(NotificationLog).one()
    assert entry.status == "local" and entry.text == "Курс ЦБ синхронизирован: $ 78,20 ₽, € 91,50 ₽"
    assert session.get(AppSettings, 1).fx_error is None

    respx.get(fx.CBR_URL).mock(return_value=httpx.Response(500))
    with pytest.raises(fx.FxError):
        fx.sync(session, date(2026, 12, 27))
    assert "HTTPStatusError" in session.get(AppSettings, 1).fx_error
    assert session.query(NotificationLog).filter_by(kind="fx_error").count() == 1


@respx.mock
def test_eur_prices(session):
    respx.get(fx.CBR_URL).mock(
        return_value=httpx.Response(
            200,
            json={
                "Date": "2026-12-27T11:30:00+03:00",
                "Valute": {"USD": {"Value": 80.0}, "EUR": {"Value": 90.0}},
            },
        )
    )
    fields = fx.point_prices(session, "EUR", PriceResult(regular_price=10000), date(2026, 12, 27))
    assert (fields["effective_price"], fields["currency"], fields["fx_rate"]) == (
        900000,
        "EUR",
        90.0,
    )


def test_amazon_image_and_visible_price():
    from tracker.parsers import site_image

    page = """<div id="corePriceDisplay_desktop_feature_div"><span class="priceToPay">
      <span class="a-offscreen"> </span>
      <span aria-hidden="true">$<span>39.</span><span>99</span></span>
      </span></div>
      <img id="landingImage" src="https://m.media-amazon.com/images/I/x._SX300_.jpg"
           data-old-hires="https://m.media-amazon.com/images/I/x._SL1500_.jpg">"""
    assert parse("https://www.amazon.com/dp/B09B8V1LZ3", page).regular_price == 3999
    url = site_image("https://www.amazon.com/dp/B09B8V1LZ3", page)
    assert url == "https://m.media-amazon.com/images/I/x._SL1500_.jpg"
    dynamic = '<img id="landingImage" data-a-dynamic-image=\'{"https://a/s.jpg":[100,100],"https://a/l.jpg":[900,900]}\'>'
    assert site_image("https://www.amazon.de/dp/B09B8V1LZ3", dynamic) == "https://a/l.jpg"


def test_amazon_kindle_book_price():
    """Фрагмент страницы Kindle-книги: цена в блоке apex, .a-offscreen пустой."""
    from pathlib import Path

    page = (Path(__file__).parent / "fixtures" / "amazon_kindle.html").read_text(encoding="utf-8")
    result = parse("https://www.amazon.com/dp/B0FPDKZ4TC", page)
    assert (result.regular_price, result.sale_price) == (2799, 1299)
    assert result.availability == Availability.IN_STOCK
