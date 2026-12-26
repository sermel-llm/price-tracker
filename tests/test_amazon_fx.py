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
    assert usd_cents("$12.5") == 1250 and usd_cents(None) is None


def test_amazon_url_is_shortened():
    long = "https://www.amazon.com/Samsung-SSD/dp/b0abcdef12/ref=sr_1_3?keywords=ssd&th=1"
    assert clean_url(long) == "https://www.amazon.com/dp/B0ABCDEF12"
    assert clean_url("https://www.amazon.com/gp/product/B0ABCDEF12?psc=1") == (
        "https://www.amazon.com/dp/B0ABCDEF12"
    )
    assert clean_url("https://kns.ru/product/x/?utm_source=a") == "https://kns.ru/product/x/"


def test_currency_by_domain():
    assert fx.currency_for("amazon.com") == "USD" and fx.currency_for("kns.ru") == "RUB"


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
