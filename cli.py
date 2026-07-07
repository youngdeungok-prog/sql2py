"""sql2py CLI — Oracle PL/SQL -> Python SQLAlchemy 2.0 변환 도구.

Click 기반 CLI 진입점. convert / docs / validate 명령을 제공한다.
"""

from __future__ import annotations

import sys
from pathlib import Path

# 한국어 Windows 콘솔(cp949) 인코딩 오류 방지 / guard against cp949 console errors
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    except (AttributeError, ValueError):
        pass

import click
from rich.console import Console
from rich.panel import Panel
from rich.progress import Progress, SpinnerColumn, TextColumn
from rich.table import Table

from converter.parser import PlsqlParser
from converter.transformer import ModuleResult, PlsqlTransformer
from converter.validator import CodeValidator, render_report
from docgen.generator import DOC_FORMATS, DocGenerator

console = Console()

SQL_EXTENSIONS: tuple[str, ...] = (".sql", ".pls", ".pkb", ".prc", ".fnc")
DEFAULT_OUTPUT_DIR = "./python_out"
DEFAULT_DOCS_DIR = "./docs_out"
DEFAULT_DOC_FORMAT = "markdown"
APP_NAME = "sql2py"
APP_TAGLINE = "Oracle PL/SQL -> Python SQLAlchemy 2.0 변환기"


def _collect_sql_files(path: Path) -> list[Path]:
    """파일 또는 디렉터리에서 변환 대상 SQL 파일 목록을 수집한다."""
    if path.is_file():
        return [path]
    files = sorted(
        p
        for p in path.rglob("*")
        if p.is_file() and p.suffix.lower() in SQL_EXTENSIONS
    )
    return files


def _convert_file(source: Path) -> ModuleResult:
    parser = PlsqlParser()
    transformer = PlsqlTransformer()
    parsed = parser.parse_file(source)
    return transformer.transform(parsed)


@click.group(help=f"{APP_NAME} - {APP_TAGLINE}")
@click.version_option(package_name="sql2py", prog_name=APP_NAME)
def main() -> None:
    """CLI 루트 그룹 / root command group."""


@main.command(help="PL/SQL 파일(또는 디렉터리)을 Python 코드로 변환한다.")
@click.argument("path", type=click.Path(exists=True, path_type=Path))
@click.option(
    "--output",
    "-o",
    type=click.Path(path_type=Path),
    default=DEFAULT_OUTPUT_DIR,
    show_default=True,
    help="변환된 .py 파일 출력 디렉터리 / output directory",
)
@click.option(
    "--with-docs/--no-docs",
    default=False,
    show_default=True,
    help="변환과 동시에 Markdown 문서도 생성 / also generate docs",
)
def convert(path: Path, output: Path, with_docs: bool) -> None:
    """단일 파일 또는 디렉터리 일괄 변환 / convert file or directory."""
    console.print(Panel.fit(f"[bold cyan]{APP_NAME}[/] - {APP_TAGLINE}"))
    files = _collect_sql_files(path)
    if not files:
        console.print(f"[red]변환할 SQL 파일이 없습니다 / no SQL files found: {path}[/]")
        sys.exit(1)

    output.mkdir(parents=True, exist_ok=True)
    validator = CodeValidator()
    docgen = DocGenerator()
    summary = Table(title="변환 요약 / Conversion Summary")
    summary.add_column("Source", style="cyan")
    summary.add_column("Output", style="green")
    summary.add_column("Functions", justify="right")
    summary.add_column("Syntax", justify="center")
    summary.add_column("Notes", justify="right")

    exit_code = 0
    with Progress(
        SpinnerColumn(),
        TextColumn("[progress.description]{task.description}"),
        console=console,
    ) as progress:
        task = progress.add_task("변환 중 / converting...", total=len(files))
        for source in files:
            result = _convert_file(source)
            target = output / f"{source.stem}.py"
            target.write_text(result.code, encoding="utf-8")

            report = validator.validate(result.code)
            if not report.syntax_ok:
                exit_code = 1
            note_count = sum(len(f.notes) for f in result.functions)
            summary.add_row(
                str(source),
                str(target),
                str(len(result.functions)),
                "[green]✓[/]" if report.syntax_ok else "[red]✗[/]",
                str(note_count),
            )
            render_report(report, source.name, console=console)

            if with_docs:
                docgen.write_docs(
                    result.functions, output / "docs", DEFAULT_DOC_FORMAT
                )
            for warning in result.warnings:
                console.print(f"[yellow]⚠ {warning}[/]")
            progress.advance(task)

    console.print(summary)
    sys.exit(exit_code)


@main.command(help="변환 대상 PL/SQL 에 대한 한/영 문서를 생성한다.")
@click.argument("path", type=click.Path(exists=True, path_type=Path))
@click.option(
    "--format",
    "doc_format",
    type=click.Choice(sorted(DOC_FORMATS)),
    default=DEFAULT_DOC_FORMAT,
    show_default=True,
    help="문서 출력 포맷 / documentation format",
)
@click.option(
    "--output",
    "-o",
    type=click.Path(path_type=Path),
    default=DEFAULT_DOCS_DIR,
    show_default=True,
    help="문서 출력 디렉터리 / docs output directory",
)
def docs(path: Path, doc_format: str, output: Path) -> None:
    """통합 문서 생성 / generate consolidated documentation."""
    files = _collect_sql_files(path)
    if not files:
        console.print(f"[red]대상 SQL 파일이 없습니다 / no SQL files found: {path}[/]")
        sys.exit(1)

    docgen = DocGenerator()
    all_functions = []
    for source in files:
        result = _convert_file(source)
        all_functions.extend(result.functions)

    if not all_functions:
        console.print("[red]문서화할 함수가 없습니다 / nothing to document[/]")
        sys.exit(1)

    written = docgen.write_docs(all_functions, output, doc_format)
    table = Table(title="생성된 문서 / Generated Documents")
    table.add_column("File", style="green")
    for doc_path in written:
        table.add_row(str(doc_path))
    console.print(table)


@main.command(help="이미 변환된 Python 파일의 품질을 검사한다.")
@click.argument("path", type=click.Path(exists=True, path_type=Path))
def validate(path: Path) -> None:
    """생성된 Python 코드 품질 검사 / validate generated Python code."""
    targets = [path] if path.is_file() else sorted(path.rglob("*.py"))
    validator = CodeValidator()
    exit_code = 0
    for target in targets:
        code = target.read_text(encoding="utf-8")
        report = validator.validate(code)
        render_report(report, target.name, console=console)
        if not report.passed:
            exit_code = 1
    sys.exit(exit_code)


if __name__ == "__main__":
    main()
