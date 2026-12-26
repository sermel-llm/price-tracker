"""Нормализация ссылок на товары."""

import re
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

# Параметры рекламы и аналитики: на цену не влияют, но делают одну ссылку «разными»
_TRACKING = {"yclid", "gclid", "fbclid", "_openstat"}


# Код товара Amazon (ASIN) в ссылках вида /dp/B0…, /gp/product/B0…, /Название/dp/B0…/ref=…
_ASIN = re.compile(r"/(?:dp|gp/product|gp/aw/d)/([A-Z0-9]{10})(?:[/?]|$)", re.IGNORECASE)


def clean_url(url: str) -> str:
    """Убирает пробелы, якорь (#...) и параметры отслеживания (utm_source и т. п.).

    Длинные ссылки Amazon сокращаются до https://www.amazon.com/dp/<ASIN>.
    """
    parts = urlparse(url.strip())
    host = parts.netloc.lower()
    if host.removeprefix("www.").startswith("amazon.") and (m := _ASIN.search(parts.path)):
        return f"https://{host}/dp/{m.group(1).upper()}"
    query = [
        (key, value)
        for key, value in parse_qsl(parts.query, keep_blank_values=True)
        if not (key.lower().startswith("utm_") or key.lower() in _TRACKING)
    ]
    return urlunparse(parts._replace(query=urlencode(query), fragment=""))


def domain_of(url: str) -> str:
    return urlparse(url).netloc.lower().removeprefix("www.")
