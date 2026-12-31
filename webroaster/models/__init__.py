from pathlib import Path

_models_dir = Path(__file__).resolve().parent
_app_dir = _models_dir.parent

for _models_path in (
    _models_dir / "hr.py",
    _models_dir / "operations.py",
    _models_dir / "finance.py",
    _app_dir / "models.py",
):
    exec(compile(_models_path.read_text(encoding="utf-8-sig"), str(_models_path), "exec"), globals())

__all__ = [name for name in globals() if not name.startswith("_")]


# SECURE360 PAYROLL OWNERSHIP FOUNDATION
from django.db import models as _s360_models

PayrollPeriod.add_to_class(
    "organization",
    _s360_models.ForeignKey(
        "enterprise.Organization",
        on_delete=_s360_models.PROTECT,
        null=True,
        blank=True,
        related_name="+",
        db_index=True,
    ),
)

PayrollRun.add_to_class(
    "organization",
    _s360_models.ForeignKey(
        "enterprise.Organization",
        on_delete=_s360_models.PROTECT,
        null=True,
        blank=True,
        related_name="+",
        db_index=True,
    ),
)


# FIN.1 authoritative accounting ledger
from .fin1 import FinAccount, FinPeriod, FinJournal, FinLine, FinAuditEvidence
