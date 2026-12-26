"""Журнал версий: CHANGELOG.md → список версий для страницы /changelog.

Понимает то, что есть в нашем файле: «## [версия] — подпись», «### Раздел», пункты «- …»,
обычные абзацы и в тексте `код`, **жирный**, [ссылка](адрес). Относительные ссылки
(docs/…) ведут в репозиторий на GitHub.
"""

import re
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path

from markupsafe import Markup, escape

# В Docker-образе файл лежит внутри пакета, при разработке — в корне репозитория
_HERE = Path(__file__).resolve().parent
CHANGELOG = next(
    (p for p in (_HERE / "CHANGELOG.md", _HERE.parent / "CHANGELOG.md") if p.exists()),
    _HERE / "CHANGELOG.md",
)
REPO_URL = "https://github.com/sermel-llm/price-tracker/blob/main/"


@dataclass
class Section:
    name: str
    items: list[Markup] = field(default_factory=list)


@dataclass
class Release:
    version: str
    note: str = ""  # подпись после версии: «первая рабочая версия»
    text: list[Markup] = field(default_factory=list)  # абзацы без раздела
    sections: list[Section] = field(default_factory=list)


def inline(text: str) -> Markup:
    """Разметка внутри строки; всё остальное экранируется."""
    html = str(escape(text))
    html = re.sub(r"`([^`]+)`", r"<code>\1</code>", html)
    html = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", html)

    def link(m: re.Match) -> str:
        label, url = m.group(1), m.group(2)
        if not re.match(r"https?://", url):
            url = REPO_URL + url
        return f'<a href="{url}" target="_blank" rel="noopener">{label}</a>'

    html = re.sub(r"\[([^\]]+)\]\(([^)\s]+)\)", link, html)
    return Markup(html)


def parse(text: str) -> list[Release]:
    releases: list[Release] = []
    section: Section | None = None
    for raw in text.splitlines():
        line = raw.rstrip()
        if m := re.match(r"^## \[([^\]]+)\]\s*(?:—\s*(.*))?$", line):
            releases.append(Release(m.group(1), m.group(2) or ""))
            section = None
        elif not releases or not line.strip():
            continue  # шапка файла до первой версии
        elif line.startswith("### "):
            section = Section(line[4:].strip())
            releases[-1].sections.append(section)
        elif line.startswith("- "):
            if section is None:
                section = Section("")
                releases[-1].sections.append(section)
            section.items.append(inline(line[2:]))
        elif line.startswith("  ") and section and section.items:
            section.items[-1] = Markup(f"{section.items[-1]} {inline(line.strip())}")
        else:
            releases[-1].text.append(inline(line))
            section = None
    return releases


@cache
def releases() -> list[Release]:
    """Версии из CHANGELOG.md, новые сверху (файл читается один раз)."""
    try:
        return parse(CHANGELOG.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []
