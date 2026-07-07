"""docgen 패키지 단위 테스트 / unit tests for the docgen package."""

from __future__ import annotations

from pathlib import Path

import pytest

from converter.parser import PlsqlParser
from converter.transformer import PlsqlTransformer
from docgen.generator import DocGenerator

FIXTURE = Path(__file__).parent / "fixtures" / "sample.sql"


@pytest.fixture(scope="module")
def functions():  # type: ignore[no-untyped-def]
    parsed = PlsqlParser().parse_file(FIXTURE)
    return PlsqlTransformer().transform(parsed).functions


@pytest.fixture()
def generator() -> DocGenerator:
    return DocGenerator()


class TestMarkdownDocs:
    def test_renders_function_doc(self, generator, functions) -> None:  # type: ignore[no-untyped-def]
        func = next(f for f in functions if f.python_name == "get_employee_info")
        md = generator.render(func, "markdown")
        assert "get_employee_info" in md
        assert "GET_EMPLOYEE_INFO" in md
        assert "한국어" in md
        assert "English" in md
        assert "| `p_emp_id` |" in md
        assert "```sql" in md  # 원본 소스 포함 / original source included

    def test_param_directions_in_table(self, generator, functions) -> None:  # type: ignore[no-untyped-def]
        func = next(f for f in functions if f.python_name == "get_employee_info")
        md = generator.render(func, "markdown")
        assert "| IN |" in md
        assert "| OUT |" in md

    def test_usage_example_present(self, generator, functions) -> None:  # type: ignore[no-untyped-def]
        func = next(f for f in functions if f.python_name == "get_employee_info")
        md = generator.render(func, "markdown")
        assert "await get_employee_info(session" in md

    def test_consolidated_doc_has_toc(self, generator, functions) -> None:  # type: ignore[no-untyped-def]
        md = generator.render_consolidated(functions, "markdown")
        assert "목차 / Table of Contents" in md
        for func in functions:
            assert func.original_name in md


class TestHtmlDocs:
    def test_renders_html(self, generator, functions) -> None:  # type: ignore[no-untyped-def]
        func = next(f for f in functions if f.python_name == "get_employee_info")
        html = generator.render(func, "html")
        assert "<section" in html
        assert "get_employee_info" in html
        assert "<details>" in html

    def test_consolidated_html_is_full_page(self, generator, functions) -> None:  # type: ignore[no-untyped-def]
        html = generator.render_consolidated(functions, "html")
        assert html.startswith("<!DOCTYPE html>")
        assert "</html>" in html


class TestFileOutput:
    def test_write_docs_creates_files(self, generator, functions, tmp_path) -> None:  # type: ignore[no-untyped-def]
        written = generator.write_docs(functions, tmp_path, "markdown")
        assert (tmp_path / "index.md") in written
        assert len(written) == len(functions) + 1
        for path in written:
            assert path.exists()
            assert path.read_text(encoding="utf-8").strip()

    def test_unsupported_format_raises(self, generator, functions) -> None:  # type: ignore[no-untyped-def]
        with pytest.raises(ValueError, match="unsupported format"):
            generator.render(functions[0], "pdf")
