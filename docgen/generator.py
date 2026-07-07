"""한/영 이중 언어 문서 생성기 / Bilingual (KO/EN) documentation generator.

Renders Markdown / HTML docs for each converted function via Jinja2 templates.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, select_autoescape

from converter.transformer import ConvertedFunction

TEMPLATE_DIR = Path(__file__).parent / "templates"
MARKDOWN_TEMPLATE = "function.md.j2"
HTML_TEMPLATE = "function.html.j2"

#: 문서 포맷 -> (템플릿, 확장자) / doc format registry
DOC_FORMATS: dict[str, tuple[str, str]] = {
    "markdown": (MARKDOWN_TEMPLATE, ".md"),
    "html": (HTML_TEMPLATE, ".html"),
}


@dataclass
class ParamDoc:
    name: str
    python_type: str
    oracle_type: str
    direction: str
    description: str


@dataclass
class FunctionDoc:
    """문서 렌더링에 필요한 함수 메타데이터."""

    original_name: str
    python_name: str
    kind: str
    package: str | None
    purpose_ko: str
    purpose_en: str
    params: list[ParamDoc] = field(default_factory=list)
    returns: str = "None"
    return_description_ko: str = ""
    return_description_en: str = ""
    usage_example: str = ""
    original_source: str = ""
    notes: list[str] = field(default_factory=list)


class DocGenerator:
    """변환 결과로부터 한/영 병기 문서를 생성한다."""

    def __init__(self, template_dir: Path | None = None) -> None:
        self._env = Environment(
            loader=FileSystemLoader(str(template_dir or TEMPLATE_DIR)),
            autoescape=select_autoescape(enabled_extensions=("html",)),
            trim_blocks=True,
            lstrip_blocks=True,
        )

    # -- public API ------------------------------------------------------

    def build_doc(self, func: ConvertedFunction) -> FunctionDoc:
        """ConvertedFunction -> FunctionDoc 메타데이터 변환."""
        params: list[ParamDoc] = []
        for name, pytype, oracle in func.in_params:
            params.append(
                ParamDoc(
                    name=name,
                    python_type=pytype,
                    oracle_type=oracle,
                    direction="IN",
                    description=f"입력 파라미터 / input parameter ({oracle})",
                )
            )
        for name, pytype, oracle in func.out_params:
            params.append(
                ParamDoc(
                    name=name,
                    python_type=pytype,
                    oracle_type=oracle,
                    direction="OUT",
                    description=f"반환 튜플에 포함 / returned in result tuple ({oracle})",
                )
            )

        if func.out_params:
            outs_ko = ", ".join(p[0] for p in func.out_params)
            return_ko = f"OUT 파라미터 ({outs_ko}) 를 튜플로 반환"
            return_en = f"Returns OUT parameters ({outs_ko}) as a tuple"
        elif func.return_annotation not in ("None", ""):
            return_ko = f"{func.return_annotation} 값을 반환"
            return_en = f"Returns a value of type {func.return_annotation}"
        else:
            return_ko = "반환값 없음"
            return_en = "No return value"

        return FunctionDoc(
            original_name=func.original_name,
            python_name=func.python_name,
            kind=func.kind,
            package=func.package,
            purpose_ko=func.docstring_purpose_ko,
            purpose_en=func.docstring_purpose_en,
            params=params,
            returns=func.return_annotation,
            return_description_ko=return_ko,
            return_description_en=return_en,
            usage_example=self._usage_example(func),
            original_source=func.original_source,
            notes=list(func.notes),
        )

    def render(self, func: ConvertedFunction, doc_format: str = "markdown") -> str:
        """단일 함수 문서를 렌더링한다."""
        if doc_format not in DOC_FORMATS:
            raise ValueError(
                f"지원하지 않는 포맷 / unsupported format: {doc_format} "
                f"(supported: {', '.join(DOC_FORMATS)})"
            )
        template_name, _ = DOC_FORMATS[doc_format]
        template = self._env.get_template(template_name)
        return template.render(doc=self.build_doc(func))

    def render_consolidated(
        self, functions: list[ConvertedFunction], doc_format: str = "markdown"
    ) -> str:
        """여러 함수 문서를 하나로 합친 통합 문서를 만든다."""
        sections = [self.render(func, doc_format) for func in functions]
        if doc_format == "html":
            body = "\n<hr/>\n".join(sections)
            return (
                "<!DOCTYPE html>\n<html lang=\"ko\">\n<head>\n"
                "<meta charset=\"utf-8\"/>\n"
                "<title>sql2py Documentation</title>\n</head>\n<body>\n"
                f"{body}\n</body>\n</html>\n"
            )
        toc = "\n".join(
            f"- [{f.original_name}](#{f.python_name})" for f in functions
        )
        header = (
            "# sql2py 변환 문서 / Conversion Documentation\n\n"
            "## 목차 / Table of Contents\n\n"
            f"{toc}\n\n---\n\n"
        )
        return header + "\n\n---\n\n".join(sections) + "\n"

    def write_docs(
        self,
        functions: list[ConvertedFunction],
        output_dir: Path,
        doc_format: str = "markdown",
        consolidated_name: str = "index",
    ) -> list[Path]:
        """함수별 문서 + 통합 문서를 파일로 저장한다."""
        _, ext = DOC_FORMATS[doc_format]
        output_dir.mkdir(parents=True, exist_ok=True)
        written: list[Path] = []
        for func in functions:
            path = output_dir / f"{func.python_name}{ext}"
            path.write_text(self.render(func, doc_format), encoding="utf-8")
            written.append(path)
        consolidated = output_dir / f"{consolidated_name}{ext}"
        consolidated.write_text(
            self.render_consolidated(functions, doc_format), encoding="utf-8"
        )
        written.append(consolidated)
        return written

    # -- helpers ------------------------------------------------------

    def _usage_example(self, func: ConvertedFunction) -> str:
        args = ", ".join(
            f"{name}={_example_value(pytype)}" for name, pytype, _ in func.in_params
        )
        call = f"await {func.python_name}(session"
        if args:
            call += f", {args}"
        call += ")"
        target = "result = " if func.return_annotation != "None" else ""
        return (
            "async with async_session_factory() as session:\n"
            f"    {target}{call}"
        )


def _example_value(python_type: str) -> str:
    examples = {
        "int": "100",
        "float": "3.14",
        "str": '"example"',
        "bool": "True",
        "datetime": "datetime.now()",
        "bytes": 'b"data"',
    }
    return examples.get(python_type, "...")
