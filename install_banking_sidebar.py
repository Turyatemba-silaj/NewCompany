"""Install the expandable Banking sidebar in an existing NewCompany checkout."""

from datetime import datetime
from pathlib import Path
import re
import shutil


def main():
    base = Path("webroaster/templates/webroaster/base.html")
    dashboard = Path("banking/templates/banking/index.html")
    if not Path("manage.py").is_file():
        raise SystemExit("Run from the NewCompany folder containing manage.py.")
    if not all(path.is_file() for path in (base, dashboard, dashboard.with_name("sidebar.html"))):
        raise SystemExit("Extract the sidebar update into the NewCompany project folder first.")

    original = base.read_bytes()
    include = b'{% include "banking/sidebar.html" %}'
    if include in original:
        updated = original
    else:
        legacy = rb'(?m)^([ \t]*){% if show_banking %}<a\b[^\r\n]*>Banking &amp; Reconciliation</a>{% endif %}'
        anchor = rb'(?m)^([ \t]*){% for department in sidebar_departments %}'
        if len(re.findall(legacy, original)) == 1:
            updated = re.sub(legacy, lambda match: match[1] + include, original, count=1)
        elif b"banking:index" not in original and len(re.findall(anchor, original)) == 1:
            newline = b"\r\n" if b"\r\n" in original else b"\n"
            updated = re.sub(anchor, lambda match: match[1] + include + newline + match[0], original, count=1)
        else:
            raise SystemExit("The existing Banking sidebar differs. No template changes were saved.")

    dashboard_original = dashboard.read_bytes()
    if b'id="bank-accounts"' in dashboard_original:
        dashboard_updated = dashboard_original
    elif dashboard_original.count(b"<h2>Bank Accounts</h2>") == 1:
        dashboard_updated = dashboard_original.replace(
            b"<h2>Bank Accounts</h2>", b'<h2 id="bank-accounts">Bank Accounts</h2>',
        )
    else:
        raise SystemExit("The Bank Accounts heading differs. No template changes were saved.")

    changes = [(path, new) for path, old, new in (
        (base, original, updated), (dashboard, dashboard_original, dashboard_updated),
    ) if old != new]
    if not changes:
        print("Banking sidebar is already installed.")
        return
    backup = Path.home() / "erp_backups" / f"banking_sidebar_{datetime.now():%Y%m%d_%H%M%S_%f}"
    for path, _ in changes:
        target = backup / path
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, target)
    for path, new in changes:
        path.write_bytes(new)
    print(f"Installed Banking sidebar. Backups: {backup}")


if __name__ == "__main__":
    main()
