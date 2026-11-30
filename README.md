# Connect ERP Payroll to Banking & Reconciliation

Requires the previously installed NewCompany Banking Daily Reconciliation update and its applied banking migration `0002_daily_reconciliation`.

Back up the four Banking files in this package before extracting into the folder that contains `manage.py`. With the cPanel Python environment active, run:

```bash
python install_payroll_banking_link.py &&
python manage.py check
```

The installer updates the existing Payroll dashboard template in place and backs it up. This update requires no database migration. Restart the matching app in cPanel after checks pass.

As Finance Officer or Head of Finance, open **Payroll → Payroll Payments in Banking**. Choose an Approved, Paid or Locked run with a positive saved net total. Runs already registered are listed in the table instead. Enter the bank account, actual payment date and reference, and choose one batch debit or individual employee debits. Register the payment, then use **Find Match** after importing the bank statement. The registered payments table shows match progress and provides the reconciliation CSV.

The connection uses the ERP database and the existing PayrollRun and PayrollPayment link. The transfer of funds happens through the bank. This update does not change payroll approval or mark runs paid.
