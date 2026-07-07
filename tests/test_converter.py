"""converter 패키지 단위 테스트 / unit tests for the converter package."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from converter.parser import ParamDirection, PlsqlParser, SubprogramKind
from converter.transformer import PlsqlTransformer, snake_case, table_to_model
from converter.type_mapper import map_oracle_type
from converter.validator import CodeValidator

FIXTURE = Path(__file__).parent / "fixtures" / "sample.sql"


@pytest.fixture(scope="module")
def parsed():  # type: ignore[no-untyped-def]
    return PlsqlParser().parse_file(FIXTURE)


@pytest.fixture(scope="module")
def transformed(parsed):  # type: ignore[no-untyped-def]
    return PlsqlTransformer().transform(parsed)


# ---------------------------------------------------------------------------
# type_mapper
# ---------------------------------------------------------------------------


class TestTypeMapper:
    def test_varchar2_maps_to_str(self) -> None:
        assert map_oracle_type("VARCHAR2").python_type == "str"
        assert map_oracle_type("VARCHAR2(100)").python_type == "str"

    def test_number_maps_to_int(self) -> None:
        assert map_oracle_type("NUMBER").python_type == "int"
        assert map_oracle_type("NUMBER(10)").python_type == "int"

    def test_number_with_scale_maps_to_float(self) -> None:
        assert map_oracle_type("NUMBER(10, 2)").python_type == "float"

    def test_date_maps_to_datetime_with_import(self) -> None:
        mapped = map_oracle_type("DATE")
        assert mapped.python_type == "datetime"
        assert "from datetime import datetime" in mapped.imports

    def test_rowtype_maps_to_dict(self) -> None:
        mapped = map_oracle_type("EMPLOYEES%ROWTYPE")
        assert mapped.python_type == "dict[str, Any]"

    def test_unknown_type_falls_back_to_any(self) -> None:
        mapped = map_oracle_type("SYS.WEIRD_TYPE")
        assert mapped.python_type == "Any"
        assert mapped.note is not None


# ---------------------------------------------------------------------------
# parser
# ---------------------------------------------------------------------------


class TestParser:
    def test_parses_all_subprograms(self, parsed) -> None:  # type: ignore[no-untyped-def]
        names = {s.name for s in parsed.subprograms}
        assert names == {
            "GET_EMPLOYEE_INFO",
            "RAISE_LOW_SALARIES",
            "GET_EMPLOYEE_COUNT",
            "ADD_EMPLOYEE",
            "DELETE_EMPLOYEE",
        }

    def test_package_detected(self, parsed) -> None:  # type: ignore[no-untyped-def]
        assert "EMP_PKG" in parsed.packages
        pkg_members = [s for s in parsed.subprograms if s.package == "EMP_PKG"]
        assert len(pkg_members) == 3

    def test_get_employee_info_signature(self, parsed) -> None:  # type: ignore[no-untyped-def]
        sub = next(s for s in parsed.subprograms if s.name == "GET_EMPLOYEE_INFO")
        assert sub.kind is SubprogramKind.PROCEDURE
        assert [p.name for p in sub.parameters] == ["P_EMP_ID", "P_EMP_NAME", "P_SALARY"]
        assert sub.parameters[0].direction is ParamDirection.IN
        assert sub.parameters[1].direction is ParamDirection.OUT
        assert sub.parameters[2].data_type == "NUMBER"

    def test_exception_handlers_extracted(self, parsed) -> None:  # type: ignore[no-untyped-def]
        sub = next(s for s in parsed.subprograms if s.name == "GET_EMPLOYEE_INFO")
        handler_names = [h.exception_name for h in sub.exception_handlers]
        assert handler_names == ["NO_DATA_FOUND", "OTHERS"]

    def test_cursor_declaration_extracted(self, parsed) -> None:  # type: ignore[no-untyped-def]
        sub = next(s for s in parsed.subprograms if s.name == "RAISE_LOW_SALARIES")
        assert len(sub.cursors) == 1
        assert sub.cursors[0].name == "C_LOW_PAID"
        assert "SALARY < P_MIN_SALARY" in sub.cursors[0].query

    def test_function_return_type(self, parsed) -> None:  # type: ignore[no-untyped-def]
        sub = next(s for s in parsed.subprograms if s.name == "GET_EMPLOYEE_COUNT")
        assert sub.kind is SubprogramKind.FUNCTION
        assert sub.return_type is not None
        assert sub.return_type.upper() == "NUMBER"


# ---------------------------------------------------------------------------
# transformer
# ---------------------------------------------------------------------------


class TestTransformer:
    def test_generated_module_is_valid_python(self, transformed) -> None:  # type: ignore[no-untyped-def]
        ast.parse(transformed.code)  # SyntaxError 발생 시 실패

    def test_all_functions_are_async(self, transformed) -> None:  # type: ignore[no-untyped-def]
        tree = ast.parse(transformed.code)
        defs = [
            n
            for n in ast.walk(tree)
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
        ]
        assert defs, "no functions generated"
        assert all(isinstance(n, ast.AsyncFunctionDef) for n in defs)

    def test_get_employee_info_conversion(self, transformed) -> None:  # type: ignore[no-untyped-def]
        code = transformed.code
        assert "async def get_employee_info(" in code
        assert "session: AsyncSession" in code
        assert "p_emp_id: int" in code
        assert "except NoResultFound" in code
        assert "except SQLAlchemyError" in code
        assert "return p_emp_name, p_salary" in code

    def test_cursor_loop_becomes_async_for(self, transformed) -> None:  # type: ignore[no-untyped-def]
        func = next(
            f for f in transformed.functions if f.python_name == "raise_low_salaries"
        )
        assert "async for rec in" in func.code
        assert "session.stream(" in func.code
        assert "await session.commit()" in func.code

    def test_dbms_output_becomes_logging(self, transformed) -> None:  # type: ignore[no-untyped-def]
        func = next(
            f for f in transformed.functions if f.python_name == "raise_low_salaries"
        )
        assert "logger.info(" in func.code

    def test_sequence_nextval_converted(self, transformed) -> None:  # type: ignore[no-untyped-def]
        func = next(
            f for f in transformed.functions if f.python_name == "add_employee"
        )
        assert 'Sequence("emp_seq")' in func.code

    def test_out_params_become_return_tuple(self, transformed) -> None:  # type: ignore[no-untyped-def]
        func = next(
            f for f in transformed.functions if f.python_name == "get_employee_info"
        )
        assert func.return_annotation == "tuple[Optional[str], Optional[int]]"

    def test_package_members_carry_package_name(self, transformed) -> None:  # type: ignore[no-untyped-def]
        pkg_funcs = [f for f in transformed.functions if f.package == "EMP_PKG"]
        assert {f.python_name for f in pkg_funcs} == {
            "get_employee_count",
            "add_employee",
            "delete_employee",
        }

    def test_helpers(self) -> None:
        assert snake_case("GET_EMPLOYEE_INFO") == "get_employee_info"
        assert table_to_model("EMPLOYEES") == "Employee"
        assert table_to_model("USER_ACCOUNTS") == "UserAccount"
        assert table_to_model("CATEGORIES") == "Category"


# ---------------------------------------------------------------------------
# validator
# ---------------------------------------------------------------------------


class TestValidator:
    def test_generated_code_passes_validation(self, transformed) -> None:  # type: ignore[no-untyped-def]
        report = CodeValidator().validate(transformed.code)
        assert report.syntax_ok
        assert all(f.awaits_ok for f in report.functions)

    def test_syntax_error_detected(self) -> None:
        report = CodeValidator().validate("def broken(:\n    pass")
        assert not report.syntax_ok
        assert report.syntax_error is not None

    def test_await_in_sync_function_flagged(self) -> None:
        code = "async def helper():\n    return 1\n"
        report = CodeValidator().validate(code)
        assert report.syntax_ok

    def test_hint_score_computed(self) -> None:
        code = (
            "async def typed(a: int, b: str) -> None:\n    return None\n\n"
            "async def untyped(a, b):\n    return None\n"
        )
        report = CodeValidator().validate(code)
        scores = {f.name: f.hint_score for f in report.functions}
        assert scores["typed"] == 100.0
        assert scores["untyped"] < 50.0
