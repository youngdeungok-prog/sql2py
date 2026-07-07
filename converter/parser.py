"""PL/SQL 파서 모듈 — 정규식 + 상태 머신 기반.

Regex + state-machine based PL/SQL parser. Extracts procedures, functions
and package bodies into structured dataclasses for the transformer.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path

# ---------------------------------------------------------------------------
# Data model
# ---------------------------------------------------------------------------


class SubprogramKind(str, Enum):
    PROCEDURE = "procedure"
    FUNCTION = "function"


class ParamDirection(str, Enum):
    IN = "IN"
    OUT = "OUT"
    IN_OUT = "IN OUT"


@dataclass
class PlsqlParameter:
    name: str
    direction: ParamDirection
    data_type: str
    default: str | None = None


@dataclass
class PlsqlCursor:
    name: str
    query: str
    parameters: list[str] = field(default_factory=list)


@dataclass
class PlsqlVariable:
    name: str
    data_type: str
    default: str | None = None


@dataclass
class ExceptionHandler:
    exception_name: str  # NO_DATA_FOUND, OTHERS, ...
    body: str


@dataclass
class PlsqlSubprogram:
    kind: SubprogramKind
    name: str
    parameters: list[PlsqlParameter] = field(default_factory=list)
    return_type: str | None = None
    variables: list[PlsqlVariable] = field(default_factory=list)
    cursors: list[PlsqlCursor] = field(default_factory=list)
    body: str = ""
    exception_handlers: list[ExceptionHandler] = field(default_factory=list)
    source: str = ""
    package: str | None = None

    @property
    def in_params(self) -> list[PlsqlParameter]:
        return [p for p in self.parameters if p.direction != ParamDirection.OUT]

    @property
    def out_params(self) -> list[PlsqlParameter]:
        return [p for p in self.parameters if p.direction != ParamDirection.IN]


@dataclass
class ParseResult:
    subprograms: list[PlsqlSubprogram] = field(default_factory=list)
    packages: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Lexical helpers
# ---------------------------------------------------------------------------

_LINE_COMMENT = re.compile(r"--[^\n]*")
_BLOCK_COMMENT = re.compile(r"/\*.*?\*/", re.DOTALL)
_STRING_LITERAL = re.compile(r"'(?:[^']|'')*'")

# 블록 깊이 추적용 토큰 / tokens that open or close a block
_BLOCK_TOKEN = re.compile(
    r"\b(BEGIN|CASE|IF|LOOP|END)\b(\s+(?:IF|LOOP|CASE))?", re.IGNORECASE
)

_PACKAGE_BODY_HEADER = re.compile(
    r"CREATE\s+(?:OR\s+REPLACE\s+)?PACKAGE\s+BODY\s+(?:\"?\w+\"?\.)?\"?(?P<name>\w+)\"?\s+(?:IS|AS)\b",
    re.IGNORECASE,
)
_PACKAGE_SPEC_HEADER = re.compile(
    r"CREATE\s+(?:OR\s+REPLACE\s+)?PACKAGE\s+(?!BODY)(?:\"?\w+\"?\.)?\"?(?P<name>\w+)\"?\s+(?:IS|AS)\b",
    re.IGNORECASE,
)
_SUBPROGRAM_HEADER = re.compile(
    r"(?:CREATE\s+(?:OR\s+REPLACE\s+)?)?(?P<kind>PROCEDURE|FUNCTION)\s+(?:\"?\w+\"?\.)?\"?(?P<name>\w+)\"?",
    re.IGNORECASE,
)
_RETURN_CLAUSE = re.compile(
    r"\bRETURN\s+(?P<type>[\w.%]+(?:\s*\(\s*\d+\s*(?:,\s*\d+\s*)?\))?)", re.IGNORECASE
)
_CURSOR_DECL = re.compile(
    r"\bCURSOR\s+(?P<name>\w+)\s*(?:\((?P<params>[^)]*)\))?\s+IS\b", re.IGNORECASE
)
_EXCEPTION_KEYWORD = re.compile(r"\bEXCEPTION\b", re.IGNORECASE)
_WHEN_HANDLER = re.compile(r"\bWHEN\s+(?P<name>\w+)\s+THEN\b", re.IGNORECASE)


def strip_comments(sql: str) -> str:
    """주석을 공백으로 치환한다 (오프셋/문자열 리터럴 보존).

    Blank out comments while preserving offsets and string literals.
    """
    # 문자열 리터럴 내부의 '--' 를 보호하기 위해 리터럴을 마스킹한 사본에서 주석 위치 탐색
    masked = _STRING_LITERAL.sub(lambda m: "'" + " " * (len(m.group(0)) - 2) + "'", sql)

    comment_spans: list[tuple[int, int]] = []

    def _record(match: re.Match[str]) -> str:
        comment_spans.append(match.span())
        return "".join(ch if ch == "\n" else " " for ch in match.group(0))

    masked = _BLOCK_COMMENT.sub(_record, masked)
    _LINE_COMMENT.sub(_record, masked)

    # 주석 구간만 원본에서 공백 처리 (리터럴 내용은 그대로 유지)
    result = list(sql)
    for start, end in comment_spans:
        for i in range(start, end):
            if result[i] != "\n":
                result[i] = " "
    return "".join(result)


def _find_matching_paren(text: str, open_pos: int) -> int:
    """open_pos 의 '(' 와 짝이 되는 ')' 인덱스를 돌려준다."""
    depth = 0
    for i in range(open_pos, len(text)):
        if text[i] == "(":
            depth += 1
        elif text[i] == ")":
            depth -= 1
            if depth == 0:
                return i
    raise ValueError("Unbalanced parenthesis in PL/SQL source")


def _split_top_level(text: str, sep: str = ",") -> list[str]:
    """괄호 깊이 0 기준으로 분리한다. / Split on separator at paren depth zero."""
    parts: list[str] = []
    depth = 0
    current: list[str] = []
    for ch in text:
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        if ch == sep and depth == 0:
            parts.append("".join(current))
            current = []
        else:
            current.append(ch)
    if current:
        parts.append("".join(current))
    return [p.strip() for p in parts if p.strip()]


# ---------------------------------------------------------------------------
# Parser (state machine)
# ---------------------------------------------------------------------------


class PlsqlParser:
    """PL/SQL 소스 텍스트를 구조화된 객체로 파싱한다."""

    def parse(self, sql: str) -> ParseResult:
        result = ParseResult()
        clean = strip_comments(sql)

        consumed: list[tuple[int, int]] = []

        # 1) 패키지 바디 / package bodies
        for pkg_match in _PACKAGE_BODY_HEADER.finditer(clean):
            pkg_name = pkg_match.group("name")
            result.packages.append(pkg_name)
            end = self._parse_package_body(
                clean, sql, pkg_match.end(), pkg_name, result
            )
            consumed.append((pkg_match.start(), end))

        # 패키지 스펙은 변환 대상이 아니므로 소비 처리만 한다
        for spec_match in _PACKAGE_SPEC_HEADER.finditer(clean):
            end = self._skip_block(clean, spec_match.end())
            consumed.append((spec_match.start(), end))
            result.warnings.append(
                f"Package spec '{spec_match.group('name')}' skipped (body only is converted)"
            )

        # 2) 독립 프로시저/함수 / standalone subprograms
        for header in _SUBPROGRAM_HEADER.finditer(clean):
            if any(start <= header.start() < end for start, end in consumed):
                continue
            if "CREATE" not in header.group(0).upper():
                continue  # 독립 객체는 CREATE 로 시작해야 한다
            sub, end = self._parse_subprogram(clean, sql, header, package=None)
            if sub is not None:
                result.subprograms.append(sub)
                consumed.append((header.start(), end))

        return result

    def parse_file(self, path: str | Path) -> ParseResult:
        text = Path(path).read_text(encoding="utf-8")
        return self.parse(text)

    # -- package ------------------------------------------------------------

    def _parse_package_body(
        self,
        clean: str,
        original: str,
        pos: int,
        pkg_name: str,
        result: ParseResult,
    ) -> int:
        """패키지 바디 내부의 서브프로그램들을 파싱한다. 종료 인덱스를 반환."""
        depth = 0
        i = pos
        while i < len(clean):
            header = _SUBPROGRAM_HEADER.search(clean, i)
            end_token = _BLOCK_TOKEN.search(clean, i)
            if header is not None and (
                end_token is None or header.start() <= end_token.start()
            ):
                sub, sub_end = self._parse_subprogram(
                    clean, original, header, package=pkg_name
                )
                if sub is not None:
                    result.subprograms.append(sub)
                    i = sub_end
                    continue
                i = header.end()
                continue
            if end_token is None:
                return len(clean)
            token = end_token.group(1).upper()
            if token == "END" and depth == 0:
                # 패키지 바디의 최종 END
                semi = clean.find(";", end_token.end())
                return semi + 1 if semi >= 0 else len(clean)
            if token in ("BEGIN", "IF", "LOOP", "CASE"):
                depth += 1
            elif token == "END":
                depth -= 1
            i = end_token.end()
        return len(clean)

    def _skip_block(self, clean: str, pos: int) -> int:
        """IS/AS 이후 블록을 건너뛰고 종료 인덱스를 반환한다 (스펙 등)."""
        depth = 0
        for match in _BLOCK_TOKEN.finditer(clean, pos):
            token = match.group(1).upper()
            if token in ("BEGIN", "IF", "LOOP", "CASE"):
                depth += 1
            elif token == "END":
                if depth == 0:
                    semi = clean.find(";", match.end())
                    return semi + 1 if semi >= 0 else len(clean)
                depth -= 1
        return len(clean)

    # -- subprogram ----------------------------------------------------------

    def _parse_subprogram(
        self,
        clean: str,
        original: str,
        header: re.Match[str],
        package: str | None,
    ) -> tuple[PlsqlSubprogram | None, int]:
        kind = SubprogramKind(header.group("kind").lower())
        name = header.group("name")
        cursor_pos = header.end()

        # 파라미터 목록 / parameter list
        parameters: list[PlsqlParameter] = []
        rest = clean[cursor_pos:]
        paren_offset = len(rest) - len(rest.lstrip())
        if rest.lstrip().startswith("("):
            open_pos = cursor_pos + paren_offset
            close_pos = _find_matching_paren(clean, open_pos)
            parameters = self._parse_parameters(clean[open_pos + 1 : close_pos])
            cursor_pos = close_pos + 1

        # RETURN 절 (함수) / return clause
        return_type: str | None = None
        is_as = re.compile(r"\b(IS|AS)\b", re.IGNORECASE).search(clean, cursor_pos)
        if is_as is None:
            return None, header.end()
        head_segment = clean[cursor_pos : is_as.start()]
        if kind is SubprogramKind.FUNCTION:
            ret = _RETURN_CLAUSE.search(head_segment)
            if ret:
                return_type = ret.group("type").strip()
        # 전방 선언(세미콜론으로 끝나는 스펙)인지 확인
        semi_before = clean.find(";", cursor_pos)
        if 0 <= semi_before < is_as.start():
            return None, semi_before + 1

        decl_start = is_as.end()

        # 선언부 끝(top-level BEGIN) 탐색 / find top-level BEGIN
        depth = 0
        body_begin: re.Match[str] | None = None
        for match in _BLOCK_TOKEN.finditer(clean, decl_start):
            token = match.group(1).upper()
            if token == "BEGIN" and depth == 0:
                body_begin = match
                break
            if token in ("BEGIN", "IF", "LOOP", "CASE"):
                depth += 1
            elif token == "END":
                depth -= 1
        if body_begin is None:
            return None, decl_start

        declarations = clean[decl_start : body_begin.start()]

        # 본문 끝(매칭되는 END) 탐색 / find the matching END for BEGIN
        depth = 1
        exception_pos: int | None = None
        body_end: re.Match[str] | None = None
        scan_pos = body_begin.end()
        while depth > 0:
            block = _BLOCK_TOKEN.search(clean, scan_pos)
            exc = _EXCEPTION_KEYWORD.search(clean, scan_pos)
            if exc is not None and (block is None or exc.start() < block.start()):
                if depth == 1 and exception_pos is None:
                    exception_pos = exc.start()
                scan_pos = exc.end()
                continue
            if block is None:
                return None, len(clean)
            token = block.group(1).upper()
            if token in ("BEGIN", "IF", "LOOP", "CASE"):
                depth += 1
            elif token == "END":
                depth -= 1
                if depth == 0:
                    body_end = block
            scan_pos = block.end()

        assert body_end is not None
        semi = clean.find(";", body_end.end())
        source_end = semi + 1 if semi >= 0 else body_end.end()

        if exception_pos is not None:
            body_text = clean[body_begin.end() : exception_pos]
            exception_text = clean[
                exception_pos + len("EXCEPTION") : body_end.start()
            ]
        else:
            body_text = clean[body_begin.end() : body_end.start()]
            exception_text = ""

        variables, cursors = self._parse_declarations(declarations)
        handlers = self._parse_exception_handlers(exception_text)

        sub = PlsqlSubprogram(
            kind=kind,
            name=name,
            parameters=parameters,
            return_type=return_type,
            variables=variables,
            cursors=cursors,
            body=body_text.strip(),
            exception_handlers=handlers,
            source=original[header.start() : source_end].strip(),
            package=package,
        )
        return sub, source_end

    def _parse_parameters(self, raw: str) -> list[PlsqlParameter]:
        params: list[PlsqlParameter] = []
        for chunk in _split_top_level(raw):
            match = re.match(
                r"^(?P<name>\w+)\s+"
                r"(?P<dir>IN\s+OUT|OUT|IN)?\s*"
                r"(?P<type>.+?)"
                r"(?:\s*(?::=|\bDEFAULT\b)\s*(?P<default>.+))?$",
                chunk.strip(),
                re.IGNORECASE | re.DOTALL,
            )
            if not match:
                continue
            direction_raw = (match.group("dir") or "IN").upper()
            direction = ParamDirection(re.sub(r"\s+", " ", direction_raw))
            params.append(
                PlsqlParameter(
                    name=match.group("name"),
                    direction=direction,
                    data_type=re.sub(r"\s+", " ", match.group("type").strip()),
                    default=(match.group("default") or None),
                )
            )
        return params

    def _parse_declarations(
        self, declarations: str
    ) -> tuple[list[PlsqlVariable], list[PlsqlCursor]]:
        variables: list[PlsqlVariable] = []
        cursors: list[PlsqlCursor] = []
        for stmt in _split_top_level(declarations, sep=";"):
            cursor_match = _CURSOR_DECL.match(stmt)
            if cursor_match:
                query = stmt[cursor_match.end() :].strip()
                cursor_params = []
                if cursor_match.group("params"):
                    cursor_params = [
                        p.split()[0]
                        for p in _split_top_level(cursor_match.group("params"))
                    ]
                cursors.append(
                    PlsqlCursor(
                        name=cursor_match.group("name"),
                        query=query,
                        parameters=cursor_params,
                    )
                )
                continue
            var_match = re.match(
                r"^(?P<name>\w+)\s+(?:CONSTANT\s+)?(?P<type>[\w.%]+(?:\s*\(\s*\d+\s*(?:,\s*\d+\s*)?\))?)"
                r"(?:\s*(?::=|\bDEFAULT\b)\s*(?P<default>.+))?$",
                stmt.strip(),
                re.IGNORECASE | re.DOTALL,
            )
            if var_match and var_match.group("name").upper() not in (
                "PRAGMA",
                "TYPE",
                "SUBTYPE",
            ):
                variables.append(
                    PlsqlVariable(
                        name=var_match.group("name"),
                        data_type=var_match.group("type"),
                        default=(var_match.group("default") or None),
                    )
                )
        return variables, cursors

    def _parse_exception_handlers(self, text: str) -> list[ExceptionHandler]:
        handlers: list[ExceptionHandler] = []
        matches = list(_WHEN_HANDLER.finditer(text))
        for i, match in enumerate(matches):
            end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
            handlers.append(
                ExceptionHandler(
                    exception_name=match.group("name").upper(),
                    body=text[match.end() : end].strip(),
                )
            )
        return handlers
