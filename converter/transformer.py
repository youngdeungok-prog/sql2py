"""PL/SQL -> Python(SQLAlchemy 2.0 async) 변환기.

Transforms parsed PL/SQL subprograms into async Python functions that use
SQLAlchemy 2.0 (AsyncSession). Conversion is best-effort: statements that
cannot be translated safely are emitted as TODO comments and recorded in
``ConvertedFunction.notes`` so the report can surface them.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from converter.parser import (
    ParamDirection,
    ParseResult,
    PlsqlSubprogram,
    SubprogramKind,
)
from converter.type_mapper import map_oracle_type

INDENT = "    "

#: 이름 접두/동사 -> 한/영 목적 설명 / verb heuristics for bilingual purpose text
_PURPOSE_HINTS: tuple[tuple[tuple[str, ...], str, str], ...] = (
    (("GET", "SELECT", "FIND", "SEARCH", "LIST", "FETCH"), "조회", "Retrieve"),
    (("INS", "INSERT", "ADD", "CREATE", "REG"), "등록", "Insert / register"),
    (("UPD", "UPDATE", "SET", "MODIFY", "CHG"), "수정", "Update"),
    (("DEL", "DELETE", "REMOVE", "PURGE"), "삭제", "Delete"),
    (("CALC", "COMPUTE", "SUM", "TOTAL"), "계산", "Calculate"),
    (("SYNC", "MERGE"), "동기화/병합", "Synchronize / merge"),
    (("PROC", "PROCESS", "RUN", "EXEC", "BATCH"), "처리", "Process"),
)

_ORACLE_EXCEPTION_MAP: dict[str, str] = {
    "NO_DATA_FOUND": "NoResultFound",
    "TOO_MANY_ROWS": "MultipleResultsFound",
    "DUP_VAL_ON_INDEX": "IntegrityError",
    "OTHERS": "SQLAlchemyError",
}


@dataclass
class ConvertedFunction:
    """변환된 함수 1개에 대한 메타데이터 + 코드."""

    original_name: str
    python_name: str
    kind: str
    package: str | None
    code: str
    docstring_purpose_ko: str
    docstring_purpose_en: str
    in_params: list[tuple[str, str, str]] = field(default_factory=list)  # name, pytype, oracle
    out_params: list[tuple[str, str, str]] = field(default_factory=list)
    return_annotation: str = "None"
    original_source: str = ""
    notes: list[str] = field(default_factory=list)
    imports: set[str] = field(default_factory=set)


@dataclass
class ModuleResult:
    """소스 파일 하나의 변환 결과 (모듈 코드 + 함수 목록)."""

    code: str
    functions: list[ConvertedFunction] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------


def snake_case(name: str) -> str:
    return re.sub(r"__+", "_", name.strip().lower())


def table_to_model(table: str) -> str:
    """EMPLOYEES -> Employee, USER_ACCOUNTS -> UserAccount (단순 단수화)."""
    parts = table.strip().upper().split("_")
    if parts and parts[-1].endswith("IES") and len(parts[-1]) > 3:
        parts[-1] = parts[-1][:-3] + "Y"
    elif parts and parts[-1].endswith("S") and len(parts[-1]) > 1:
        parts[-1] = parts[-1][:-1]
    return "".join(p.capitalize() for p in parts)


def _purpose_for(name: str) -> tuple[str, str]:
    upper = name.upper()
    for prefixes, korean, english in _PURPOSE_HINTS:
        if any(upper.startswith(p) or f"_{p}" in upper for p in prefixes):
            return korean, english
    return "비즈니스 로직 수행", "Execute business logic"


class _Emitter:
    """들여쓰기 관리 + 빈 블록 자동 pass 삽입 이미터."""

    def __init__(self, base_indent: int) -> None:
        self.lines: list[str] = []
        self._indent = base_indent
        self._block_has_stmt: list[bool] = []

    def line(self, text: str, *, real: bool = True) -> None:
        self.lines.append(INDENT * self._indent + text if text else "")
        if real:
            self._block_has_stmt = [True] * len(self._block_has_stmt)

    def comment(self, text: str) -> None:
        self.line(f"# {text}", real=False)

    def open_block(self, header: str) -> None:
        self.line(header)
        self._indent += 1
        self._block_has_stmt.append(False)

    def switch_block(self, header: str) -> None:
        """elif / else / except 등 같은 레벨의 새 블록으로 전환."""
        self.close_block()
        self.open_block(header)

    def close_block(self) -> None:
        if self._block_has_stmt and not self._block_has_stmt[-1]:
            self.lines.append(INDENT * self._indent + "pass")
        if self._block_has_stmt:
            self._block_has_stmt.pop()
        self._indent = max(0, self._indent - 1)

    def close_all(self) -> None:
        while self._block_has_stmt:
            self.close_block()

    @property
    def has_open_blocks(self) -> bool:
        return bool(self._block_has_stmt)


# ---------------------------------------------------------------------------
# Expression conversion
# ---------------------------------------------------------------------------

_STR_LIT = re.compile(r"'(?:[^']|'')*'")


class _ExprConverter:
    """PL/SQL 표현식 -> Python 표현식 (best-effort)."""

    def __init__(self, known_vars: set[str], record_vars: set[str]) -> None:
        self.known_vars = {v.lower() for v in known_vars}
        self.record_vars = {v.lower() for v in record_vars}
        self.notes: list[str] = []
        self.uses_datetime = False

    def convert(self, expr: str) -> str:
        expr = expr.strip()
        if not expr:
            return "None"
        literals: list[str] = []

        def _stash(match: re.Match[str]) -> str:
            literals.append(match.group(0))
            return f"\x00{len(literals) - 1}\x00"

        work = _STR_LIT.sub(_stash, expr)

        # 연산자/키워드 변환
        work = re.sub(r"\bIS\s+NOT\s+NULL\b", " __IS_NOT_NONE__", work, flags=re.I)
        work = re.sub(r"\bIS\s+NULL\b", " __IS_NONE__", work, flags=re.I)
        work = re.sub(r"\bNOT\b", " not ", work, flags=re.I)
        work = re.sub(r"\bAND\b", " and ", work, flags=re.I)
        work = re.sub(r"\bOR\b", " or ", work, flags=re.I)
        work = re.sub(r"\bNULL\b", "None", work, flags=re.I)
        work = re.sub(r"\bTRUE\b", "True", work, flags=re.I)
        work = re.sub(r"\bFALSE\b", "False", work, flags=re.I)
        work = work.replace("<>", "!=")
        work = re.sub(r"(?<![<>!:=])=(?!=)", "==", work)

        # 함수 매핑 (단순 인자만) / simple built-in function mapping
        work = self._map_functions(work)

        # %NOTFOUND / %FOUND / SQL%ROWCOUNT
        work = re.sub(r"\b(\w+)%NOTFOUND\b", r"__row_\1 is None", work, flags=re.I)
        work = re.sub(r"\b(\w+)%FOUND\b", r"__row_\1 is not None", work, flags=re.I)
        work = re.sub(r"\bSQL%ROWCOUNT\b", "result.rowcount", work, flags=re.I)

        # 식별자 소문자화 / lowercase identifiers
        def _lower_ident(match: re.Match[str]) -> str:
            word = match.group(0)
            if word in ("None", "True", "False") or word.startswith("__"):
                return word
            return word.lower()

        work = re.sub(r"\b[A-Za-z_][A-Za-z0-9_]*\b", _lower_ident, work)
        work = work.replace("__is_not_none__", "is not None")
        work = work.replace("__is_none__", "is None")

        # 레코드 필드 접근: rec.col -> rec["col"]
        def _record_access(match: re.Match[str]) -> str:
            base, attr = match.group(1), match.group(2)
            if base in self.record_vars:
                return f'{base}["{attr}"]'
            return match.group(0)

        work = re.sub(r"\b(\w+)\.(\w+)\b", _record_access, work)

        # || 연결 -> str() + 결합
        work = self._convert_concat(work)

        # 리터럴 복원 ('' -> \')
        def _restore(match: re.Match[str]) -> str:
            raw = literals[int(match.group(1))]
            inner = raw[1:-1].replace("''", "'")
            return repr(inner)

        work = re.sub(r"\x00(\d+)\x00", _restore, work)
        return re.sub(r"\s+", " ", work).strip()

    def _map_functions(self, work: str) -> str:
        simple_arg = r"([^(),]+)"
        replacements: list[tuple[str, str]] = [
            (rf"\bNVL\s*\(\s*{simple_arg}\s*,\s*{simple_arg}\)", r"(\1 if \1 is not None else \2)"),
            (rf"\bTO_CHAR\s*\(\s*{simple_arg}\)", r"str(\1)"),
            (rf"\bTO_NUMBER\s*\(\s*{simple_arg}\)", r"float(\1)"),
            (rf"\bUPPER\s*\(\s*{simple_arg}\)", r"\1.upper()"),
            (rf"\bLOWER\s*\(\s*{simple_arg}\)", r"\1.lower()"),
            (rf"\bTRIM\s*\(\s*{simple_arg}\)", r"\1.strip()"),
            (rf"\bLENGTH\s*\(\s*{simple_arg}\)", r"len(\1)"),
            (rf"\bABS\s*\(\s*{simple_arg}\)", r"abs(\1)"),
            (rf"\bROUND\s*\(\s*{simple_arg}\s*,\s*{simple_arg}\)", r"round(\1, \2)"),
            (rf"\bROUND\s*\(\s*{simple_arg}\)", r"round(\1)"),
            (rf"\bMOD\s*\(\s*{simple_arg}\s*,\s*{simple_arg}\)", r"(\1 % \2)"),
        ]
        for pattern, repl in replacements:
            work = re.sub(pattern, repl, work, flags=re.I)
        if re.search(r"\bSYSDATE\b|\bSYSTIMESTAMP\b", work, flags=re.I):
            self.uses_datetime = True
            work = re.sub(r"\bSYSDATE\b|\bSYSTIMESTAMP\b", "datetime.now()", work, flags=re.I)
        return work

    def _convert_concat(self, work: str) -> str:
        if "||" not in work:
            return work
        parts = [p.strip() for p in work.split("||")]
        wrapped: list[str] = []
        for part in parts:
            if part.startswith("\x00") or part.startswith("str(") or part.startswith("f'"):
                wrapped.append(part)
            else:
                wrapped.append(f"str({part})")
        return " + ".join(wrapped)


# ---------------------------------------------------------------------------
# SQL helpers
# ---------------------------------------------------------------------------


def _bind_sql(
    sql: str, known_vars: set[str], record_vars: set[str] | None = None
) -> tuple[str, list[tuple[str, str]]]:
    """SQL 내 PL/SQL 변수/레코드 필드 참조를 :bind 파라미터로 치환한다.

    Returns (bound_sql, [(bind_name, python_value_expr), ...]).
    """
    binds: list[tuple[str, str]] = []
    lowered = {v.lower() for v in known_vars}
    records = {v.lower() for v in (record_vars or set())}

    def _add_bind(name: str, value_expr: str) -> str:
        if not any(b == name for b, _ in binds):
            binds.append((name, value_expr))
        return f":{name}"

    def _replace_record(match: re.Match[str]) -> str:
        base, field_name = match.group(1).lower(), match.group(2).lower()
        if base in records:
            return _add_bind(f"{base}_{field_name}", f'{base}["{field_name}"]')
        return match.group(0)

    def _replace_var(match: re.Match[str]) -> str:
        word = match.group(0)
        if word.lower() in lowered:
            return _add_bind(word.lower(), word.lower())
        return word

    def _transform_segment(segment: str) -> str:
        segment = re.sub(r"\b(\w+)\.(\w+)\b", _replace_record, segment)
        return re.sub(r"(?<![.:])\b[A-Za-z_]\w*\b(?!\.)", _replace_var, segment)

    masked_parts: list[str] = []
    last = 0
    for lit in _STR_LIT.finditer(sql):
        masked_parts.append(_transform_segment(sql[last : lit.start()]))
        masked_parts.append(lit.group(0))
        last = lit.end()
    masked_parts.append(_transform_segment(sql[last:]))
    return "".join(masked_parts), binds


def _params_dict(binds: list[tuple[str, str]]) -> str:
    inner = ", ".join(f'"{name}": {value}' for name, value in binds)
    return "{" + inner + "}"


_SELECT_INTO = re.compile(
    r"^SELECT\s+(?P<cols>.+?)\s+(?P<bulk>BULK\s+COLLECT\s+)?INTO\s+(?P<into>.+?)\s+FROM\s+(?P<rest>.+)$",
    re.IGNORECASE | re.DOTALL,
)
_SIMPLE_FROM = re.compile(
    r"^(?P<table>\w+)(?:\s+(?P<alias>\w+))?(?:\s+WHERE\s+(?P<where>.+))?$",
    re.IGNORECASE | re.DOTALL,
)
_SIMPLE_COND = re.compile(
    r"^(?:\w+\.)?(?P<col>\w+)\s*=\s*(?P<value>[\w.']+)$", re.IGNORECASE
)


# ---------------------------------------------------------------------------
# Transformer
# ---------------------------------------------------------------------------


class PlsqlTransformer:
    """파싱된 PL/SQL 서브프로그램을 Python 비동기 함수로 변환한다."""

    def transform(self, parsed: ParseResult) -> ModuleResult:
        functions = [self._transform_subprogram(sub) for sub in parsed.subprograms]
        module_code = self._assemble_module(functions)
        return ModuleResult(
            code=module_code, functions=functions, warnings=list(parsed.warnings)
        )

    # -- module assembly ------------------------------------------------------

    def _assemble_module(self, functions: list[ConvertedFunction]) -> str:
        imports: set[str] = {
            "import logging",
            "from typing import Any, Optional",
            "from sqlalchemy import text",
            "from sqlalchemy.ext.asyncio import AsyncSession",
            "from sqlalchemy.exc import SQLAlchemyError",
        }
        for func in functions:
            imports |= func.imports

        stdlib = sorted(i for i in imports if not i.split()[1].startswith("sqlalchemy"))
        thirdparty_raw = [i for i in imports if i.split()[1].startswith("sqlalchemy")]

        # "from sqlalchemy import X" 계열은 한 줄로 병합 / merge core imports
        core_prefix = "from sqlalchemy import "
        core_names: set[str] = set()
        others: list[str] = []
        for imp in thirdparty_raw:
            if imp.startswith(core_prefix):
                core_names.update(n.strip() for n in imp[len(core_prefix):].split(","))
            else:
                others.append(imp)
        thirdparty = sorted(others)
        if core_names:
            thirdparty.insert(0, core_prefix + ", ".join(sorted(core_names)))

        header = [
            '"""sql2py 자동 생성 모듈 / Auto-generated by sql2py.',
            "",
            "Oracle PL/SQL -> Python SQLAlchemy 2.0 (async) conversion result.",
            "TODO 주석이 있는 부분은 수동 검토가 필요합니다 / review TODO comments.",
            '"""',
            "",
            "from __future__ import annotations",
            "",
            *stdlib,
            "",
            *thirdparty,
            "",
            "logger = logging.getLogger(__name__)",
            "",
            "",
        ]
        bodies = "\n\n\n".join(func.code for func in functions)
        return "\n".join(header) + bodies + "\n"

    # -- single subprogram ------------------------------------------------------

    def _transform_subprogram(self, sub: PlsqlSubprogram) -> ConvertedFunction:
        purpose_ko, purpose_en = _purpose_for(sub.name)
        func = ConvertedFunction(
            original_name=sub.name,
            python_name=snake_case(sub.name),
            kind=sub.kind.value,
            package=sub.package,
            code="",
            docstring_purpose_ko=purpose_ko,
            docstring_purpose_en=purpose_en,
            original_source=sub.source,
        )

        # 파라미터 타입 매핑
        for param in sub.parameters:
            mapped = map_oracle_type(param.data_type)
            func.imports.update(mapped.imports)
            if mapped.note:
                func.notes.append(f"{param.name}: {mapped.note}")
            entry = (snake_case(param.name), mapped.python_type, param.data_type)
            if param.direction != ParamDirection.OUT:
                func.in_params.append(entry)
            if param.direction != ParamDirection.IN:
                func.out_params.append(entry)

        # 반환 타입 결정 / return annotation
        if sub.kind is SubprogramKind.FUNCTION and sub.return_type:
            mapped = map_oracle_type(sub.return_type)
            func.imports.update(mapped.imports)
            func.return_annotation = f"Optional[{mapped.python_type}]"
        elif func.out_params:
            inner = ", ".join(f"Optional[{p[1]}]" for p in func.out_params)
            func.return_annotation = f"tuple[{inner}]" if len(func.out_params) > 1 else f"Optional[{func.out_params[0][1]}]"
        else:
            func.return_annotation = "None"

        func.code = self._render_function(sub, func)
        return func

    # -- function rendering ------------------------------------------------------

    def _render_function(self, sub: PlsqlSubprogram, func: ConvertedFunction) -> str:
        known_vars = {p.name for p in sub.parameters} | {v.name for v in sub.variables}
        record_vars = {
            v.name for v in sub.variables if v.data_type.upper().endswith("%ROWTYPE")
        }

        lines: list[str] = []
        params_sig = ", ".join(f"{n}: {t}" for n, t, _ in func.in_params)
        signature = f"async def {func.python_name}(session: AsyncSession"
        if params_sig:
            signature += f", {params_sig}"
        signature += f") -> {func.return_annotation}:"
        lines.append(signature)

        lines.extend(self._render_docstring(sub, func))

        # OUT 파라미터 초기화 / initialize OUT parameters as locals
        for name, pytype, _oracle in func.out_params:
            lines.append(f"{INDENT}{name}: Optional[{pytype}] = None")

        # 로컬 변수 선언 / local variable declarations
        expr_conv = _ExprConverter(known_vars, record_vars)
        for var in sub.variables:
            mapped = map_oracle_type(var.data_type)
            func.imports.update(mapped.imports)
            default = expr_conv.convert(var.default) if var.default else "None"
            annotation = mapped.python_type if var.default else f"Optional[{mapped.python_type}]"
            lines.append(f"{INDENT}{snake_case(var.name)}: {annotation} = {default}")

        has_handlers = bool(sub.exception_handlers)
        body_indent = 2 if has_handlers else 1
        emitter = _Emitter(base_indent=1)
        if has_handlers:
            emitter.open_block("try:")

        self._convert_statements(sub.body, sub, func, emitter, known_vars, record_vars)

        if has_handlers:
            for handler in sub.exception_handlers:
                py_exc = _ORACLE_EXCEPTION_MAP.get(handler.exception_name)
                if py_exc is None:
                    py_exc = "Exception"
                    func.notes.append(
                        f"사용자 정의 예외 {handler.exception_name} -> Exception 으로 매핑됨"
                    )
                if py_exc in ("NoResultFound", "MultipleResultsFound"):
                    func.imports.add(f"from sqlalchemy.exc import {py_exc}")
                elif py_exc == "IntegrityError":
                    func.imports.add("from sqlalchemy.exc import IntegrityError")
                emitter.switch_block(f"except {py_exc} as exc:")
                if handler.exception_name == "OTHERS":
                    emitter.line(
                        f'logger.error("{func.python_name} error: %s", exc)'
                    )
                self._convert_statements(
                    handler.body, sub, func, emitter, known_vars, record_vars,
                    in_handler=True,
                )
            emitter.close_all()
        else:
            emitter.close_all()

        lines.extend(emitter.lines)
        _ = body_indent  # documented for clarity; emitter tracks indentation

        # 최종 반환 / trailing return for procedures with OUT params
        if sub.kind is SubprogramKind.PROCEDURE:
            if len(func.out_params) > 1:
                names = ", ".join(p[0] for p in func.out_params)
                lines.append(f"{INDENT}return {names}")
            elif len(func.out_params) == 1:
                lines.append(f"{INDENT}return {func.out_params[0][0]}")
        else:
            lines.append(f"{INDENT}return None")

        if expr_conv.uses_datetime:
            func.imports.add("from datetime import datetime")
        func.notes.extend(expr_conv.notes)
        return "\n".join(lines)

    def _render_docstring(
        self, sub: PlsqlSubprogram, func: ConvertedFunction
    ) -> list[str]:
        pkg = f" (Package: {sub.package})" if sub.package else ""
        lines = [
            f'{INDENT}"""',
            f"{INDENT}{func.docstring_purpose_ko} / {func.docstring_purpose_en}{pkg}",
            f"{INDENT}",
            f"{INDENT}원본 PL/SQL {sub.kind.value.upper()}: {sub.name}",
            f"{INDENT}",
            f"{INDENT}Args:",
            f"{INDENT}    session: AsyncSession - 비동기 DB 세션 / async DB session",
        ]
        for name, pytype, oracle in func.in_params:
            lines.append(
                f"{INDENT}    {name}: {pytype} - Oracle {oracle} (IN)"
            )
        lines.append(f"{INDENT}")
        lines.append(f"{INDENT}Returns:")
        if func.out_params:
            outs = ", ".join(f"{n} ({o})" for n, _, o in func.out_params)
            lines.append(f"{INDENT}    {func.return_annotation}: OUT 파라미터 {outs}")
        else:
            lines.append(f"{INDENT}    {func.return_annotation}")
        lines.append(f'{INDENT}"""')
        return lines

    # -- statement conversion ------------------------------------------------------

    def _convert_statements(
        self,
        body: str,
        sub: PlsqlSubprogram,
        func: ConvertedFunction,
        emitter: _Emitter,
        known_vars: set[str],
        record_vars: set[str],
        *,
        in_handler: bool = False,
    ) -> None:
        expr = _ExprConverter(known_vars, record_vars)
        cursors = {c.name.lower(): c for c in sub.cursors}
        pieces = self._split_statements(body)
        open_control = 0

        for piece in pieces:
            stmt = piece.strip()
            while stmt:
                stmt, opened, closed = self._handle_control_prefix(
                    stmt, emitter, expr, cursors, known_vars, record_vars, func
                )
                open_control += opened - closed
                if opened or closed:
                    continue
                break
            if not stmt:
                continue
            self._convert_single(
                stmt, sub, func, emitter, expr, cursors, known_vars,
                record_vars, in_handler=in_handler,
            )

        # 잔여 제어 블록 정리 (파싱 불완전 대비)
        while open_control > 0:
            emitter.close_block()
            open_control -= 1
        if expr.uses_datetime:
            func.imports.add("from datetime import datetime")
        func.notes.extend(expr.notes)

    def _split_statements(self, body: str) -> list[str]:
        parts: list[str] = []
        depth = 0
        current: list[str] = []
        in_string = False
        for ch in body:
            if ch == "'":
                in_string = not in_string
            if not in_string:
                if ch == "(":
                    depth += 1
                elif ch == ")":
                    depth -= 1
                elif ch == ";" and depth == 0:
                    parts.append("".join(current))
                    current = []
                    continue
            current.append(ch)
        if "".join(current).strip():
            parts.append("".join(current))
        return parts

    def _handle_control_prefix(
        self,
        stmt: str,
        emitter: _Emitter,
        expr: _ExprConverter,
        cursors: dict[str, object],
        known_vars: set[str],
        record_vars: set[str],
        func: ConvertedFunction,
    ) -> tuple[str, int, int]:
        """제어 구조 접두어를 처리하고 (남은 문장, 연 블록 수, 닫은 블록 수) 반환."""
        upper = stmt.upper()

        if upper.startswith("END IF") or upper.startswith("END LOOP") or upper == "END":
            emitter.close_block()
            rest = re.sub(r"^END(\s+(IF|LOOP|CASE))?\s*", "", stmt, flags=re.I)
            return rest, 0, 1

        if upper.startswith("ELSIF"):
            match = re.match(r"ELSIF\s+(.+?)\s+THEN\b(.*)", stmt, re.I | re.S)
            if match:
                emitter.switch_block(f"elif {expr.convert(match.group(1))}:")
                return match.group(2).strip(), 1, 1

        if upper.startswith("ELSE"):
            emitter.switch_block("else:")
            return stmt[4:].strip(), 1, 1

        if upper.startswith("IF "):
            match = re.match(r"IF\s+(.+?)\s+THEN\b(.*)", stmt, re.I | re.S)
            if match:
                emitter.open_block(f"if {expr.convert(match.group(1))}:")
                return match.group(2).strip(), 1, 0

        # FOR i IN 1..10 LOOP / FOR rec IN cursor LOOP / FOR rec IN (SELECT..) LOOP
        for_match = re.match(
            r"FOR\s+(?P<var>\w+)\s+IN\s+(?P<iter>.+?)\s+LOOP\b(?P<rest>.*)",
            stmt,
            re.I | re.S,
        )
        if for_match:
            var = for_match.group("var").lower()
            iterable = for_match.group("iter").strip()
            rest = for_match.group("rest").strip()
            range_match = re.match(r"^(?:REVERSE\s+)?(.+?)\s*\.\.\s*(.+)$", iterable, re.S)
            if range_match and "SELECT" not in iterable.upper():
                low = expr.convert(range_match.group(1))
                high = expr.convert(range_match.group(2))
                emitter.open_block(f"for {var} in range({low}, {high} + 1):")
                return rest, 1, 0
            # 커서 or 인라인 SELECT
            record_vars.add(var)
            expr.record_vars.add(var)
            query: str | None = None
            cursor = cursors.get(iterable.lower())
            if cursor is not None:
                query = cursor.query  # type: ignore[attr-defined]
            elif iterable.startswith("(") and iterable.endswith(")"):
                query = iterable[1:-1].strip()
            if query is not None:
                bound_sql, binds = _bind_sql(query, known_vars, record_vars)
                emitter.line(f"stream_{var} = await session.stream(")
                emitter.line(f'{INDENT}text("""{bound_sql}"""),')
                if binds:
                    emitter.line(f"{INDENT}{_params_dict(binds)},")
                emitter.line(")")
                emitter.open_block(f"async for {var} in stream_{var}.mappings():")
                return rest, 1, 0
            func.notes.append(f"FOR 루프 반복 대상 미해석: {iterable}")
            emitter.comment(f"TODO: unresolved loop iterable: {iterable}")
            emitter.open_block(f"for {var} in []:  # FIXME")
            return rest, 1, 0

        while_match = re.match(r"WHILE\s+(.+?)\s+LOOP\b(.*)", stmt, re.I | re.S)
        if while_match:
            emitter.open_block(f"while {expr.convert(while_match.group(1))}:")
            return while_match.group(2).strip(), 1, 0

        if upper.startswith("LOOP"):
            emitter.open_block("while True:")
            return stmt[4:].strip(), 1, 0

        if upper.startswith("BEGIN"):
            return stmt[5:].strip(), 0, 0  # 중첩 BEGIN 은 무시 (플랫 변환)

        return stmt, 0, 0

    def _convert_single(
        self,
        stmt: str,
        sub: PlsqlSubprogram,
        func: ConvertedFunction,
        emitter: _Emitter,
        expr: _ExprConverter,
        cursors: dict[str, object],
        known_vars: set[str],
        record_vars: set[str],
        *,
        in_handler: bool,
    ) -> None:
        upper = stmt.upper()

        if upper == "NULL":
            emitter.line("pass")
            return

        exit_match = re.match(r"EXIT(?:\s+WHEN\s+(.+))?$", stmt, re.I | re.S)
        if exit_match:
            if exit_match.group(1):
                emitter.open_block(f"if {expr.convert(exit_match.group(1))}:")
                emitter.line("break")
                emitter.close_block()
            else:
                emitter.line("break")
            return

        if upper.startswith("COMMIT"):
            emitter.line("await session.commit()")
            return
        if upper.startswith("ROLLBACK"):
            emitter.line("await session.rollback()")
            return

        dbms_match = re.match(
            r"DBMS_OUTPUT\.PUT_LINE\s*\((?P<arg>.+)\)$", stmt, re.I | re.S
        )
        if dbms_match:
            arg = expr.convert(dbms_match.group("arg"))
            if in_handler:
                arg = re.sub(r"\bsqlerrm\b", "str(exc)", arg)
            emitter.line(f"logger.info({arg})")
            return

        rae_match = re.match(
            r"RAISE_APPLICATION_ERROR\s*\(\s*(?P<code>-?\d+)\s*,\s*(?P<msg>.+)\)$",
            stmt,
            re.I | re.S,
        )
        if rae_match:
            code = rae_match.group("code")
            msg = expr.convert(rae_match.group("msg"))
            if in_handler:
                msg = re.sub(r"\bsqlerrm\b", "str(exc)", msg)
            emitter.line(f'raise RuntimeError(f"ORA{code}: {{{msg}}}")')
            return

        if upper == "RAISE":
            emitter.line("raise")
            return
        raise_match = re.match(r"RAISE\s+(\w+)$", stmt, re.I)
        if raise_match:
            emitter.line(f'raise RuntimeError("{raise_match.group(1)}")')
            func.notes.append(f"RAISE {raise_match.group(1)} -> RuntimeError 매핑")
            return

        return_match = re.match(r"RETURN\b(.*)$", stmt, re.I | re.S)
        if return_match:
            value = return_match.group(1).strip()
            emitter.line(f"return {expr.convert(value)}" if value else "return None")
            return

        select_match = _SELECT_INTO.match(stmt)
        if select_match:
            self._convert_select_into(
                select_match, emitter, expr, known_vars, record_vars, func
            )
            return

        if re.match(r"^(INSERT|UPDATE|DELETE)\b", upper):
            bound_sql, binds = _bind_sql(stmt, known_vars, record_vars)
            emitter.line("result = await session.execute(")
            emitter.line(f'{INDENT}text("""{bound_sql}"""),')
            if binds:
                emitter.line(f"{INDENT}{_params_dict(binds)},")
            emitter.line(")")
            return

        if upper.startswith("MERGE"):
            self._convert_merge(stmt, emitter, known_vars, record_vars, func)
            return

        open_match = re.match(r"OPEN\s+(\w+)(?:\s*\((?P<args>.*)\))?$", stmt, re.I | re.S)
        if open_match and open_match.group(1).lower() in cursors:
            cursor = cursors[open_match.group(1).lower()]
            name = open_match.group(1).lower()
            bound_sql, binds = _bind_sql(cursor.query, known_vars, record_vars)  # type: ignore[attr-defined]
            emitter.line(f"stream_{name} = await session.stream(")
            emitter.line(f'{INDENT}text("""{bound_sql}"""),')
            if binds:
                emitter.line(f"{INDENT}{_params_dict(binds)},")
            emitter.line(")")
            return

        fetch_match = re.match(
            r"FETCH\s+(?P<cur>\w+)\s+INTO\s+(?P<into>.+)$", stmt, re.I | re.S
        )
        if fetch_match:
            name = fetch_match.group("cur").lower()
            targets = ", ".join(
                snake_case(v) for v in _split_vars(fetch_match.group("into"))
            )
            emitter.line(f"__row_{name} = await stream_{name}.fetchone()")
            emitter.open_block(f"if __row_{name} is not None:")
            emitter.line(f"{targets} = __row_{name}" if "," in targets else f"{targets} = __row_{name}[0]")
            emitter.close_block()
            return

        close_match = re.match(r"CLOSE\s+(\w+)$", stmt, re.I)
        if close_match:
            emitter.line(f"await stream_{close_match.group(1).lower()}.close()")
            return

        assign_match = re.match(r"^(?P<target>[\w.]+)\s*:=\s*(?P<value>.+)$", stmt, re.S)
        if assign_match:
            target = expr.convert(assign_match.group("target"))
            value = expr.convert(assign_match.group("value"))
            if in_handler:
                value = re.sub(r"\bsqlerrm\b", "str(exc)", value)
            # NEXTVAL 처리 / sequence handling
            value, seq_used = _convert_nextval(value)
            if seq_used:
                func.imports.add("from sqlalchemy import Sequence, select")
            emitter.line(f"{target} = {value}")
            return

        call_match = re.match(r"^(?P<name>\w+)\s*\((?P<args>.*)\)$", stmt, re.S)
        if call_match:
            args = ", ".join(
                expr.convert(a) for a in _split_top_level_args(call_match.group("args"))
            )
            callee = snake_case(call_match.group("name"))
            joined = f", {args}" if args else ""
            emitter.line(f"await {callee}(session{joined})")
            func.notes.append(f"프로시저 호출 {call_match.group('name')} -> await {callee}() (시그니처 확인 필요)")
            return

        emitter.comment(f"TODO: 변환하지 못한 구문 / unconverted statement: {stmt[:120]}")
        func.notes.append(f"미변환 구문: {stmt[:80]}")

    # -- SELECT INTO ------------------------------------------------------

    def _convert_select_into(
        self,
        match: re.Match[str],
        emitter: _Emitter,
        expr: _ExprConverter,
        known_vars: set[str],
        record_vars: set[str],
        func: ConvertedFunction,
    ) -> None:
        cols = [c.strip() for c in _split_top_level_args(match.group("cols"))]
        targets = [snake_case(v) for v in _split_vars(match.group("into"))]
        rest = match.group("rest").strip()
        is_bulk = bool(match.group("bulk"))

        orm = self._try_orm_select(cols, rest, expr, func)
        if orm is not None:
            emitter.line("result = await session.execute(")
            for line in orm:
                emitter.line(f"{INDENT}{line}")
            emitter.line(")")
        else:
            sql = f"SELECT {match.group('cols')} FROM {rest}"
            bound_sql, binds = _bind_sql(sql, known_vars, record_vars)
            emitter.line("result = await session.execute(")
            emitter.line(f'{INDENT}text("""{bound_sql}"""),')
            if binds:
                emitter.line(f"{INDENT}{_params_dict(binds)},")
            emitter.line(")")

        if is_bulk:
            # BULK COLLECT: 전체 페치 (대용량은 yield_per/청크 권장)
            if len(cols) == 1 and len(targets) == 1:
                emitter.line(f"{targets[0]} = list(result.scalars().all())")
            else:
                emitter.line(f"{targets[0]} = result.fetchall()")
            emitter.comment("NOTE: 대용량이면 stream + partitions() 청크 처리 권장")
            return

        if len(targets) == 1:
            emitter.line(f"{targets[0]} = result.scalar_one()")
        else:
            emitter.line(f"{', '.join(targets)} = result.one()")
        func.imports.add("from sqlalchemy.exc import NoResultFound")

    def _try_orm_select(
        self,
        cols: list[str],
        rest: str,
        expr: _ExprConverter,
        func: ConvertedFunction,
    ) -> list[str] | None:
        """단순 단일 테이블 SELECT 는 ORM select() 로 변환 시도."""
        if any(not re.match(r"^\w+$", c) for c in cols):
            return None
        from_match = _SIMPLE_FROM.match(rest)
        if not from_match:
            return None
        table = from_match.group("table")
        if table.upper() in ("DUAL",):
            return None
        model = table_to_model(table)
        col_refs = ", ".join(f"{model}.{c.lower()}" for c in cols)
        lines = [f"select({col_refs})"]

        where = from_match.group("where")
        if where:
            conds = re.split(r"\bAND\b", where, flags=re.I)
            clauses: list[str] = []
            for cond in conds:
                cond_match = _SIMPLE_COND.match(cond.strip())
                if not cond_match:
                    return None
                clauses.append(
                    f"{model}.{cond_match.group('col').lower()} == {expr.convert(cond_match.group('value'))}"
                )
            lines.append(f".where({', '.join(clauses)})")
        func.imports.add("from sqlalchemy import select")
        func.notes.append(f"모델 import 필요 / import your mapped model: {model}")
        return lines

    # -- MERGE ------------------------------------------------------

    def _convert_merge(
        self,
        stmt: str,
        emitter: _Emitter,
        known_vars: set[str],
        record_vars: set[str],
        func: ConvertedFunction,
    ) -> None:
        """MERGE -> PostgreSQL INSERT ... ON CONFLICT (best-effort)."""
        merge_match = re.match(
            r"MERGE\s+INTO\s+(?P<table>\w+).*?"
            r"ON\s*\((?P<on>.+?)\).*?"
            r"WHEN\s+MATCHED\s+THEN\s+UPDATE\s+SET\s+(?P<set>.+?)"
            r"WHEN\s+NOT\s+MATCHED\s+THEN\s+INSERT\s*\((?P<cols>.+?)\)\s*"
            r"VALUES\s*\((?P<vals>.+?)\)\s*$",
            stmt,
            re.I | re.S,
        )
        if not merge_match:
            bound_sql, binds = _bind_sql(stmt, known_vars, record_vars)
            emitter.comment("TODO: MERGE 문 수동 변환 필요 / manual conversion needed")
            emitter.line("result = await session.execute(")
            emitter.line(f'{INDENT}text("""{bound_sql}"""),')
            if binds:
                emitter.line(f"{INDENT}{_params_dict(binds)},")
            emitter.line(")")
            func.notes.append("MERGE 문: 원본 SQL 유지 (Oracle 전용, 수동 변환 필요)")
            return

        table = merge_match.group("table").lower()
        conflict_cols = re.findall(r"\.?(\w+)\s*=", merge_match.group("on"))
        cols = [c.strip().lower() for c in merge_match.group("cols").split(",")]
        emitter.comment(f"MERGE INTO {table} -> PostgreSQL INSERT ... ON CONFLICT")
        emitter.line(f"insert_stmt = pg_insert({table_to_model(table)}).values(")
        for col in cols:
            emitter.line(f'{INDENT}{col}={col},')
        emitter.line(")")
        emitter.line("upsert_stmt = insert_stmt.on_conflict_do_update(")
        emitter.line(f"{INDENT}index_elements={[c.lower() for c in conflict_cols[:1]]!r},")
        emitter.line(
            f"{INDENT}set_={{c.name: c for c in insert_stmt.excluded if not c.primary_key}},"
        )
        emitter.line(")")
        emitter.line("await session.execute(upsert_stmt)")
        func.imports.add(
            "from sqlalchemy.dialects.postgresql import insert as pg_insert"
        )
        func.notes.append(f"MERGE -> ON CONFLICT 변환: values/제약조건 검토 필요 ({table})")


# ---------------------------------------------------------------------------
# module-level helpers
# ---------------------------------------------------------------------------


def _split_vars(raw: str) -> list[str]:
    return [v.strip() for v in raw.split(",") if v.strip()]


def _split_top_level_args(raw: str) -> list[str]:
    parts: list[str] = []
    depth = 0
    current: list[str] = []
    for ch in raw:
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        if ch == "," and depth == 0:
            parts.append("".join(current))
            current = []
        else:
            current.append(ch)
    if "".join(current).strip():
        parts.append("".join(current))
    return [p.strip() for p in parts]


_NEXTVAL = re.compile(r"\b(\w+)\.nextval\b", re.IGNORECASE)


def _convert_nextval(value: str) -> tuple[str, bool]:
    """SEQ.NEXTVAL -> SQLAlchemy Sequence next_value 호출."""
    used = bool(_NEXTVAL.search(value))
    converted = _NEXTVAL.sub(
        r'(await session.scalar(select(Sequence("\1").next_value())))', value
    )
    return converted, used
