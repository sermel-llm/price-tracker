import re

from selectolax.lexbor import LexborHTMLParser as HTMLParser

from tracker.models import Availability
from tracker.parsers.base import PriceResult

# Блок цены основного товара (ниже на странице — цены похожих товаров и аксессуаров)
_PRICE_BLOCKS = (
    "#corePriceDisplay_desktop_feature_div .priceToPay .a-offscreen",
    "#corePrice_feature_div .a-offscreen",
    "#corePrice_desktop .a-offscreen",
    "#price_inside_buybox",
    "#priceblock_ourprice",
    "#priceblock_dealprice",
)
# Цена без скидки («List Price», «Typical price») — зачёркнутая
_BASIS = (
    "#corePriceDisplay_desktop_feature_div .basisPrice .a-offscreen",
    "#corePrice_desktop .a-text-price .a-offscreen",
)


def usd_cents(text: str | None) -> int | None:
    """«$1,299.99» → 129999. Запятая у Amazon — разделитель тысяч, точка — центов."""
    if not text:
        return None
    match = re.search(r"\d[\d,]*(?:\.\d{1,2})?", text)
    return round(float(match.group().replace(",", "")) * 100) if match else None


def _first(tree: HTMLParser, selectors: tuple[str, ...]) -> int | None:
    for selector in selectors:
        node = tree.css_first(selector)
        if node and (cents := usd_cents(node.text())):
            return cents
    return None


def parse_amazon(html: str) -> PriceResult | None:
    """amazon.com: цена в долларах (центы), наличие из блока #availability."""
    tree = HTMLParser(html)
    price = _first(tree, _PRICE_BLOCKS)
    availability_node = tree.css_first("#availability")
    text = availability_node.text().strip().lower() if availability_node else ""
    if "in stock" in text or "left in stock" in text:
        availability = Availability.IN_STOCK
    elif "unavailable" in text or "out of stock" in text:
        availability = Availability.OUT_OF_STOCK
    elif "pre-order" in text or "preorder" in text:
        availability = Availability.PREORDER
    else:
        availability = Availability.IN_STOCK if price else Availability.UNKNOWN
    if price is None:
        return None
    basis = _first(tree, _BASIS)
    if basis and basis > price:
        return PriceResult(regular_price=basis, sale_price=price, availability=availability)
    return PriceResult(regular_price=price, availability=availability)
