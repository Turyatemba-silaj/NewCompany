import json
import hashlib
import threading

from pathlib import Path
from datetime import datetime, timezone, date
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

import psycopg
from psycopg import sql
from django.conf import settings

STAGE = "1.4f.5f.2c.3g.2e.3b.7a.6"
TARGET = "secure360_postmigration_6b7ed49a4583"
RUNTIME = "s360_reg_runtime_60762730b9fe"

ROOT = Path.cwd().resolve()
BACKUPS = Path.home() / "secure360_backups"

PREFLIGHT = (
    BACKUPS
    / "behavioral_fixture_preflight_20261216_124919_492119"
    / "behavioral_fixture_preflight.json"
)

PREFLIGHT_HASH = (
    "1e0026d564cdc1a6ee47e4bca16ab66f5"
    "5f0a2625da41a605ee3ac775f01b037"
)

SAFETY = (
    BACKUPS
    / "pending_migration_safety_20261216_115531_037450"
    / "pending_migration_safety_inspection.json"
)

SAFETY_HASH = (
    "933757a177a7b24e125b61e3bf867ab4"
    "27cafe27865e7746a02d3bf4f8a9fd91"
)

directory = BACKUPS / (
    "consolidated_behavioral_execution_"
    + datetime.now(timezone.utc).strftime(
        "%Y%m%d_%H%M%S_%f"
    )
)

directory.mkdir(parents=True, exist_ok=False)

assertions = []
results = []
findings = []
fixtures = {}
concurrency_results = []

NOW = datetime.now(timezone.utc)
START = date(2099, 1, 1)
END = date(2099, 1, 31)

before = None
after = None
failure = None
cleanup_verified = False
concurrency_fixture_committed = False
financial_fixture_committed = False

def section(title):
    print("\n" + "=" * 75)
    print(title)
    print("=" * 75, flush=True)

def verify(condition, message):
    if not condition:
        raise RuntimeError(message)

    assertions.append(message)
    print(
        f"PASS {len(assertions)}: {message}",
        flush=True
    )

def digest(path):
    return hashlib.sha256(
        path.read_bytes()
    ).hexdigest()

def load(path, expected):
    verify(
        path.is_file() and digest(path) == expected,
        f"Evidence verified: {path.name}"
    )
    return json.loads(
        path.read_text(encoding="utf-8-sig")
    )

def save(name, data):
    path = directory / name
    path.write_text(
        json.dumps(data, indent=2, default=str),
        encoding="utf-8"
    )
    return path

def record(group, name, passed, detail=""):
    result = {
        "group": group,
        "test": name,
        "passed": bool(passed),
        "detail": detail,
    }

    results.append(result)

    status = "PASS" if passed else "FAIL"

    print(
        f"{status} [{group}] {name}: {detail}",
        flush=True
    )

    if not passed:
        findings.append(result)

def query(conn, statement, params=None):
    with conn.cursor() as cur:
        cur.execute(statement, params)
        return cur.fetchall()

def scalar(conn, statement, params=None):
    return query(conn, statement, params)[0][0]

def connect(readonly=False):
    conn = psycopg.connect(
        dbname=TARGET,
        user=config["USER"],
        password=config.get("PASSWORD") or "",
        host=host,
        port=config.get("PORT") or 5432,
        autocommit=True,
        options=(
            "-c statement_timeout=15000 "
            "-c lock_timeout=3000 "
            "-c idle_in_transaction_session_timeout=60000 "
            "-c TimeZone=UTC "
            "-c search_path=pg_catalog,public "
            "-c default_transaction_read_only="
            + ("on" if readonly else "off")
        ),
    )

    identity = query(
        conn,
        """
        SELECT current_database(),
               current_setting('transaction_read_only')
        """
    )

    expected = [(TARGET, "on" if readonly else "off")]

    if identity != expected:
        conn.close()
        raise RuntimeError("Unsafe database connection.")

    return conn

def table_names(conn):
    return [
        row[0]
        for row in query(
            conn,
            """
            SELECT c.relname
            FROM pg_class c
            JOIN pg_namespace n
              ON n.oid = c.relnamespace
            WHERE n.nspname = 'public'
              AND c.relkind IN ('r', 'p')
            ORDER BY c.relname
            """
        )
    ]

def fingerprint(conn):
    result = {}

    for table in table_names(conn):
        names = [
            row[0]
            for row in query(
                conn,
                """
                SELECT column_name
                FROM information_schema.columns
                WHERE table_schema = 'public'
                  AND table_name = %s
                ORDER BY column_name
                """,
                (table,)
            )
        ]

        statement = sql.SQL("""
            SELECT to_jsonb(projected)::text
            FROM (
                SELECT {}
                FROM ONLY public.{}
            ) AS projected
        """).format(
            sql.SQL(", ").join(
                sql.Identifier(n) for n in names
            ),
            sql.Identifier(table)
        )

        hashes = Counter()

        with conn.cursor() as cur:
            cur.execute(statement)

            while True:
                rows = cur.fetchmany(1000)

                if not rows:
                    break

                for row in rows:
                    hashes[
                        hashlib.sha256(
                            row[0].encode("utf-8")
                        ).hexdigest()
                    ] += 1

        encoded = json.dumps(
            sorted(hashes.items()),
            separators=(",", ":")
        ).encode("utf-8")

        result[table] = {
            "rows": sum(hashes.values()),
            "sha256": hashlib.sha256(
                encoded
            ).hexdigest(),
        }

    return result

def sequence_state(conn):
    result = {}

    names = query(
        conn,
        """
        SELECT c.relname
        FROM pg_class c
        JOIN pg_namespace n
          ON n.oid = c.relnamespace
        WHERE n.nspname = 'public'
          AND c.relkind = 'S'
        ORDER BY c.relname
        """
    )

    for (name,) in names:
        result[name] = query(
            conn,
            sql.SQL(
                "SELECT last_value, is_called "
                "FROM public.{}"
            ).format(sql.Identifier(name))
        )[0]

    return result

def security_catalog(conn):
    return {
        "relations": query(
            conn,
            """
            SELECT c.relname, c.relkind,
                   pg_get_userbyid(c.relowner),
                   c.relacl::text,
                   c.relrowsecurity,
                   c.relforcerowsecurity
            FROM pg_class c
            JOIN pg_namespace n
              ON n.oid = c.relnamespace
            WHERE n.nspname = 'public'
            ORDER BY 1, 2
            """
        ),
        "constraints": query(
            conn,
            """
            SELECT c.relname, k.conname,
                   k.convalidated,
                   pg_get_constraintdef(k.oid)
            FROM pg_constraint k
            JOIN pg_class c
              ON c.oid = k.conrelid
            JOIN pg_namespace n
              ON n.oid = c.relnamespace
            WHERE n.nspname = 'public'
            ORDER BY 1, 2
            """
        ),
        "triggers": query(
            conn,
            """
            SELECT c.relname, t.tgname,
                   t.tgenabled,
                   pg_get_triggerdef(t.oid)
            FROM pg_trigger t
            JOIN pg_class c
              ON c.oid = t.tgrelid
            JOIN pg_namespace n
              ON n.oid = c.relnamespace
            WHERE n.nspname = 'public'
              AND NOT t.tgisinternal
            ORDER BY 1, 2
            """
        ),
        "functions": query(
            conn,
            """
            SELECT p.proname,
                   pg_get_function_identity_arguments(p.oid),
                   pg_get_functiondef(p.oid),
                   p.proacl::text,
                   pg_get_userbyid(p.proowner)
            FROM pg_proc p
            JOIN pg_namespace n
              ON n.oid = p.pronamespace
            WHERE n.nspname = 'public'
              AND p.prokind IN ('f', 'p')
            ORDER BY 1, 2
            """
        ),
        "database_acl": query(
            conn,
            """
            SELECT datacl::text
            FROM pg_database
            WHERE datname = current_database()
            """
        ),
        "migrations": query(
            conn,
            """
            SELECT app, name
            FROM public.django_migrations
            ORDER BY app, name
            """
        ),
    }

def insert(conn, table, values):
    statement = sql.SQL("""
        INSERT INTO public.{} ({})
        OVERRIDING SYSTEM VALUE
        VALUES ({})
    """).format(
        sql.Identifier(table),
        sql.SQL(", ").join(
            sql.Identifier(k) for k in values
        ),
        sql.SQL(", ").join(
            sql.Placeholder() for _ in values
        )
    )

    return conn.execute(
        statement,
        tuple(values.values())
    )

def update(conn, table, pk, identity, changes):
    statement = sql.SQL("""
        UPDATE public.{}
        SET {}
        WHERE {} = %s
    """).format(
        sql.Identifier(table),
        sql.SQL(", ").join(
            sql.SQL("{} = %s").format(
                sql.Identifier(k)
            )
            for k in changes
        ),
        sql.Identifier(pk)
    )

    cur = conn.execute(
        statement,
        (*changes.values(), identity)
    )

    if cur.rowcount != 1:
        raise RuntimeError(
            f"Expected one updated row in {table}"
        )

def delete(conn, table, pk, identity):
    statement = sql.SQL("""
        DELETE FROM public.{}
        WHERE {} = %s
    """).format(
        sql.Identifier(table),
        sql.Identifier(pk)
    )

    cur = conn.execute(statement, (identity,))

    if cur.rowcount != 1:
        raise RuntimeError(
            f"Expected one deleted row in {table}"
        )

def allowed(conn, group, name, action):
    try:
        with conn.transaction():
            action()
            conn.execute("SET CONSTRAINTS ALL IMMEDIATE")

        record(group, name, True, "Accepted")

    except Exception as exc:
        record(
            group, name, False,
            f"{type(exc).__name__}: {exc}"
        )

class ProbeRollback(Exception):
    pass

def denied(
    conn, group, name, action,
    expected_state,
    expected_constraint=None,
    expected_message=None
):
    accepted = False

    try:
        with conn.transaction():
            action()
            conn.execute("SET CONSTRAINTS ALL IMMEDIATE")

            accepted = True
            raise ProbeRollback()

    except ProbeRollback:
        record(
            group, name, False,
            "Unexpectedly accepted; probe rolled back."
        )

    except psycopg.Error as exc:
        actual = exc.sqlstate
        constraint = exc.diag.constraint_name
        message = exc.diag.message_primary or ""

        passed = (
            actual == expected_state
            and (
                expected_constraint is None
                or constraint == expected_constraint
            )
            and (
                expected_message is None
                or expected_message in message
            )
        )

        record(
            group, name, passed,
            f"SQLSTATE={actual}; "
            f"constraint={constraint}; {message}"
        )

    except Exception as exc:
        record(
            group, name, False,
            f"Unexpected exception: {exc}"
        )

def period_values(identity, owner, month=1):
    return {
        "period_id": identity,
        "name": f"S360TEST-{identity}",
        "start_date": date(2099, month, 1),
        "end_date": date(2099, month, 28),
        "status": "open",
        "created_at": NOW,
        "updated_at": NOW,
        "organization_id": owner,
    }

def run_values(identity, period, owner):
    return {
        "run_id": identity,
        "period_id": period,
        "organization_id": owner,
        "status": "calculated",
        "total_gross": 100000,
        "total_deductions": 10000,
        "total_net": 90000,
        "notes": "Synthetic behavioral test",
        "created_at": NOW,
        "updated_at": NOW,
    }

def workflow_values(identity, run, stage="calculated"):
    return {
        "id": identity,
        "run_id": run,
        "period_start": START,
        "period_end": END,
        "stage": stage,
    }

def line_values(identity, workflow, salary):
    return {
        "id": identity,
        "workflow_id": workflow,
        "salary_id": salary,
        "gross": 100000,
        "deductions": 10000,
        "net": 90000,
    }

def verify_sources():
    for name, expected in protected.items():
        path = (ROOT / name).resolve()

        verify(
            path.is_relative_to(ROOT)
            and path.is_file()
            and digest(path).lower() == expected.lower(),
            f"Protected source unchanged: {name}"
        )

try:
    section("EVIDENCE AND DATABASE SAFETY")

    preflight = load(PREFLIGHT, PREFLIGHT_HASH)
    safety = load(SAFETY, SAFETY_HASH)
    installation_path = BACKUPS / "payroll_financial_hardening_20261216_132538_586998" / "installation_report.json"
    installation = load(installation_path, "b8727048c9e35b4e2291be73eb5bae61b50688babeb1eaf64ed9c370e44a201d")
    verify(installation["applied_migrations"] == 175 and installation["migration_reapplication_completed"] is True and installation["database"] == TARGET, "Hardening installation verified.")
    migration_path = ROOT / "banking/migrations/0008_payroll_financial_security_hardening.py"
    verify(digest(migration_path) == installation["migration_sha256"], "Hardening migration source verified.")
    previous = load(BACKUPS / "consolidated_behavioral_execution_20261216_130648_397172" / "consolidated_behavioral_execution.json", "04e7b1ee72f551a2c066cafddb492ccda7bebe2ee4a82d6568edbff5c68963b9")
    verify(previous["behavioral_tests_executed"] == 58 and previous["cleanup_verified"] is True, "Previous 58 cases verified.")

    verify(
        preflight["target_database"] == TARGET
        and preflight["failed_assertions"] == 0
        and preflight["successful_assertions"] == 81,
        "Accepted behavioral preflight verified."
    )

    protected = {
        **safety["protected_source_sha256"],
        **safety["migration_source_sha256"],
    }

    verify(
        len(protected) == 25,
        "Protected source inventory verified."
    )

    verify_sources()

    verify(
        set(settings.DATABASES) == {"default"},
        "Single database alias verified."
    )

    config = settings.DATABASES["default"]

    verify(
        config["NAME"] == TARGET
        and config["ENGINE"]
        == "django.db.backends.postgresql",
        "Exact disposable PostgreSQL database selected."
    )

    host = str(config.get("HOST") or "localhost")

    verify(
        host in ("localhost", "127.0.0.1", "::1"),
        "Local PostgreSQL server verified."
    )

    with connect(readonly=True) as conn:

        verify(
            not query(
                conn,
                """
                SELECT pid
                FROM pg_stat_activity
                WHERE datname = current_database()
                  AND pid <> pg_backend_pid()
                  AND backend_type = 'client backend'
                """
            ),
            "No competing client sessions detected."
        )

        with conn.transaction():
            conn.execute(
                "SET TRANSACTION ISOLATION LEVEL "
                "REPEATABLE READ READ ONLY"
            )

            before = fingerprint(conn)
            sequences_before = sequence_state(conn)
            catalog_before = security_catalog(conn)

            verify(
                {k:v for k,v in before.items() if k != "django_migrations"} == {k:v for k,v in preflight["database_fingerprint"].items() if k != "django_migrations"},
                "All non-migration table fingerprints match preflight."
            )

            verify(
                len(catalog_before["migrations"]) == 175,
                "All 175 migrations present."
            )

            guards = [
                row for row in catalog_before["triggers"]
                if row[1].startswith("s360_payroll_")
            ]

            verify(
                len(guards) == 6
                and all(row[2] == "A" for row in guards),
                "Six ENABLE ALWAYS payroll guards verified."
            )

            verify(scalar(conn, "SELECT count(*) FROM public.django_migrations WHERE app = %s AND name = %s", ("banking", "0008_payroll_financial_security_hardening")) == 1, "Exact hardening migration applied.")
            role = query(
                conn,
                """
                SELECT rolsuper, rolcreaterole,
                       rolcreatedb, rolcanlogin,
                       rolinherit, rolreplication,
                       rolbypassrls
                FROM pg_roles
                WHERE rolname = %s
                """,
                (RUNTIME,)
            )

            verify(
                role == [(False,) * 7],
                "Restricted runtime role attributes verified."
            )

            orgs = query(
                conn,
                """
                SELECT id
                FROM public.enterprise_organization
                WHERE is_active
                ORDER BY id
                """
            )

            verify(
                len(orgs) >= 2,
                "Two active synthetic organizations available."
            )

            ORG_A, ORG_B = orgs[0][0], orgs[1][0]

            ACTOR = scalar(
                conn,
                """
                SELECT id
                FROM public.auth_user
                WHERE is_active
                ORDER BY id
                LIMIT 1
                """
            )

            verify(
                ACTOR is not None,
                "Synthetic actor available."
            )

            empty_tables = [
                "employees", "salaries",
                "payroll_periods", "payroll_runs",
                "banking_payrollworkflow",
                "banking_payrollrunline",
                "banking_payrollworkflowevent",
                "clients", "invoices", "payments",
                "banking_account", "banking_statement",
                "banking_entry", "banking_receiptallocation",
                "banking_receiptreversal",
                "banking_statementdecision",
            ]

            verify(
                all(
                    before[t]["rows"] == 0
                    for t in empty_tables
                ),
                "Financial fixture tables remain empty."
            )

    section("SYNTHETIC FIXTURE PROVISIONING")

    BASE = 1900000000

    EMP = BASE + 1
    SAL = BASE + 2
    PERIOD = BASE + 3
    RUN = BASE + 4
    WF = BASE + 5
    LINE = BASE + 6
    EVENT = BASE + 7
    RUN2 = BASE + 8
    WF2 = BASE + 9

    CLIENT = BASE + 20
    INVOICE = BASE + 21
    PAYMENT = BASE + 22
    COMPENSATION = BASE + 23
    COMPENSATION2 = BASE + 24
    ACCOUNT = BASE + 25
    STATEMENT = BASE + 26
    ENTRY = BASE + 27
    ALLOCATION = BASE + 28
    REVERSAL = BASE + 29
    DECISION = BASE + 30
    PAYMENT2 = BASE + 31
    ALLOCATION2 = BASE + 32

    with connect() as conn:

        # Everything in this transaction is rolled back.
        conn.execute("BEGIN")

        try:
            insert(conn, "employees", {
                "employee_id": EMP,
                "first_name": "Synthetic",
                "last_name": "Security Test",
                "date_of_birth": date(1990, 1, 1),
                "gender": "M",
                "phone_number": "",
                "email": "fixture@example.invalid",
                "address": "Synthetic fixture",
                "national_id": "S360TEST001",
                "hire_date": date(2020, 1, 1),
                "status": "active",
                "created_at": NOW,
                "updated_at": NOW,
                "role": "Guard",
                "position": "Guard",
                "qualification": "",
                "salary_scale": 100000,
                "employee_number": "S360TEST001",
                "payout_method": "cash",
                "bank_name": "",
                "bank_account_name": "",
                "bank_account_number": "",
                "mobile_money_provider": "",
                "mobile_money_number": "",
                "is_department_head": False,
                "is_reliever": False,
            })

            insert(conn, "salaries", {
                "salary_id": SAL,
                "employee_id": EMP,
                "basic_salary": 100000,
                "allowances": 0,
                "deductions": 10000,
                "overtime_pay": 0,
                "bonus": 0,
                "pay_period": "monthly",
                "created_at": NOW,
                "updated_at": NOW,
            })

            insert(
                conn, "payroll_periods",
                period_values(PERIOD, ORG_A)
            )

            insert(
                conn, "payroll_runs",
                run_values(RUN, PERIOD, ORG_A)
            )

            insert(
                conn, "payroll_runs",
                run_values(RUN2, PERIOD, ORG_A)
            )

            insert(
                conn, "banking_payrollworkflow",
                workflow_values(WF, RUN)
            )

            insert(
                conn, "banking_payrollworkflow",
                workflow_values(WF2, RUN2)
            )

            insert(
                conn, "banking_payrollrunline",
                line_values(LINE, WF, SAL)
            )

            insert(conn, "banking_payrollworkflowevent", {
                "id": EVENT,
                "workflow_id": WF,
                "actor_id": ACTOR,
                "actor_name": "Synthetic actor",
                "action": "calculate",
                "note": "Behavioral fixture",
                "created": NOW,
            })

            insert(conn, "clients", {
                "client_id": CLIENT,
                "client_name": "Synthetic client",
                "contact_person": "Test",
                "phone_number": "",
                "email": "client@example.invalid",
                "address": "Synthetic address",
                "created_at": NOW,
                "updated_at": NOW,
                "organization_id": ORG_A,
            })

            insert(conn, "invoices", {
                "invoice_id": INVOICE,
                "client_id": CLIENT,
                "invoice_date": START,
                "due_date": END,
                "description": "Synthetic invoice",
                "status": "pending",
                "created_at": NOW,
                "updated_at": NOW,
                "amendment_amount": 0,
                "amendment_reason": "",
                "contract_amount": 100000,
                "deployed_guards": 1,
                "rate_per_guard": 100000,
                "tax_amount": 0,
                "tax_rate": 0,
                "total_amount": 100000,
            })

            for identity, amount in [
                (PAYMENT, 100000),
                (PAYMENT2, 100000),
                (COMPENSATION, -100000),
                (COMPENSATION2, -100000),
            ]:
                insert(conn, "payments", {
                    "payment_id": identity,
                    "invoice_id": INVOICE,
                    "payment_date": START,
                    "amount": amount,
                    "payment_method": "bank",
                    "remarks": "Synthetic payment",
                    "created_at": NOW,
                    "updated_at": NOW,
                })

            insert(conn, "banking_account", {
                "id": ACCOUNT,
                "name": "Synthetic account",
                "number": "S360TEST001",
                "currency": "UGX",
                "organization_id": ORG_A,
            })

            insert(conn, "banking_statement", {
                "id": STATEMENT,
                "account_id": ACCOUNT,
                "digest": "a" * 64,
                "filename": "synthetic.csv",
                "state": "imported",
                "created": NOW,
                "uploaded_by_id": ACTOR,
            })

            insert(conn, "banking_entry", {
                "id": ENTRY,
                "account_id": ACCOUNT,
                "statement_id": STATEMENT,
                "date": START,
                "reference": "S360TEST001",
                "description": "Synthetic receipt",
                "amount": 100000,
                "kind": "credit",
                "note": "",
            })

            insert(conn, "banking_receiptallocation", {
                "id": ALLOCATION,
                "entry_id": ENTRY,
                "payment_id": PAYMENT,
            })

            insert(conn, "banking_receiptallocation", {
                "id": ALLOCATION2,
                "entry_id": ENTRY,
                "payment_id": PAYMENT2,
            })

            conn.execute("SET CONSTRAINTS ALL IMMEDIATE")

            fixtures = {
                "employee": EMP,
                "salary": SAL,
                "period": PERIOD,
                "run": RUN,
                "workflow": WF,
                "snapshot": LINE,
                "event": EVENT,
                "client": CLIENT,
                "invoice": INVOICE,
                "account": ACCOUNT,
                "statement": STATEMENT,
                "entry": ENTRY,
                "allocation": ALLOCATION,
            }

            verify(
                len(fixtures) == 13 and len(set(fixtures.values())) == 13,
                "Synthetic relational fixture set provisioned."
            )

            save("fixture_manifest.json", fixtures)

            section("GROUP 1: PAYROLL EVENT IMMUTABILITY")

            denied(
                conn, 1, "Event update rejected",
                lambda: update(
                    conn, "banking_payrollworkflowevent",
                    "id", EVENT, {"note": "Changed"}
                ),
                "23514"
            )

            denied(
                conn, 1, "Event deletion rejected",
                lambda: delete(
                    conn, "banking_payrollworkflowevent",
                    "id", EVENT
                ),
                "23514"
            )

            section("GROUP 3: CALCULATED SNAPSHOT MODIFICATION")

            allowed(
                conn, 3, "Calculated snapshot update",
                lambda: update(
                    conn, "banking_payrollrunline",
                    "id", LINE,
                    {"gross": 110000, "net": 100000}
                )
            )

            allowed(
                conn, 3, "Calculated snapshot insertion",
                lambda: insert(
                    conn, "banking_payrollrunline",
                    line_values(BASE + 50, WF2, SAL)
                )
            )

            allowed(
                conn, 3, "Calculated snapshot deletion",
                lambda: delete(
                    conn, "banking_payrollrunline",
                    "id", BASE + 50
                )
            )

            denied(
                conn, 3, "Snapshot reassignment rejected",
                lambda: update(
                    conn, "banking_payrollrunline",
                    "id", LINE, {"workflow_id": WF2}
                ),
                "23514",
                expected_message="reassignment prohibited"
            )

            section("GROUP 4: PAYROLL WORKFLOW TRANSITIONS")

            def stage(value):
                update(
                    conn, "banking_payrollworkflow",
                    "id", WF, {"stage": value}
                )

            denied(
                conn, 4, "Calculated to approved rejected",
                lambda: stage("approved"),
                "23514"
            )

            denied(
                conn, 4, "Calculated to unknown stage rejected",
                lambda: stage("invalid"),
                "23514"
            )

            allowed(
                conn, 4, "Calculated to submitted",
                lambda: stage("submitted")
            )

            section("GROUP 2: PROTECTED SNAPSHOT MUTATION")

            denied(
                conn, 2, "Submitted snapshot update rejected",
                lambda: update(
                    conn, "banking_payrollrunline",
                    "id", LINE, {"net": 1}
                ),
                "23514",
                expected_message="immutable"
            )

            denied(
                conn, 2, "Submitted snapshot deletion rejected",
                lambda: delete(
                    conn, "banking_payrollrunline",
                    "id", LINE
                ),
                "23514",
                expected_message="immutable"
            )

            denied(
                conn, 2, "Submitted snapshot insertion rejected",
                lambda: insert(
                    conn, "banking_payrollrunline",
                    line_values(BASE + 51, WF, SAL)
                ),
                "23514",
                expected_message="immutable"
            )

            denied(
                conn, 4, "Submitted to paid rejected",
                lambda: stage("paid"),
                "23514"
            )

            denied(
                conn, 4, "Submitted metadata change rejected",
                lambda: update(
                    conn, "banking_payrollworkflow",
                    "id", WF,
                    {"period_end": date(2099, 2, 1)}
                ),
                "23514"
            )

            allowed(
                conn, 4, "Submitted to verified",
                lambda: stage("verified")
            )

            allowed(
                conn, 4, "Verified to approved",
                lambda: stage("approved")
            )

            allowed(
                conn, 4, "Approved to paid",
                lambda: stage("paid")
            )

            denied(
                conn, 4, "Paid to calculated rejected",
                lambda: stage("calculated"),
                "23514"
            )

            section("GROUP 5: WORKFLOW DELETION")

            denied(
                conn, 5, "Paid workflow deletion rejected",
                lambda: delete(
                    conn, "banking_payrollworkflow",
                    "id", WF
                ),
                "23514"
            )

            allowed(
                conn, 5, "Empty calculated workflow deletion",
                lambda: delete(
                    conn, "banking_payrollworkflow",
                    "id", WF2
                )
            )

            denied(
                conn, 4, "Direct insertion at paid stage",
                lambda: insert(
                    conn, "banking_payrollworkflow",
                    workflow_values(WF2, RUN2, "paid")
                ),
                "23514"
            )

            denied(
                conn, 4, "Direct insertion at invalid stage",
                lambda: insert(
                    conn, "banking_payrollworkflow",
                    workflow_values(WF2, RUN2, "invalid")
                ),
                "23514"
            )

            section("GROUP 6: FINANCIAL REVERSAL INTEGRITY")

            def reversal(identity, amount, allocation, payment):
                return insert(conn, "banking_receiptreversal", {
                    "id": identity,
                    "amount": amount,
                    "reason": "Synthetic reversal",
                    "created_at": NOW,
                    "actor_id": ACTOR,
                    "allocation_id": allocation,
                    "compensating_payment_id": payment,
                })

            denied(
                conn, 6, "Zero reversal amount rejected",
                lambda: reversal(
                    REVERSAL, 0,
                    ALLOCATION, COMPENSATION
                ),
                "23514",
                "bank_reversal_positive_amount"
            )

            denied(
                conn, 6, "Negative reversal amount rejected",
                lambda: reversal(
                    REVERSAL, -1,
                    ALLOCATION, COMPENSATION
                ),
                "23514",
                "bank_reversal_positive_amount"
            )

            allowed(
                conn, 6, "Positive reversal accepted",
                lambda: reversal(
                    REVERSAL, 100000,
                    ALLOCATION, COMPENSATION
                )
            )

            denied(
                conn, 6, "Duplicate allocation reversal rejected",
                lambda: reversal(
                    BASE + 60, 100000,
                    ALLOCATION, COMPENSATION2
                ),
                "23505",
                "banking_receiptreversal_allocation_id_key"
            )

            denied(
                conn, 6, "Duplicate compensating payment rejected",
                lambda: reversal(
                    BASE + 61, 100000,
                    ALLOCATION2, COMPENSATION
                ),
                "23505",
                "banking_receiptreversal_compensating_payment_id_key"
            )

            # Additional business-invariant probe.
            denied(
                conn, 6, "Excess reversal amount rejected",
                lambda: reversal(
                    BASE + 62, 200000,
                    ALLOCATION2, COMPENSATION2
                ),
                "23514"
            )

            section("ADDITIONAL HARDENING PROBES")
            for stage in ("submitted", "verified", "approved"):
                denied(conn, 4, "New workflow at " + stage,
                       lambda: insert(conn, "banking_payrollworkflow", workflow_values(WF2, RUN2, stage)),
                       "23514", expected_message="must begin at calculated")
            denied(conn, 6, "Partial reversal rejected",
                   lambda: reversal(BASE+63, 50000, ALLOCATION2, COMPENSATION2), "23514", expected_message="must equal original")
            denied(conn, 6, "Positive compensation rejected",
                   lambda: reversal(BASE+63, 100000, ALLOCATION2, PAYMENT), "23514", expected_message="Invalid compensating payment amount")
            denied(conn, 6, "Self compensation rejected",
                   lambda: reversal(BASE+63, 100000, ALLOCATION2, PAYMENT2), "23514", expected_message="must differ")
            denied(conn, 6, "Reversal update rejected",
                   lambda: update(conn, "banking_receiptreversal", "id", REVERSAL, {"reason":"changed"}), "23514", expected_message="history is immutable")
            denied(conn, 6, "Reversal deletion rejected",
                   lambda: delete(conn, "banking_receiptreversal", "id", REVERSAL), "23514", expected_message="history is immutable")
            for payment in (PAYMENT, COMPENSATION):
                denied(conn, 6, "Reversed payment amount mutation " + str(payment),
                       lambda: update(conn, "payments", "payment_id", payment, {"amount": 1}), "23514", expected_message="accounting fields are immutable")
            denied(conn, 6, "Reversed allocation mutation rejected",
                   lambda: update(conn, "banking_receiptallocation", "id", ALLOCATION, {"payment_id": PAYMENT2}), "23514", expected_message="allocation is immutable")
            # Roll back a valid second reversal at a savepoint, then verify absence.
            try:
                with conn.transaction():
                    reversal(BASE+63, 100000, ALLOCATION2, COMPENSATION2)
                    conn.execute("SET CONSTRAINTS ALL IMMEDIATE")
                    raise ProbeRollback()
            except ProbeRollback:
                record(6, "Valid reversal rollback", scalar(conn, "SELECT count(*) FROM public.banking_receiptreversal WHERE id=%s", (BASE+63,)) == 0)
            except Exception as exc:
                record(6, "Valid reversal rollback", False, str(exc))

            section("GROUP 7: STATEMENT DECISION INTEGRITY")

            def decision(identity, cycle, action, previous, resulting):
                return insert(conn, "banking_statementdecision", {
                    "id": identity,
                    "cycle": cycle,
                    "action": action,
                    "previous_state": previous,
                    "resulting_state": resulting,
                    "snapshot_digest": "b" * 64,
                    "reason": "Synthetic decision",
                    "created_at": NOW,
                    "actor_id": ACTOR,
                    "statement_id": STATEMENT,
                })

            denied(
                conn, 7, "Zero decision cycle rejected",
                lambda: decision(
                    DECISION, 0, "review",
                    "imported", "reviewed"
                ),
                "23514",
                "bank_decision_positive_cycle"
            )

            denied(
                conn, 7, "Invalid review transition rejected",
                lambda: decision(
                    DECISION, 1, "review",
                    "imported", "closed"
                ),
                "23514",
                "bank_valid_decision_transition"
            )

            allowed(
                conn, 7, "Valid review decision",
                lambda: decision(
                    DECISION, 1, "review",
                    "imported", "reviewed"
                )
            )

            denied(
                conn, 7, "Duplicate review decision rejected",
                lambda: decision(
                    BASE + 70, 1, "review",
                    "imported", "reviewed"
                ),
                "23505",
                "bank_unique_statement_decision"
            )

            allowed(
                conn, 7, "Valid verify decision",
                lambda: decision(
                    BASE + 71, 1, "verify",
                    "reviewed", "verified"
                )
            )

            allowed(
                conn, 7, "Valid approval decision",
                lambda: decision(
                    BASE + 72, 1, "approve",
                    "verified", "closed"
                )
            )

            allowed(
                conn, 7, "Valid reopen decision",
                lambda: decision(
                    BASE + 73, 1, "reopen",
                    "closed", "imported"
                )
            )

            section("GROUP 8: ORGANIZATIONAL OWNERSHIP")

            denied(
                conn, 8, "Cross-organization run insertion",
                lambda: insert(
                    conn, "payroll_runs",
                    run_values(BASE + 80, PERIOD, ORG_B)
                ),
                "23514",
                expected_message="ownership mismatch"
            )

            denied(
                conn, 8, "Null owner under owned period",
                lambda: insert(
                    conn, "payroll_runs",
                    run_values(BASE + 81, PERIOD, None)
                ),
                "23514",
                expected_message="ownership mismatch"
            )

            denied(
                conn, 8, "Existing run owner reassignment",
                lambda: update(
                    conn, "payroll_runs",
                    "run_id", RUN,
                    {"organization_id": ORG_B}
                ),
                "23514"
            )

            denied(
                conn, 8, "Existing run owner removal",
                lambda: update(
                    conn, "payroll_runs",
                    "run_id", RUN,
                    {"organization_id": None}
                ),
                "23514"
            )

            section("GROUP 9: PERIOD OWNERSHIP PROTECTION")

            denied(
                conn, 9, "Owned period reassignment",
                lambda: update(
                    conn, "payroll_periods",
                    "period_id", PERIOD,
                    {"organization_id": ORG_B}
                ),
                "23514"
            )

            denied(
                conn, 9, "Owned period owner removal",
                lambda: update(
                    conn, "payroll_periods",
                    "period_id", PERIOD,
                    {"organization_id": None}
                ),
                "23514"
            )

            insert(
                conn, "payroll_periods",
                period_values(BASE + 82, None, 2)
            )

            insert(
                conn, "payroll_runs",
                run_values(
                    BASE + 83, BASE + 82, None
                )
            )

            denied(
                conn, 9, "Legacy populated period direct backfill",
                lambda: update(
                    conn, "payroll_periods",
                    "period_id", BASE + 82,
                    {"organization_id": ORG_A}
                ),
                "23514"
            )

            insert(
                conn, "payroll_periods",
                period_values(BASE + 84, None, 3)
            )

            allowed(
                conn, 9, "Empty legacy period ownership assignment",
                lambda: update(
                    conn, "payroll_periods",
                    "period_id", BASE + 84,
                    {"organization_id": ORG_A}
                )
            )

            section("GROUP 10: RESTRICTED RUNTIME AUTHORIZATION")

            def runtime_action(statement):
                conn.execute(
                    sql.SQL("SET LOCAL ROLE {}").format(
                        sql.Identifier(RUNTIME)
                    )
                )

                if scalar(
                    conn, "SELECT current_user"
                ) != RUNTIME:
                    raise RuntimeError(
                        "Runtime role switch failed."
                    )

                conn.execute(statement)

            for table in [
                "banking_payrollworkflow",
                "banking_payrollrunline",
                "banking_payrollworkflowevent",
                "banking_receiptreversal",
                "banking_statementdecision",
            ]:
                denied(
                    conn, 10,
                    f"Restricted runtime read denied: {table}",
                    lambda table=table: runtime_action(
                        sql.SQL(
                            "SELECT * FROM public.{} LIMIT 1"
                        ).format(sql.Identifier(table))
                    ),
                    "42501"
                )

                denied(
                    conn, 10,
                    f"Restricted runtime truncate denied: {table}",
                    lambda table=table: runtime_action(
                        sql.SQL(
                            "TRUNCATE TABLE public.{}"
                        ).format(sql.Identifier(table))
                    ),
                    "42501"
                )

            denied(
                conn, 10,
                "Restricted runtime payroll update denied",
                lambda: runtime_action(
                    sql.SQL(
                        "UPDATE public.banking_payrollworkflow "
                        "SET stage = 'paid' WHERE id = {}"
                    ).format(sql.Literal(WF))
                ),
                "42501"
            )

            verify(
                scalar(conn, "SELECT current_user") != RUNTIME,
                "Privileged test session restored."
            )

            section("GROUP 10: TRANSACTION ATOMICITY")

            original = scalar(
                conn,
                """
                SELECT total_net
                FROM public.payroll_runs
                WHERE run_id = %s
                """,
                (RUN,)
            )

            try:
                with conn.transaction():
                    update(
                        conn, "payroll_runs",
                        "run_id", RUN,
                        {"total_net": 1}
                    )

                    update(
                        conn, "banking_payrollrunline",
                        "id", LINE,
                        {"net": 1}
                    )

                record(
                    10, "Partial transaction rollback",
                    False, "Injected failure did not occur."
                )

            except psycopg.Error as exc:
                restored = scalar(
                    conn,
                    """
                    SELECT total_net
                    FROM public.payroll_runs
                    WHERE run_id = %s
                    """,
                    (RUN,)
                )

                record(
                    10, "Partial transaction rollback",
                    exc.sqlstate == "23514"
                    and restored == original,
                    f"SQLSTATE={exc.sqlstate}; "
                    f"original total restored={restored == original}"
                )

        finally:
            conn.execute("ROLLBACK")
            print("All transaction-scoped fixtures rolled back.")

    section("CONCURRENCY FIXTURE PROVISIONING")

    # Only three reversible rows are committed for concurrency.
    CP = BASE + 100
    CR = BASE + 101
    CW = BASE + 102

    with connect() as conn:
        with conn.transaction():
            insert(
                conn, "payroll_periods",
                period_values(CP, ORG_A, 4)
            )

            insert(
                conn, "payroll_runs",
                run_values(CR, CP, ORG_A)
            )

            insert(
                conn, "banking_payrollworkflow",
                workflow_values(CW, CR)
            )

            conn.execute("SET CONSTRAINTS ALL IMMEDIATE")

        concurrency_fixture_committed = True

    save("concurrency_fixture_manifest.json", {
        "period_id": CP,
        "run_id": CR,
        "workflow_id": CW,
        "expected_stage": "calculated",
    })

    section("GROUP 10: CONCURRENT PAYROLL OPERATIONS")

    ready = threading.Event()
    finished = threading.Event()

    def concurrent_writer():
        try:
            with connect() as worker:
                worker.execute("BEGIN")

                try:
                    worker.execute(
                        "SET LOCAL lock_timeout = '1000ms'"
                    )

                    ready.set()

                    update(
                        worker, "banking_payrollworkflow",
                        "id", CW,
                        {"stage": "submitted"}
                    )

                    return {
                        "accepted": True,
                        "sqlstate": None,
                    }

                except psycopg.Error as exc:
                    return {
                        "accepted": False,
                        "sqlstate": exc.sqlstate,
                        "message": str(exc),
                    }

                finally:
                    worker.execute("ROLLBACK")

        finally:
            finished.set()

    with connect() as holder:
        holder.execute("BEGIN")

        try:
            update(
                holder, "banking_payrollworkflow",
                "id", CW,
                {"stage": "submitted"}
            )

            with ThreadPoolExecutor(max_workers=1) as pool:
                future = pool.submit(concurrent_writer)

                if not ready.wait(timeout=10):
                    raise RuntimeError(
                        "Concurrent worker did not start."
                    )

                result = future.result(timeout=25)

                concurrency_results.append(result)

                record(
                    10,
                    "Concurrent conflicting workflow writer",
                    result["accepted"] is False
                    and result["sqlstate"] == "55P03",
                    str(result)
                )

        finally:
            holder.execute("ROLLBACK")

    with connect() as conn:
        actual = scalar(
            conn,
            """
            SELECT stage
            FROM public.banking_payrollworkflow
            WHERE id = %s
            """,
            (CW,)
        )

        record(
            10, "Concurrent rollback preserves workflow stage",
            actual == "calculated",
            f"Observed stage={actual}"
        )

        # Verify a fresh transaction can progress after lock release.
        conn.execute("BEGIN")

        try:
            update(
                conn, "banking_payrollworkflow",
                "id", CW,
                {"stage": "submitted"}
            )

            record(
                10, "Fresh writer succeeds after lock release",
                scalar(
                    conn,
                    """
                    SELECT stage
                    FROM public.banking_payrollworkflow
                    WHERE id = %s
                    """,
                    (CW,)
                ) == "submitted"
            )

        finally:
            conn.execute("ROLLBACK")


    section("FINANCIAL CONCURRENCY: ROLLBACK-ONLY REVERSALS")
    save("financial_concurrency_fixture_manifest.json", {"client":CLIENT,"invoice":INVOICE,"payments":[PAYMENT,PAYMENT2,COMPENSATION,COMPENSATION2],"account":ACCOUNT,"statement":STATEMENT,"entry":ENTRY,"allocations":[ALLOCATION,ALLOCATION2]})
    with connect() as conn:
        with conn.transaction():
            insert(conn, "clients", {
                "client_id": CLIENT,
                "client_name": "Synthetic client",
                "contact_person": "Test",
                "phone_number": "",
                "email": "client@example.invalid",
                "address": "Synthetic address",
                "created_at": NOW,
                "updated_at": NOW,
                "organization_id": ORG_A,
            })

            insert(conn, "invoices", {
                "invoice_id": INVOICE,
                "client_id": CLIENT,
                "invoice_date": START,
                "due_date": END,
                "description": "Synthetic invoice",
                "status": "pending",
                "created_at": NOW,
                "updated_at": NOW,
                "amendment_amount": 0,
                "amendment_reason": "",
                "contract_amount": 100000,
                "deployed_guards": 1,
                "rate_per_guard": 100000,
                "tax_amount": 0,
                "tax_rate": 0,
                "total_amount": 100000,
            })

            for identity, amount in [
                (PAYMENT, 100000),
                (PAYMENT2, 100000),
                (COMPENSATION, -100000),
                (COMPENSATION2, -100000),
            ]:
                insert(conn, "payments", {
                    "payment_id": identity,
                    "invoice_id": INVOICE,
                    "payment_date": START,
                    "amount": amount,
                    "payment_method": "bank",
                    "remarks": "Synthetic payment",
                    "created_at": NOW,
                    "updated_at": NOW,
                })

            insert(conn, "banking_account", {
                "id": ACCOUNT,
                "name": "Synthetic account",
                "number": "S360TEST001",
                "currency": "UGX",
                "organization_id": ORG_A,
            })

            insert(conn, "banking_statement", {
                "id": STATEMENT,
                "account_id": ACCOUNT,
                "digest": "a" * 64,
                "filename": "synthetic.csv",
                "state": "imported",
                "created": NOW,
                "uploaded_by_id": ACTOR,
            })

            insert(conn, "banking_entry", {
                "id": ENTRY,
                "account_id": ACCOUNT,
                "statement_id": STATEMENT,
                "date": START,
                "reference": "S360TEST001",
                "description": "Synthetic receipt",
                "amount": 100000,
                "kind": "credit",
                "note": "",
            })

            insert(conn, "banking_receiptallocation", {
                "id": ALLOCATION,
                "entry_id": ENTRY,
                "payment_id": PAYMENT,
            })

            insert(conn, "banking_receiptallocation", {
                "id": ALLOCATION2,
                "entry_id": ENTRY,
                "payment_id": PAYMENT2,
            })

            conn.execute("SET CONSTRAINTS ALL IMMEDIATE")
        financial_fixture_committed = True

    def financial_insert(c, identity):
        insert(c, "banking_receiptreversal", {"id":identity,"amount":100000,"reason":"Synthetic concurrency","created_at":NOW,"actor_id":ACTOR,"allocation_id":ALLOCATION,"compensating_payment_id":COMPENSATION})
        c.execute("SET CONSTRAINTS ALL IMMEDIATE")

    def financial_worker():
        with connect() as worker:
            worker.execute("BEGIN")
            try:
                worker.execute("SET LOCAL lock_timeout = '1000ms'")
                financial_insert(worker, BASE+65)
                return "accepted"
            except psycopg.Error as exc:
                return exc.sqlstate
            finally:
                worker.execute("ROLLBACK")

    with connect() as holder:
        holder.execute("BEGIN")
        try:
            financial_insert(holder, BASE+64)
            with ThreadPoolExecutor(max_workers=1) as pool:
                state = pool.submit(financial_worker).result(timeout=25)
            record(6, "Concurrent duplicate reversal waits for lock", state == "55P03", str(state))
        finally:
            holder.execute("ROLLBACK")
    with connect() as conn:
        record(6, "Concurrent reversal rollback leaves no ledger row", scalar(conn, "SELECT count(*) FROM public.banking_receiptreversal WHERE allocation_id=%s", (ALLOCATION,)) == 0)
        conn.execute("BEGIN")
        try:
            financial_insert(conn, BASE+65)
            record(6, "Fresh reversal succeeds after lock release", True)
        except Exception as exc:
            record(6, "Fresh reversal succeeds after lock release", False, str(exc))
        finally:
            conn.execute("ROLLBACK")

except Exception as exc:
    failure = {
        "type": type(exc).__name__,
        "message": str(exc),
    }

    print("\nEXECUTION BLOCKER:", failure, flush=True)

finally:
    section("CONTROLLED CLEANUP AND FINAL RECONCILIATION")

    try:
        if financial_fixture_committed:
            with connect() as conn:
                with conn.transaction():
                    verify(scalar(conn, "SELECT count(*) FROM public.banking_receiptreversal WHERE allocation_id IN (%s,%s)", (ALLOCATION,ALLOCATION2)) == 0, "No committed reversal before financial cleanup.")
                    for table, pk, ids in (
                        ("banking_receiptallocation", "id", [ALLOCATION,ALLOCATION2]),
                        ("banking_entry", "id", [ENTRY]),
                        ("banking_statement", "id", [STATEMENT]),
                        ("banking_account", "id", [ACCOUNT]),
                        ("payments", "payment_id", [PAYMENT,PAYMENT2,COMPENSATION,COMPENSATION2]),
                        ("invoices", "invoice_id", [INVOICE]),
                        ("clients", "client_id", [CLIENT]),
                    ):
                        for identity in ids:
                            delete(conn, table, pk, identity)
                    conn.execute("SET CONSTRAINTS ALL IMMEDIATE")
            financial_fixture_committed = False

        if concurrency_fixture_committed:

            with connect() as conn:
                with conn.transaction():

                    verify(
                        query(
                            conn,
                            """
                            SELECT stage, run_id
                            FROM public.banking_payrollworkflow
                            WHERE id = %s
                            FOR UPDATE
                            """,
                            (CW,)
                        ) == [("calculated", CR)],
                        "Concurrency workflow safe for cleanup."
                    )

                    delete(
                        conn, "banking_payrollworkflow",
                        "id", CW
                    )

                    delete(
                        conn, "payroll_runs",
                        "run_id", CR
                    )

                    delete(
                        conn, "payroll_periods",
                        "period_id", CP
                    )

                    conn.execute(
                        "SET CONSTRAINTS ALL IMMEDIATE"
                    )

            concurrency_fixture_committed = False

        if before is not None:

            with connect(readonly=True) as conn:
                with conn.transaction():
                    conn.execute(
                        "SET TRANSACTION ISOLATION LEVEL "
                        "REPEATABLE READ READ ONLY"
                    )

                    after = fingerprint(conn)

                    verify(
                        before == after,
                        "All original table fingerprints restored."
                    )

                    verify(
                        sequence_state(conn) == sequences_before,
                        "All sequence states preserved."
                    )

                    verify(
                        security_catalog(conn) == catalog_before,
                        "Inspected security catalog preserved."
                    )

            cleanup_verified = True

            verify_sources()

            verify(
                digest(PREFLIGHT) == PREFLIGHT_HASH,
                "Preflight evidence preserved."
            )

            verify(
                digest(SAFETY) == SAFETY_HASH,
                "Migration safety evidence preserved."
            )

    except Exception as exc:
        cleanup_verified = False

        findings.append({
            "group": "cleanup",
            "test": "Final reconciliation",
            "passed": False,
            "detail": str(exc),
        })

        print("CLEANUP BLOCKER:", str(exc))

    section("FINAL BEHAVIORAL TEST CLASSIFICATION")

    group_summary = {}

    for group in range(1, 11):
        cases = [
            row for row in results
            if row["group"] == group
        ]

        passed = sum(
            row["passed"] for row in cases
        )

        group_summary[str(group)] = {
            "executed": len(cases),
            "passed": passed,
            "failed": len(cases) - passed,
            "status": (
                "NOT_EXECUTED" if not cases
                else "PASS" if passed == len(cases)
                else "FAIL"
            ),
        }

        print(
            f"Group {group}: "
            f"{passed}/{len(cases)} passed"
        )

    passed_count = sum(
        row["passed"] for row in results
    )

    failed_count = len(results) - passed_count

    all_groups_executed = all(
        group_summary[str(group)]["executed"] > 0
        for group in range(1, 11)
    )

    tested_database_gate = (
        failure is None
        and not findings
        and all_groups_executed
        and len(results) == 73
        and all(sum(r["test"] == old["test"] and r["group"] == old["group"] for r in results) == 1 for old in previous["results"])
        and cleanup_verified
        and not concurrency_fixture_committed
        and not financial_fixture_committed
    )

    # Application service authorization and comprehensive
    # concurrent invariant testing remain separate requirements.
    complete_acceptance = False

    report = {
        "stage": STAGE,
        "created_at_utc":
            datetime.now(timezone.utc).isoformat(),
        "target_database": TARGET,
        "preflight_evidence_sha256": PREFLIGHT_HASH,
        "previous_migration_assertions": 723,
        "previous_preflight_assertions": 81,
        "successful_safety_assertions": len(assertions),
        "behavioral_tests_executed": len(results),
        "behavioral_tests_passed": passed_count,
        "behavioral_tests_failed": failed_count,
        "all_ten_groups_executed": all_groups_executed,
        "group_summary": group_summary,
        "assertions": assertions,
        "results": results,
        "findings": findings,
        "failure": failure,
        "fixture_manifest": fixtures,
        "concurrency_results": concurrency_results,
        "cleanup_verified": cleanup_verified,
        "concurrency_fixture_remaining":
            concurrency_fixture_committed,
        "original_database_accessed": False,
        "new_database_created": False,
        "application_source_modified": False,
        "migrations_applied": False,
        "tested_database_behavioral_gate_passed":
            tested_database_gate,
        "financial_fixture_remaining": financial_fixture_committed,
        "application_service_tests_executed": False,
        "complete_migration_acceptance":
            complete_acceptance,
        "production_deployment": False,
        "status": (
            "database_behavioral_gate_passed_pending_service_review"
            if tested_database_gate
            else "behavioral_acceptance_blocked"
        ),
    }

    path = save(
        "consolidated_behavioral_execution.json",
        report
    )

    report_hash = digest(path)

    path.with_suffix(".sha256").write_text(
        report_hash + "\n",
        encoding="utf-8"
    )

    section("CONSOLIDATED EXECUTION SUMMARY")

    print("Stage:", STAGE)
    print("Database:", TARGET)
    print("Safety assertions:", len(assertions))
    print("Behavioral tests executed:", len(results))
    print("Behavioral tests passed:", passed_count)
    print("Behavioral tests failed:", failed_count)
    print("All ten groups executed:", all_groups_executed)
    print("Security findings:", len(findings))
    print("Fixture cleanup verified:", cleanup_verified)
    print("Concurrency fixture remaining:",
          concurrency_fixture_committed)
    print("Database behavioral gate:", tested_database_gate)
    print("Complete migration acceptance:", complete_acceptance)
    print("Evidence file:", path)
    print("Evidence SHA256:", report_hash)
    print("STATUS:", report["status"])

    if findings:
        section("SECURITY FINDINGS REQUIRING REVIEW")

        for item in findings:
            print(json.dumps(item, default=str))

    if not tested_database_gate:
        raise SystemExit(2)
