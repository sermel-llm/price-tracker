from selectolax.lexbor import LexborHTMLParser as HTMLParser

from tracker.models import Availability
from tracker.parsers.base import PriceResult, parse_price


def parse_souz_pribor(html: str) -> PriceResult | None:
    """souz-pribor.ru: цена и наличие — из видимого блока основного товара.

    JSON-LD не используем: он бывает битым (табуляция внутри строки), цена в нём без копеек,
    а наличие перепутано (товар со склада — PreOrder, товар без остатка — InStock).
    «По запросу» вместо цены — цены нет (None).
    """
    tree = HTMLParser(html)
    node = tree.css_first(".product-sidebar .price-block__num")
    price = parse_price(node.text()) if node else None
    if not price:
        return None
    stock = tree.css_first(".product-sidebar .our-quantity")
    text = stock.text(strip=True).lower() if stock else ""
    if "нет в наличии" in text:
        availability = Availability.OUT_OF_STOCK
    elif "в наличии" in text:  # «В наличии на удаленном складе 88 шт.»
        availability = Availability.IN_STOCK
    elif "срок поставки" in text or "под заказ" in text:
        availability = Availability.PREORDER
    else:
        availability = Availability.UNKNOWN
    return PriceResult(regular_price=price, availability=availability)
