"""WSGI file for PythonAnywhere (template).

How to use it (full guide: docs/deploy-pythonanywhere.md):
1. On PythonAnywhere, open the Web tab and click the link of the
   "WSGI configuration file" (/var/www/<username>_pythonanywhere_com_wsgi.py).
2. Delete everything in that file and paste this whole file.
3. Change YOUR_PA_USERNAME in the REPO_DIR line below to your PythonAnywhere
   user name. That is the only change.
4. Click Save, then click the green Reload button on the Web tab.

(`scripts/deploy_pythonanywhere.py --setup` can also fill in REPO_DIR and
upload this file for you.)

PythonAnywhere only uses the file in /var/www. It ignores backend/config/wsgi.py,
which stays for Render and for local gunicorn runs.

There are no secrets in this file. backend/config/settings.py reads the .env
file in the repo root by itself (SECRET_KEY, ALLOWED_HOSTS, TOMTOM_API_KEY, ...),
so this file does not need python-dotenv.

We do not change the working directory (os.chdir): settings.py builds every
path (the .env file, STATIC_ROOT, the SQLite file, CACHE_DIR) from its own
location, so the app works from any working directory.
"""

import os
import sys

# The folder where you ran "git clone". CHANGE YOUR_PA_USERNAME.
REPO_DIR = "/home/YOUR_PA_USERNAME/safe-truck-route"

if "YOUR_PA_USERNAME" in REPO_DIR:
    raise RuntimeError("Edit the WSGI file: put your PythonAnywhere user name in REPO_DIR.")

# Django's project lives in backend/ (manage.py, the config package and the planner app).
BACKEND_DIR = os.path.join(REPO_DIR, "backend")
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

os.environ["DJANGO_SETTINGS_MODULE"] = "config.settings"

from django.core.wsgi import get_wsgi_application  # noqa: E402  (must come after the sys.path change)

application = get_wsgi_application()
