"""Add a role-aware Banking link to the existing ERP Payroll dashboard."""

from datetime import datetime
from pathlib import Path
import re
import shutil


def main():
    path = Path("webroaster/templates/webroaster/payroll_dashboard.html")
    if not Path("manage.py").is_file() or not path.is_file():
        raise SystemExit("Run from the project folder containing manage.py and the Payroll dashboard.")
    original = path.read_bytes()
    if b"banking_payroll_visible" in original:
        print("The Payroll dashboard link is already installed.")
        return
    anchor = rb'(?m)^([ \t]*)<div class="actions">\r?$'
    if len(re.findall(anchor, original)) != 1:
        raise SystemExit("Payroll dashboard layout differs. No template changes were saved.")
    newline = b"\r\n" if b"\r\n" in original else b"\n"
    lines = [
        b"{% load banking_access %}",
        b"{% banking_payroll_visible request.user as can_open_payroll_banking %}",
        b"{% url 'banking:payroll' as payroll_banking_url %}",
        b"{% if can_open_payroll_banking and payroll_banking_url %}",
        b'<a class="btn" href="{{ payroll_banking_url }}">Payroll Payments in Banking</a>',
        b"{% endif %}",
    ]
    updated = re.sub(
        anchor, lambda match: match.group() + (b"\n" if newline == b"\r\n" else newline)
        + newline.join(match[1] + b"    " + line for line in lines), original, count=1,
    )
    backup = Path.home() / "erp_backups" / "payroll_banking" / f"payroll_dashboard_{datetime.now():%Y%m%d_%H%M%S_%f}.html"
    backup.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(path, backup)
    path.write_bytes(updated)
    print(f"Payroll dashboard link installed. Backup: {backup}")


if __name__ == "__main__":
    main()
