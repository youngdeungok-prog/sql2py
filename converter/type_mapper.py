"""Oracle 타입 -> Python/SQLAlchemy 타입 매핑 모듈.

Oracle type -> Python / SQLAlchemy 2.0 type mapping utilities.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

# ---------------------------------------------------------------------------
# Constants (하드코딩 방지: 모든 매핑은 이 테이블에서만 관리한다)
# ---------------------------------------------------------------------------

ORACLE_TO_PYTHON: dict[str, str] = {
    # Character types
    "VARCHAR2": "str",
    "NVARCHAR2": "str",
    "VARCHAR": "str",
    "CHAR": "str",
    "NCHAR": "str",
    "CLOB": "str",
    "NCLOB": "str",
    "LONG": "str",
    "ROWID": "str",
    "UROWID": "str",
    "XMLTYPE": "str",
    # Numeric types
    "NUMBER": "int",  # NUMBER(p, s>0) 은 map_oracle_type 에서 float 처리
    "INTEGER": "int",
    "INT": "int",
    "SMALLINT": "int",
    "PLS_INTEGER": "int",
    "BINARY_INTEGER": "int",
    "SIMPLE_INTEGER": "int",
    "POSITIVE": "int",
    "NATURAL": "int",
    "FLOAT": "float",
    "REAL": "float",
    "BINARY_FLOAT": "float",
    "BINARY_DOUBLE": "float",
    "DECIMAL": "float",
    "NUMERIC": "float",
    # Date / time types
    "DATE": "datetime",
    "TIMESTAMP": "datetime",
    # Binary types
    "BLOB": "bytes",
    "RAW": "bytes",
    "LONG RAW": "bytes",
    "BFILE": "bytes",
    # Boolean
    "BOOLEAN": "bool",
}

ORACLE_TO_SQLALCHEMY: dict[str, str] = {
    "VARCHAR2": "String",
    "NVARCHAR2": "String",
    "VARCHAR": "String",
    "CHAR": "String",
    "NCHAR": "String",
    "CLOB": "Text",
    "NCLOB": "Text",
    "NUMBER": "Numeric",
    "INTEGER": "Integer",
    "INT": "Integer",
    "SMALLINT": "SmallInteger",
    "PLS_INTEGER": "Integer",
    "BINARY_INTEGER": "Integer",
    "FLOAT": "Float",
    "REAL": "Float",
    "BINARY_FLOAT": "Float",
    "BINARY_DOUBLE": "Float",
    "DATE": "DateTime",
    "TIMESTAMP": "DateTime",
    "BLOB": "LargeBinary",
    "RAW": "LargeBinary",
    "BOOLEAN": "Boolean",
}

#: Python 타입별로 필요한 import 문 / Required imports per Python type
PYTHON_TYPE_IMPORTS: dict[str, str] = {
    "datetime": "from datetime import datetime",
    "date": "from datetime import date",
    "Decimal": "from decimal import Decimal",
    "Any": "from typing import Any",
}

_TYPE_WITH_ARGS = re.compile(
    r"^(?P<base>[A-Z_][A-Z0-9_ ]*?)\s*\(\s*(?P<p>\d+|\*)\s*(?:,\s*(?P<s>-?\d+)\s*)?\)$",
    re.IGNORECASE,
)
_ROWTYPE = re.compile(r"^(?P<ref>[\w.]+)%ROWTYPE$", re.IGNORECASE)
_COLTYPE = re.compile(r"^(?P<ref>[\w.]+)%TYPE$", re.IGNORECASE)
_TIMESTAMP_TZ = re.compile(r"^TIMESTAMP\b.*", re.IGNORECASE)

FALLBACK_PYTHON_TYPE = "Any"


@dataclass(frozen=True)
class MappedType:
    """Oracle 타입 매핑 결과 / Result of mapping one Oracle type."""

    python_type: str
    imports: tuple[str, ...] = field(default_factory=tuple)
    note: str | None = None


def normalize_oracle_type(oracle_type: str) -> str:
    """공백/대소문자를 정규화한 Oracle 타입 문자열을 돌려준다."""
    return re.sub(r"\s+", " ", oracle_type.strip()).upper()


def map_oracle_type(oracle_type: str) -> MappedType:
    """Oracle 데이터 타입 문자열을 Python 타입 힌트로 변환한다.

    Map an Oracle data type string to a Python type hint.

    Examples:
        NUMBER          -> int
        NUMBER(10, 2)   -> float
        VARCHAR2(100)   -> str
        EMP%ROWTYPE     -> dict[str, Any]
        EMP.SAL%TYPE    -> Any (원본 컬럼 타입을 알 수 없음)
    """
    normalized = normalize_oracle_type(oracle_type)

    row_match = _ROWTYPE.match(normalized)
    if row_match:
        return MappedType(
            python_type="dict[str, Any]",
            imports=(PYTHON_TYPE_IMPORTS["Any"],),
            note=f"{row_match.group('ref')}%ROWTYPE -> dict[str, Any] (TypedDict 권장)",
        )

    col_match = _COLTYPE.match(normalized)
    if col_match:
        return MappedType(
            python_type=FALLBACK_PYTHON_TYPE,
            imports=(PYTHON_TYPE_IMPORTS["Any"],),
            note=f"{col_match.group('ref')}%TYPE: 원본 컬럼 타입 확인 필요 / verify source column type",
        )

    args_match = _TYPE_WITH_ARGS.match(normalized)
    if args_match:
        base = normalize_oracle_type(args_match.group("base"))
        scale = args_match.group("s")
        if base in {"NUMBER", "DECIMAL", "NUMERIC"}:
            if scale is not None and scale != "0":
                return MappedType(python_type="float")
            return MappedType(python_type="int")
        return _map_base(base)

    if _TIMESTAMP_TZ.match(normalized):
        return MappedType(
            python_type="datetime",
            imports=(PYTHON_TYPE_IMPORTS["datetime"],),
        )

    return _map_base(normalized)


def _map_base(base: str) -> MappedType:
    python_type = ORACLE_TO_PYTHON.get(base)
    if python_type is None:
        return MappedType(
            python_type=FALLBACK_PYTHON_TYPE,
            imports=(PYTHON_TYPE_IMPORTS["Any"],),
            note=f"알 수 없는 Oracle 타입 / unknown Oracle type: {base}",
        )
    imports = ()
    if python_type in PYTHON_TYPE_IMPORTS:
        imports = (PYTHON_TYPE_IMPORTS[python_type],)
    return MappedType(python_type=python_type, imports=imports)


def map_to_sqlalchemy(oracle_type: str) -> str:
    """Oracle 타입을 SQLAlchemy 컬럼 타입 이름으로 변환한다."""
    normalized = normalize_oracle_type(oracle_type)
    args_match = _TYPE_WITH_ARGS.match(normalized)
    if args_match:
        normalized = normalize_oracle_type(args_match.group("base"))
    return ORACLE_TO_SQLALCHEMY.get(normalized, "String")
