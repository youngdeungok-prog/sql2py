# sql2py

**Oracle PL/SQL → Python SQLAlchemy 2.0 변환기 + 한/영 문서 자동 생성 도구**
**Oracle PL/SQL → Python SQLAlchemy 2.0 converter with automatic KO/EN documentation**

---

## 🇰🇷 소개 / 🇺🇸 Introduction

- 🇰🇷 `sql2py`는 Oracle PL/SQL 프로시저·함수·패키지를 SQLAlchemy 2.0 (async) 기반의
  Python 코드로 변환하고, 각 함수에 대한 한국어/영어 병기 문서를 자동 생성하는 CLI 도구입니다.
- 🇺🇸 `sql2py` is a CLI tool that converts Oracle PL/SQL procedures, functions, and
  packages into Python code built on SQLAlchemy 2.0 (async), and auto-generates
  bilingual (Korean/English) documentation for every converted function.

### 지원 변환 패턴 / Supported Conversion Patterns

| PL/SQL | Python / SQLAlchemy 2.0 |
|---|---|
| `CREATE OR REPLACE PROCEDURE` | `async def` 함수 / async function |
| `CREATE OR REPLACE FUNCTION` | 반환 타입이 있는 `async def` |
| `CURSOR` / `FOR ... LOOP` | `async for row in result.mappings()` (`session.stream`) |
| `EXCEPTION WHEN OTHERS` | `try / except SQLAlchemyError` |
| `WHEN NO_DATA_FOUND` | `except NoResultFound` |
| `DBMS_OUTPUT.PUT_LINE` | `logging.info()` |
| `SELECT INTO` | `result.scalar_one()` / `result.one()` |
| `INSERT` / `UPDATE` / `DELETE` | `await session.execute(...)` |
| `COMMIT` / `ROLLBACK` | `await session.commit()` / `await session.rollback()` |
| IN/OUT 파라미터 | 함수 인자 + 반환 튜플 / params + return tuple |
| `PACKAGE BODY` | Python 모듈 (패키지명 메타데이터 유지) |
| `BULK COLLECT` | `fetchall()` (+ 청크 처리 권장 주석) |
| `MERGE` | PostgreSQL `INSERT ... ON CONFLICT` |
| `SEQ.NEXTVAL` | `Sequence("seq").next_value()` |
| `RAISE_APPLICATION_ERROR` | `raise RuntimeError("ORA-xxxxx: ...")` |

> ⚠️ 변환은 best-effort 방식입니다. 자동 변환이 불가능한 구문은 `# TODO` 주석과
> 리포트의 Notes 항목으로 표시되므로 반드시 수동 검토하세요.
> Conversion is best-effort; statements that cannot be converted are emitted as
> `# TODO` comments and surfaced in the report — always review them manually.

---

## 설치 / Installation

```bash
# Python 3.11+ 필요 / requires Python 3.11+
cd sql2py
pip install -e ".[dev]"
```

## 사용법 / Usage

### 1. 단일 파일 변환 / Convert a single file

```bash
sql2py convert input.sql
sql2py convert input.sql --output ./python_out
```

### 2. 디렉터리 일괄 변환 / Convert an entire directory

```bash
sql2py convert ./sql_dir/ --output ./python_out/
sql2py convert ./sql_dir/ --output ./python_out/ --with-docs
```

### 3. 문서 생성 / Generate documentation

```bash
# Markdown (기본값 / default)
sql2py docs ./sql_dir/ --format markdown --output ./docs_out

# HTML
sql2py docs ./sql_dir/ --format html --output ./docs_out
```

생성 문서에는 다음이 포함됩니다 / each document includes:

- 함수 목적 (한국어 + English)
- 파라미터 표 (이름, 타입, IN/OUT 방향, 설명)
- 반환값 설명 / return value description
- 사용 예시 코드 / usage example
- 접을 수 있는 원본 PL/SQL 소스 / collapsible original source

### 4. 품질 검사 / Validate generated code

```bash
sql2py validate ./python_out/
```

Rich 테이블로 다음 항목을 리포트합니다 / reports via a Rich table:

- 구문 검사 (`ast.parse`) / syntax check
- 타입 힌트 완성도 점수 / type-hint completeness score
- async/await 정합성 / async-await correctness

## 변환 예시 / Conversion Example

입력 / Input (`GET_EMPLOYEE_INFO` procedure):

```sql
CREATE OR REPLACE PROCEDURE GET_EMPLOYEE_INFO(
    P_EMP_ID    IN  NUMBER,
    P_EMP_NAME  OUT VARCHAR2,
    P_SALARY    OUT NUMBER
) AS
BEGIN
    SELECT EMP_NAME, SALARY INTO P_EMP_NAME, P_SALARY
    FROM EMPLOYEES WHERE EMP_ID = P_EMP_ID;
EXCEPTION
    WHEN NO_DATA_FOUND THEN
        P_EMP_NAME := NULL;
        P_SALARY := 0;
END GET_EMPLOYEE_INFO;
```

출력 / Output (요약 / abridged):

```python
async def get_employee_info(
    session: AsyncSession, p_emp_id: int
) -> tuple[Optional[str], Optional[int]]:
    p_emp_name: Optional[str] = None
    p_salary: Optional[int] = None
    try:
        result = await session.execute(
            select(Employee.emp_name, Employee.salary)
            .where(Employee.emp_id == p_emp_id)
        )
        p_emp_name, p_salary = result.one()
    except NoResultFound as exc:
        p_emp_name = None
        p_salary = 0
    return p_emp_name, p_salary
```

## 프로젝트 구조 / Project Structure

```
sql2py/
├── cli.py                 # Click CLI 진입점 / CLI entry point
├── converter/
│   ├── parser.py          # PL/SQL 파서 (정규식 + 상태 머신)
│   ├── transformer.py     # PL/SQL -> Python 변환기
│   ├── type_mapper.py     # Oracle -> Python 타입 매핑
│   └── validator.py       # 생성 코드 검증기 (ast + Rich)
├── docgen/
│   ├── generator.py       # 한/영 문서 생성기
│   └── templates/         # Jinja2 템플릿 (md / html)
├── models/
│   └── schema.py          # SQLAlchemy 2.0 예시 모델 + async 엔진 팩토리
├── tests/                 # pytest 테스트 + 픽스처
├── pyproject.toml
└── README.md
```

## 테스트 / Testing

```bash
pytest
```

## 코드 품질 / Code Quality

```bash
black .
isort .
mypy .
```

## 라이선스 / License

MIT
