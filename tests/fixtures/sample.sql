-- ============================================================
-- Sample 1: 단순 SELECT INTO 프로시저 / simple SELECT procedure
-- ============================================================
CREATE OR REPLACE PROCEDURE GET_EMPLOYEE_INFO(
    P_EMP_ID    IN  NUMBER,
    P_EMP_NAME  OUT VARCHAR2,
    P_SALARY    OUT NUMBER
) AS
BEGIN
    SELECT EMP_NAME, SALARY
    INTO P_EMP_NAME, P_SALARY
    FROM EMPLOYEES
    WHERE EMP_ID = P_EMP_ID;
EXCEPTION
    WHEN NO_DATA_FOUND THEN
        P_EMP_NAME := NULL;
        P_SALARY := 0;
    WHEN OTHERS THEN
        RAISE_APPLICATION_ERROR(-20001, SQLERRM);
END GET_EMPLOYEE_INFO;
/

-- ============================================================
-- Sample 2: CURSOR + LOOP 프로시저 / cursor loop procedure
-- 급여가 기준 미만인 직원 일괄 인상 처리
-- ============================================================
CREATE OR REPLACE PROCEDURE RAISE_LOW_SALARIES(
    P_DEPT_ID     IN NUMBER,
    P_MIN_SALARY  IN NUMBER,
    P_RAISE_PCT   IN NUMBER,
    P_UPDATED_CNT OUT NUMBER
) AS
    V_NEW_SALARY NUMBER := 0;
    CURSOR C_LOW_PAID IS
        SELECT EMP_ID, SALARY
        FROM EMPLOYEES
        WHERE DEPT_ID = P_DEPT_ID
          AND SALARY < P_MIN_SALARY;
BEGIN
    P_UPDATED_CNT := 0;
    FOR REC IN C_LOW_PAID LOOP
        V_NEW_SALARY := REC.SALARY * (1 + P_RAISE_PCT / 100);
        UPDATE EMPLOYEES
        SET SALARY = V_NEW_SALARY
        WHERE EMP_ID = REC.EMP_ID;
        P_UPDATED_CNT := P_UPDATED_CNT + 1;
        DBMS_OUTPUT.PUT_LINE('Updated employee: ' || REC.EMP_ID);
    END LOOP;
    COMMIT;
EXCEPTION
    WHEN OTHERS THEN
        ROLLBACK;
        RAISE_APPLICATION_ERROR(-20002, SQLERRM);
END RAISE_LOW_SALARIES;
/

-- ============================================================
-- Sample 3: 패키지 바디 / package body with multiple subprograms
-- ============================================================
CREATE OR REPLACE PACKAGE BODY EMP_PKG AS

    FUNCTION GET_EMPLOYEE_COUNT(
        P_DEPT_ID IN NUMBER
    ) RETURN NUMBER IS
        V_COUNT NUMBER := 0;
    BEGIN
        SELECT COUNT(*)
        INTO V_COUNT
        FROM EMPLOYEES
        WHERE DEPT_ID = P_DEPT_ID;
        RETURN V_COUNT;
    END GET_EMPLOYEE_COUNT;

    PROCEDURE ADD_EMPLOYEE(
        P_EMP_NAME IN VARCHAR2,
        P_DEPT_ID  IN NUMBER,
        P_SALARY   IN NUMBER,
        P_EMP_ID   OUT NUMBER
    ) IS
    BEGIN
        P_EMP_ID := EMP_SEQ.NEXTVAL;
        INSERT INTO EMPLOYEES (EMP_ID, EMP_NAME, DEPT_ID, SALARY, HIRE_DATE)
        VALUES (P_EMP_ID, P_EMP_NAME, P_DEPT_ID, P_SALARY, SYSDATE);
        COMMIT;
    EXCEPTION
        WHEN DUP_VAL_ON_INDEX THEN
            ROLLBACK;
            RAISE_APPLICATION_ERROR(-20003, 'Duplicate employee id');
        WHEN OTHERS THEN
            ROLLBACK;
            RAISE;
    END ADD_EMPLOYEE;

    PROCEDURE DELETE_EMPLOYEE(
        P_EMP_ID IN NUMBER
    ) IS
    BEGIN
        DELETE FROM EMPLOYEES
        WHERE EMP_ID = P_EMP_ID;
        IF SQL%ROWCOUNT = 0 THEN
            DBMS_OUTPUT.PUT_LINE('No employee found: ' || P_EMP_ID);
        END IF;
        COMMIT;
    END DELETE_EMPLOYEE;

END EMP_PKG;
/
