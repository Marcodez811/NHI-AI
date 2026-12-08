"""PDF page text must not repeat text that a detected table already carries."""

import importlib.util
from pathlib import Path
from types import SimpleNamespace

_PATH = Path(__file__).parents[3] / ".agents" / "skills" / "source-document-extraction" / "scripts" / "source_extraction.py"
_SPEC = importlib.util.spec_from_file_location("source_extraction_dedup_test", _PATH)
assert _SPEC and _SPEC.loader
_EXTRACTION = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(_EXTRACTION)


def _word(text: str, x0: float, top: float) -> dict:
    chars = [{"text": ch, "x0": x0 + i * 10, "x1": x0 + i * 10 + 10, "top": top, "bottom": top + 10} for i, ch in enumerate(text)]
    return {"text": text, "x0": x0, "x1": x0 + 10 * len(text), "top": top, "bottom": top + 10, "chars": chars}


def _table(bbox: tuple) -> SimpleNamespace:
    # A boxed article: one row holding one cell that covers the box.
    return SimpleNamespace(rows=[SimpleNamespace(bbox=bbox, cells=[bbox])])


def test_words_inside_a_table_cell_are_left_to_the_table_block() -> None:
    header, body, footer = _word("新聞標題", 0, 0), _word("健保內文", 0, 100), _word("第3頁", 0, 300)
    kept = _EXTRACTION._words_outside_tables([header, body, footer], [_table((0, 50, 500, 200))], ["健保內文"])
    assert kept == [header, footer]


def test_page_keeps_every_word_when_the_table_text_does_not_cover_it() -> None:
    # The cell geometry claims the word, but the table text lacks it: keep all words.
    words = [_word("新聞標題", 0, 0), _word("健保內文", 0, 100)]
    assert _EXTRACTION._words_outside_tables(words, [_table((0, 50, 500, 200))], [""]) == words


def test_word_straddling_the_table_edge_stays_in_the_page_text() -> None:
    straddler = _word("跨界文字", 450, 100)  # last chars fall right of the cell
    words = [straddler]
    assert _EXTRACTION._words_outside_tables(words, [_table((0, 50, 480, 200))], ["跨界"]) == words


def test_pages_without_tables_are_unchanged() -> None:
    words = [_word("內文", 0, 0)]
    assert _EXTRACTION._words_outside_tables(words, [], []) is words
