"""생성된 Python 코드 검증기 — ast 기반 + Rich 리포트.

Validates generated Python code: syntax (ast.parse), type-hint completeness
score, and async/await correctness. Renders a summary with a Rich table.
"""

from __future__ import annotations

import ast
from dataclasses import dataclass, field

from rich.console import Console
from rich.table import Table

# 품질 판정 기준 / quality thresholds (하드코딩 방지용 상수)
TYPE_HINT_PASS_THRESHOLD: float = 90.0
SCORE_FORMAT: str = "{:.1f}%"


@dataclass
class FunctionCheck:
    name: str
    is_async: bool
    hint_score: float
    awaits_ok: bool
    issues: list[str] = field(default_factory=list)


@dataclass
class ValidationReport:
    syntax_ok: bool
    syntax_error: str | None = None
    functions: list[FunctionCheck] = field(default_factory=list)

    @property
    def overall_hint_score(self) -> float:
        if not self.functions:
            return 100.0
        return sum(f.hint_score for f in self.functions) / len(self.functions)

    @property
    def passed(self) -> bool:
        return (
            self.syntax_ok
            and all(f.awaits_ok for f in self.functions)
            and self.overall_hint_score >= TYPE_HINT_PASS_THRESHOLD
        )


class CodeValidator:
    """생성 코드에 대한 정적 품질 검사를 수행한다."""

    def validate(self, code: str) -> ValidationReport:
        try:
            tree = ast.parse(code)
        except SyntaxError as exc:
            return ValidationReport(
                syntax_ok=False,
                syntax_error=f"line {exc.lineno}: {exc.msg}",
            )

        report = ValidationReport(syntax_ok=True)
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                report.functions.append(self._check_function(node))
        return report

    def _check_function(
        self, node: ast.FunctionDef | ast.AsyncFunctionDef
    ) -> FunctionCheck:
        is_async = isinstance(node, ast.AsyncFunctionDef)
        issues: list[str] = []

        # 타입 힌트 점수 / type-hint completeness
        args = [
            *node.args.posonlyargs,
            *node.args.args,
            *node.args.kwonlyargs,
        ]
        args = [a for a in args if a.arg not in ("self", "cls")]
        annotated = sum(1 for a in args if a.annotation is not None)
        slots = len(args) + 1  # +1 for return annotation
        filled = annotated + (1 if node.returns is not None else 0)
        hint_score = (filled / slots * 100.0) if slots else 100.0
        if node.returns is None:
            issues.append("반환 타입 힌트 없음 / missing return annotation")

        # async/await 정합성 / async-await correctness
        has_await = any(
            isinstance(inner, (ast.Await, ast.AsyncFor, ast.AsyncWith))
            for inner in ast.walk(node)
        )
        awaits_ok = True
        if has_await and not is_async:
            awaits_ok = False
            issues.append("await 사용되었으나 async 함수가 아님 / await in sync function")
        if is_async and not has_await:
            issues.append("async 함수지만 await 없음 (경고) / async without await")

        return FunctionCheck(
            name=node.name,
            is_async=is_async,
            hint_score=hint_score,
            awaits_ok=awaits_ok,
            issues=issues,
        )


def render_report(
    report: ValidationReport, title: str, console: Console | None = None
) -> None:
    """Rich 테이블로 검증 결과를 출력한다."""
    console = console or Console()
    if not report.syntax_ok:
        console.print(
            f"[bold red]구문 오류 / Syntax error[/] in {title}: {report.syntax_error}"
        )
        return

    table = Table(title=f"검증 리포트 / Validation Report — {title}")
    table.add_column("Function", style="cyan", no_wrap=True)
    table.add_column("Async", justify="center")
    table.add_column("Type Hints", justify="right")
    table.add_column("Await OK", justify="center")
    table.add_column("Issues", style="yellow")

    for check in report.functions:
        table.add_row(
            check.name,
            "✓" if check.is_async else "-",
            SCORE_FORMAT.format(check.hint_score),
            "[green]✓[/]" if check.awaits_ok else "[red]✗[/]",
            "; ".join(check.issues) or "-",
        )

    console.print(table)
    verdict = "[bold green]PASS[/]" if report.passed else "[bold red]REVIEW NEEDED[/]"
    console.print(
        f"종합 / Overall: {verdict}  "
        f"(type-hint score {SCORE_FORMAT.format(report.overall_hint_score)})"
    )
