from tracker.changelog import inline, parse, releases

SAMPLE = """# Изменения

Шапка файла.

## [2.0.0]

Абзац с [инструкцией](docs/operations.md#шаг).

### Добавлено
- Пункт с `кодом` и **жирным** <script>.

## [1.0.0] — первая рабочая версия
- Без раздела
"""


def test_parse_releases():
    new, old = parse(SAMPLE)
    assert (new.version, old.version, old.note) == ("2.0.0", "1.0.0", "первая рабочая версия")
    assert "github.com/sermel-llm/price-tracker/blob/main/docs/operations.md" in new.text[0]
    [section] = new.sections
    assert section.name == "Добавлено"
    assert (
        section.items[0] == "Пункт с <code>кодом</code> и <strong>жирным</strong> &lt;script&gt;."
    )
    assert old.sections[0].items == ["Без раздела"]


def test_inline_keeps_external_links():
    assert 'href="https://a.ru/x"' in inline("[a](https://a.ru/x)")


def test_real_changelog_has_current_version():
    from tracker import __version__

    assert releases()[0].version == __version__
