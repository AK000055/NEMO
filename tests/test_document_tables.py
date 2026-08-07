"""
tests/test_document_tables.py
================================
Unit tests for TableExtractor — CSV full extraction, Markdown pipe
tables, HTML <table> elements, and type inference.
"""
import pytest
from core.document_intelligence.tables  import TableExtractor, _infer_col_types, _split_header
from core.document_intelligence.defaults import DocumentFormat

DOC_ID = "tabledoc1"
SEC_ID = "sec1"


@pytest.fixture
def extractor():
    return TableExtractor()


# ─────────────────────────────────────────────────────────────────────────────
# CSV extraction
# ─────────────────────────────────────────────────────────────────────────────

class TestCSVTableExtraction:

    def test_basic_csv(self, extractor):
        text = "Name,Age,Score\nAlice,30,95.5\nBob,25,88.0\nCarol,28,91.2"
        tables = extractor.extract(text, DocumentFormat.CSV, DOC_ID, SEC_ID)
        assert len(tables) == 1
        t = tables[0]
        assert t.col_count == 3
        assert t.row_count == 3
        assert "Name" in t.headers

    def test_csv_no_header(self, extractor):
        text = "1,2,3\n4,5,6"
        tables = extractor.extract(text, DocumentFormat.CSV, DOC_ID, SEC_ID)
        assert len(tables) == 1
        assert tables[0].col_count == 3

    def test_csv_single_row(self, extractor):
        text = "a,b,c"
        tables = extractor.extract(text, DocumentFormat.CSV, DOC_ID, SEC_ID)
        # Single row may be treated as header-only or body
        assert len(tables) == 1

    def test_csv_empty_returns_empty(self, extractor):
        tables = extractor.extract("", DocumentFormat.CSV, DOC_ID, SEC_ID)
        assert tables == []

    def test_csv_table_id_is_string(self, extractor):
        text = "col1,col2\nval1,val2"
        tables = extractor.extract(text, DocumentFormat.CSV, DOC_ID, SEC_ID)
        assert isinstance(tables[0].table_id, str)
        assert len(tables[0].table_id) == 12

    def test_csv_section_id_preserved(self, extractor):
        text = "a,b\n1,2"
        tables = extractor.extract(text, DocumentFormat.CSV, DOC_ID, "mysection")
        assert tables[0].section_id == "mysection"


# ─────────────────────────────────────────────────────────────────────────────
# Markdown table extraction
# ─────────────────────────────────────────────────────────────────────────────

class TestMarkdownTableExtraction:

    def test_basic_pipe_table(self, extractor):
        text = "| Name | Age |\n|------|-----|\n| Alice | 30 |\n| Bob | 25 |"
        tables = extractor.extract(text, DocumentFormat.MARKDOWN, DOC_ID, SEC_ID)
        assert len(tables) >= 1
        t = tables[0]
        assert t.col_count >= 2

    def test_table_with_alignment_row_skipped(self, extractor):
        text = "| A | B | C |\n|:--|:--:|--:|\n| 1 | 2 | 3 |"
        tables = extractor.extract(text, DocumentFormat.MARKDOWN, DOC_ID, SEC_ID)
        assert len(tables) >= 1
        # The separator row should not appear in rows
        for t in tables:
            for row in t.rows:
                for cell in row:
                    assert not all(c in "-:" for c in cell if c)

    def test_no_table_returns_empty(self, extractor):
        text = "# Heading\n\nJust a paragraph."
        tables = extractor.extract(text, DocumentFormat.MARKDOWN, DOC_ID, SEC_ID)
        assert tables == []

    def test_multiple_tables(self, extractor):
        text = (
            "| A | B |\n|---|---|\n| 1 | 2 |\n\n"
            "Some text in between.\n\n"
            "| X | Y | Z |\n|---|---|---|\n| a | b | c |"
        )
        tables = extractor.extract(text, DocumentFormat.MARKDOWN, DOC_ID, SEC_ID)
        assert len(tables) >= 2


# ─────────────────────────────────────────────────────────────────────────────
# HTML table extraction
# ─────────────────────────────────────────────────────────────────────────────

class TestHTMLTableExtraction:

    def test_basic_html_table(self, extractor):
        html = """
        <table>
          <tr><th>Name</th><th>Value</th></tr>
          <tr><td>Alpha</td><td>100</td></tr>
          <tr><td>Beta</td><td>200</td></tr>
        </table>
        """
        tables = extractor.extract(html, DocumentFormat.HTML, DOC_ID, SEC_ID)
        assert len(tables) >= 1
        t = tables[0]
        assert t.col_count == 2
        assert t.row_count >= 2

    def test_th_rows_detected_as_headers(self, extractor):
        html = "<table><tr><th>Col1</th><th>Col2</th></tr><tr><td>a</td><td>b</td></tr></table>"
        tables = extractor.extract(html, DocumentFormat.HTML, DOC_ID, SEC_ID)
        assert len(tables) >= 1
        assert "Col1" in tables[0].headers or len(tables[0].headers) >= 2

    def test_table_with_caption(self, extractor):
        html = "<table><caption>My Caption</caption><tr><td>data</td></tr></table>"
        tables = extractor.extract(html, DocumentFormat.HTML, DOC_ID, SEC_ID)
        assert len(tables) >= 1
        assert tables[0].caption == "My Caption"

    def test_no_table_returns_empty(self, extractor):
        html = "<div><p>No table here</p></div>"
        tables = extractor.extract(html, DocumentFormat.HTML, DOC_ID, SEC_ID)
        assert tables == []


# ─────────────────────────────────────────────────────────────────────────────
# Unsupported formats return empty
# ─────────────────────────────────────────────────────────────────────────────

class TestUnsupportedFormats:

    @pytest.mark.parametrize("fmt", [
        DocumentFormat.TXT, DocumentFormat.JSON, DocumentFormat.YAML,
        DocumentFormat.XML, DocumentFormat.UNKNOWN,
    ])
    def test_unsupported_returns_empty(self, extractor, fmt):
        tables = extractor.extract("some text", fmt, DOC_ID, SEC_ID)
        assert tables == []


# ─────────────────────────────────────────────────────────────────────────────
# Type inference
# ─────────────────────────────────────────────────────────────────────────────

class TestTypeInference:

    def test_int_column(self):
        rows = [["1"], ["2"], ["42"]]
        types = _infer_col_types(rows, 1)
        assert types[0] == "int"

    def test_float_column(self):
        rows = [["1.5"], ["2.7"], ["3.14"]]
        types = _infer_col_types(rows, 1)
        assert types[0] == "float"

    def test_bool_column(self):
        rows = [["true"], ["false"], ["true"]]
        types = _infer_col_types(rows, 1)
        assert types[0] == "bool"

    def test_date_column(self):
        rows = [["2024-01-01"], ["2024-06-15"], ["2025-03-22"]]
        types = _infer_col_types(rows, 1)
        assert types[0] == "date"

    def test_str_column(self):
        rows = [["Alice"], ["Bob"], ["Carol"]]
        types = _infer_col_types(rows, 1)
        assert types[0] == "str"

    def test_mixed_defaults_to_str(self):
        rows = [["1"], ["hello"], ["2024-01-01"]]
        types = _infer_col_types(rows, 1)
        assert types[0] == "str"

    def test_empty_column_defaults_to_str(self):
        rows = [[""], [""], [""]]
        types = _infer_col_types(rows, 1)
        assert types[0] == "str"


# ─────────────────────────────────────────────────────────────────────────────
# Never raises
# ─────────────────────────────────────────────────────────────────────────────

class TestNeverRaises:

    @pytest.mark.parametrize("fmt,text", [
        (DocumentFormat.CSV, "\x00\x01\x02"),
        (DocumentFormat.MARKDOWN, "| incomplete |"),
        (DocumentFormat.HTML, "< broken > table <"),
        (DocumentFormat.PDF, "not a real pdf"),
    ])
    def test_never_raises(self, extractor, fmt, text):
        try:
            extractor.extract(text, fmt, DOC_ID, SEC_ID)
        except Exception as e:
            pytest.fail(f"extract raised for fmt={fmt}: {e}")
