"""Register the Banking & Reconciliation route and sidebar on a NewCompany checkout."""

from datetime import datetime
from pathlib import Path
import shutil


def insert_before(path, marker, anchor, value):
    original = path.read_bytes()
    if marker in original:
        return original, original
    if original.count(anchor) != 1:
        raise SystemExit(f"Navigation layout differs in {path}. Add the Banking route or sidebar link manually.")
    newline = b"\r\n" if b"\r\n" in original else b"\n"
    return original, original.replace(anchor, value.replace(b"\n", newline) + anchor, 1)


def main():
    if not Path("manage.py").is_file():
        raise SystemExit("Run this command from the NewCompany project folder.")
    url = Path("NewCompany/urls.py")
    sidebar = Path("webroaster/templates/webroaster/base.html")
    edits = [
        (url, *insert_before(
            url, b"banking.urls",
            b'    path("", include("webroaster.urls")),',
            b'    path("banking/", include("banking.urls")),\n',
        )),
        (sidebar, *insert_before(
            sidebar, b"banking_visible",
            b"                {% for department in sidebar_departments %}",
            b"                {% load banking_access %}\n"
            b"                {% banking_visible request.user as show_banking %}\n"
            b'                {% if show_banking %}<a class="nav-link" href="{% url \'banking:index\' %}">'
            b"Banking &amp; Reconciliation</a>{% endif %}\n",
        )),
    ]
    compile(edits[0][2], str(url), "exec")
    changes = [(path, updated) for path, original, updated in edits if original != updated]
    if not changes:
        print("Banking navigation is already installed.")
        return
    backup = Path.home() / "erp_backups" / f"banking_navigation_{datetime.now():%Y%m%d_%H%M%S_%f}"
    for path, _ in changes:
        destination = backup / path
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, destination)
    for path, updated in changes:
        path.write_bytes(updated)
    print(f"Installed banking navigation. Backups are in {backup}.")


if __name__ == "__main__":
    main()
