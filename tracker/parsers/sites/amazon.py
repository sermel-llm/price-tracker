import re

from selectolax.lexbor import LexborHTMLParser as HTMLParser

from tracker.models import Availability
from tracker.parsers.base import PriceResult

AMAZON_DOMAINS = ("amazon.com", "amazon.de", "amazon.fr", "amazon.it", "amazon.es", "amazon.nl")

# Блок цены основного товара (ниже на странице — цены похожих товаров и аксессуаров)
_PRICE_BLOCKS = (
    "#corePriceDisplay_desktop_feature_div .priceToPay .a-offscreen",
    # .a-offscreen бывает пустым — тогда цена только в видимом тексте «$39.99»
    "#corePriceDisplay_desktop_feature_div .priceToPay",
    "#corePrice_feature_div .a-offscreen",
    "#corePrice_desktop .a-offscreen",
    "#price_inside_buybox",
    # Книги и Kindle: общий блок цены Amazon («apex»), цена — в видимом тексте
    ".apex-core-price-identifier .apex-pricetopay-value",
    # Книги: цена выбранного формата (мягкая обложка, Kindle) — в блоке форматов и в buybox
    "#buybox .a-price .a-offscreen",
    "#newBuyBoxPrice",
    "#kindle-price",
    "#price",
    "#tmmSwatches .a-button-selected .a-color-price",
    "#tmmSwatches .a-button-selected .slot-price",
    "#priceblock_ourprice",
    "#priceblock_dealprice",
)
# Цена без скидки («List Price», «Typical price») — зачёркнутая
_BASIS = (
    "#corePriceDisplay_desktop_feature_div .basisPrice .a-offscreen",
    "#corePrice_desktop .a-text-price .a-offscreen",
    # Книги: «Print List Price» — цена печатного издания, зачёркнутая
    ".apex-core-price-identifier .apex-basisprice-value .a-offscreen",
)


def usd_cents(text: str | None) -> int | None:
    """Цена → центы. «$1,299.99» → 129999 (amazon.com), «1.299,99 €» → 129999 (amazon.de).

    Десятичный разделитель — последний «.» или «,», за которым ровно две цифры; остальные
    знаки — разделители тысяч.
    """
    if not text:
        return None
    match = re.search(r"\d[\d.,\s\u00a0\u202f]*", text)
    if not match:
        return None
    number = re.sub(r"[\s\u00a0\u202f]", "", match.group()).rstrip(".,")
    decimal = re.search(r"[.,](\d{2})$", number)
    whole = re.sub(r"[.,]", "", number[: decimal.start()] if decimal else number)
    if not whole:
        return None
    return int(whole) * 100 + (int(decimal.group(1)) if decimal else 0)


def _first(tree: HTMLParser, selectors: tuple[str, ...]) -> int | None:
    for selector in selectors:
        node = tree.css_first(selector)
        if node and (cents := usd_cents(node.text())):
            return cents
    return None


def parse_amazon(html: str) -> PriceResult | None:
    """Amazon: цена в валюте магазина (центы; $ или €), наличие из блока #availability."""
    tree = HTMLParser(html)
    price = _first(tree, _PRICE_BLOCKS)
    availability_node = tree.css_first("#availability")
    text = availability_node.text().strip().lower() if availability_node else ""
    # Английский (amazon.com) и языки европейских Amazon
    if any(
        w in text
        for w in (
            "unavailable",
            "out of stock",
            "nicht verfügbar",
            "non disponible",
            "non disponibile",
            "no disponible",
            "niet beschikbaar",
        )
    ):
        availability = Availability.OUT_OF_STOCK
    elif any(
        w in text
        for w in ("in stock", "auf lager", "en stock", "disponibilità immediata", "op voorraad")
    ):
        availability = Availability.IN_STOCK
    elif "pre-order" in text or "preorder" in text or "vorbestell" in text:
        availability = Availability.PREORDER
    else:
        availability = Availability.IN_STOCK if price else Availability.UNKNOWN
    if price is None:
        return None
    basis = _first(tree, _BASIS)
    if basis and basis > price:
        return PriceResult(regular_price=basis, sale_price=price, availability=availability)
    return PriceResult(regular_price=price, availability=availability)


def amazon_image(html: str) -> str | None:
    """Главное фото товара: крупная версия (data-old-hires), иначе самая большая из
    data-a-dynamic-image, иначе обычный src. og:image у Amazon нет."""
    import json

    tree = HTMLParser(html)
    img = tree.css_first("#landingImage") or tree.css_first("#imgBlkFront")
    if img is None:
        return None
    if hires := img.attributes.get("data-old-hires"):
        return hires
    try:
        sizes = json.loads(img.attributes.get("data-a-dynamic-image") or "{}")
        if sizes:
            return max(sizes, key=lambda u: sizes[u][0] * sizes[u][1])
    except (ValueError, TypeError, IndexError):
        pass
    return img.attributes.get("src")
