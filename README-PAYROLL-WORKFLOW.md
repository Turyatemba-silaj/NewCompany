# NewCompany Payroll Run and Payment Workflow

Requires the Banking Daily Reconciliation and Payroll Banking Integration updates. Use a staging copy before installing on the live ERP.

## Install

1. Back up the database and the existing `banking/` files. Confirm the app root in cPanel contains `manage.py`. Extract this ZIP there, merging the Banking files into the existing folder.
2. Activate the app's cPanel Python virtual environment and run:

   ```bash
   python manage.py check &&
   python manage.py showmigrations banking &&
   python manage.py migrate banking --plan
   ```

   The plan should show `banking.0003_payroll_workflow`. The previous `banking.0002_daily_reconciliation` must already be applied.

   ```bash
   python manage.py migrate banking &&
   python manage.py check
   ```

3. Restart the app serving the ERP URL and open **Banking & Reconciliation → Payroll Run Workflow**. The existing ERP Payroll link also leads into the Banking payroll pages. Assign the exact Django groups **Finance Officer**, **Finance Manager**, **Head of Finance**, and **Cashier** to the designated active users. Each stage of a submitted run needs a separate account.

## Process

1. **Finance Officer** selects the pay period and salary records, runs the calculation, reviews the per-employee figures and submits the run.
2. **Finance Manager** filters for runs awaiting verification and verifies them or returns them with a reason.
3. **Head of Finance** opens the run's payroll reconciliation page before approval. It compares calculated payable shifts and rates with current attendance and shows scheduled and actual guards, site, date, and exceptions; attendance records can be expanded from each employee total. Approve verified runs there or return them with a reason. Changed attendance or rates since calculation are flagged for review. Returned runs go back to Finance Officer for recalculation and resubmission.
4. **Cashier** filters for runs awaiting bank payment. After paying through the bank, the Cashier records the actual date, account, bank reference and whether the bank shows one batch debit or separate employee debits. The action marks the ERP run paid and registers the Banking payment from the approved calculation in the same database transaction.
5. **Finance Officer or Head of Finance** imports the bank statement and matches the debit through **Find Match**. The registered payroll payment shows the match progress.

The run uses existing ERP salary rules, payable attendance for the selected dates, and deductions or recoveries already recorded in ERP for the period. The calculation saves a snapshot of the gross, deductions and net amount for each employee. It does not post new salary advance or loan recoveries. Check the source records for the pay period before submitting. Use a full calendar month for monthly salary records, a Monday-to-Sunday week for weekly records, and the ERP's even ISO week start and 14-day window for fortnightly records. Historical calculations use the salary profile currently stored in ERP and the selected period's recorded attendance and deductions.

Banking continues to show previously registered payroll payments. Eligible older ERP runs created outside this workflow can still be registered through the existing historical payment form. The workflow protects new runs from being registered there.

Local SQLite verification covered calculation, role and stage checks, return and resubmission, payment replay, the banking schema upgrade, and matching an individual payroll debit. Live MariaDB and cPanel verification remain pending.
