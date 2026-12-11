import os

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "secure360.settings")

from secure360.wsgi import application
