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

## Client self-service portal

Client contacts sign in at `/client/login/` with the email address or generated login ID for their Client record. Client portal accounts are standard Django users and do not require an Employee record.

System administrators can create a client login from **Access Control & Password Management** by selecting a Client record. The screen uses Client data, not Employee data, and emails a secure password-setup link to the client's contact email. Alternatively, an administrator can set a temporary password from the account row; it is forced to change at first login and should be shared with the client through a secure channel. The client signs in using their contact email or generated login ID. Accounts without a usable password are marked **Setup required**, and administrators can resend the setup link from the account row. SMTP must be configured for invitation and password-reset emails.

In Django Admin, an administrator with Client change permission can select **Set credentials** on a Client row to set a temporary password, or run **Invite client contact to the self-service portal** to email a password-setup link. These workflows create or update a separate, unprivileged portal login from the client's contact name and email and grant access to that client's sites and issued invoices across contracts. The contact can request a password reset from the client login page.

Existing `ClientUserAccess` grants that name a contract remain limited to that contract. A blank contract only grants client-wide access when **Can view all contracts** is explicitly enabled; a blank contract alone does not grant access. Draft invoices remain hidden from client accounts.

## Vercel release readiness

The Vercel build applies database migrations, verifies that no migrations remain unapplied, then collects static files. A failed migration or migration-state check must fail the build; do not treat a successful Django startup or database connection as proof that the deployed schema is current.

After deployment, `/system/health/` returns HTTP 200 only when the database is reachable and all migration graph leaves are applied. If migrations are pending, it returns HTTP 503 with their app and migration names. Use that endpoint as a release smoke check. If `DJANGO_AUTO_MIGRATE` is enabled for Vercel startup, any migration failure also prevents the application from starting.
