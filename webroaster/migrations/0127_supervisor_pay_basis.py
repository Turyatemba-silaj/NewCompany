from decimal import Decimal

from django.core.validators import MinValueValidator
from django.db import migrations, models


class Migration(migrations.Migration):
    atomic = True
    dependencies = [("webroaster", "0126_historical_attendance_evidence")]
    operations = [
        migrations.AddField(
            model_name="employee", name="supervisor_pay_basis",
            field=models.CharField(choices=[("wage", "Daily wage"), ("monthly", "Fixed monthly")],
                                   default="wage", editable=False, max_length=12),
        ),
        migrations.AddField(
            model_name="employee", name="supervisor_monthly_salary",
            field=models.DecimalField(blank=True, null=True, editable=False,
                                      max_digits=10, decimal_places=2,
                                      validators=[MinValueValidator(Decimal("0.01"))]),
        ),
        migrations.AddField(
            model_name="employee", name="supervisor_pay_basis_effective_from",
            field=models.DateField(blank=True, null=True, editable=False),
        ),
        migrations.AddConstraint(
            model_name="employee",
            constraint=models.CheckConstraint(
                condition=(
                    models.Q(supervisor_pay_basis="wage", supervisor_monthly_salary__isnull=True)
                    | models.Q(supervisor_pay_basis="monthly", supervisor_monthly_salary__isnull=False,
                               supervisor_monthly_salary__gt=0,
                               supervisor_pay_basis_effective_from__isnull=False)
                ),
                name="s360_supervisor_pay_basis_valid",
            ),
        ),
    ]
