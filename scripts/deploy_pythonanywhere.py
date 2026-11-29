"""Deploy the React app to PythonAnywhere and reload the web app.

Run it on YOUR computer (not on PythonAnywhere), from the repo root (Git Bash):

    .venv/Scripts/python scripts/deploy_pythonanywhere.py             # build, upload, reload, check
    .venv/Scripts/python scripts/deploy_pythonanywhere.py --dry-run   # only show what it would do
    .venv/Scripts/python scripts/deploy_pythonanywhere.py --setup     # first deploy: also set up the web app

What it does:
1. Runs "npm run build" in frontend/ (skip with --skip-build).
2. Uploads every file of frontend/dist into <PA_REPO_DIR>/backend/staticfiles/
   with the PythonAnywhere Files API.
3. With --prune, deletes files in that folder that the new build does not have
   (old hashed JS and CSS files).
4. Reloads the web app.
5. Checks /api/health/, the home page and one JS file (skip with --no-check).

Why we only upload into backend/staticfiles:
- That folder is STATIC_ROOT. With DEBUG=False, the PythonAnywhere static
  mapping (or WhiteNoise) serves /static/ from it, and views.spa_index reads
  index.html from it.
- `collectstatic` would only copy frontend/dist into it (frontend/dist is the
  only folder in STATICFILES_DIRS; DRF's own files are only for its browsable
  API, which this app does not use). So uploading frontend/dist there gives
  the same result, and we do not need Node.js or collectstatic on the server.
- frontend/dist itself is only read by collectstatic and by DEBUG=True runs, so
  the server does not need it.

Settings come from the repo-root .env file (gitignored). Real environment
variables win over the file:
    PA_USERNAME   your PythonAnywhere user name (required)
    PA_API_TOKEN  your API token (Account page > API token tab; required, except for --dry-run)
    PA_HOST       www.pythonanywhere.com (default) or eu.pythonanywhere.com
    PA_REPO_DIR   where the repo is on PythonAnywhere (default /home/<PA_USERNAME>/safe-truck-route)

The token is never printed. Every error message is masked before it is shown.

Full guide: docs/deploy-pythonanywhere.md
"""

import argparse
import logging
import os
import posixpath
import re
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote

import environ
import requests

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_ENV_FILE = REPO_ROOT / ".env"
DEFAULT_DIST_DIR = REPO_ROOT / "frontend" / "dist"
FRONTEND_DIR = REPO_ROOT / "frontend"
WSGI_TEMPLATE = REPO_ROOT / "deploy" / "pythonanywhere_wsgi.py"

DEFAULT_HOST = "www.pythonanywhere.com"
KNOWN_HOSTS = ("www.pythonanywhere.com", "eu.pythonanywhere.com")
DEFAULT_PYTHON = "3.13"
DEFAULT_VENV = "safe-truck-route-venv"
STATIC_URL = "/static/"

API_TIMEOUT_S = 60  # one API call (an upload of a 1 MB JS file included)
SITE_TIMEOUT_S = 60  # one request to the deployed site
MAX_TRIES = 3  # tries per API call when PythonAnywhere answers 429 (40 calls per minute per endpoint)
RETRY_WAIT_S = 20
USER_AGENT = "safe-truck-route-deploy-script"

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_CHECK_FAILED = 2


class DeployError(Exception):
    """A problem we can explain in one message. main() prints it and stops."""


@dataclass
class Config:
    username: str
    token: str
    host: str  # API host: www.pythonanywhere.com or eu.pythonanywhere.com
    repo_dir: str  # absolute path of the repo on PythonAnywhere, no trailing slash
    domain: str  # the site: <username>.pythonanywhere.com


# ---------------------------------------------------------------------------
# Small pure helpers (no network, easy to test)
# ---------------------------------------------------------------------------


def mask(text, secret: str) -> str:
    """Replace the secret (the API token) with *** in any text we show."""
    text = str(text)
    if secret:
        text = text.replace(secret, "***")
    return text


def site_domain(username: str, host: str) -> str:
    """The web app's domain. EU accounts get <user>.eu.pythonanywhere.com."""
    if host == "eu.pythonanywhere.com":
        return f"{username.lower()}.eu.pythonanywhere.com"
    return f"{username.lower()}.pythonanywhere.com"


def static_dir(repo_dir: str) -> str:
    """STATIC_ROOT on the server (settings.py: BASE_DIR / "staticfiles")."""
    return repo_dir.rstrip("/") + "/backend/staticfiles"


def remote_path(remote_dir: str, relative: str) -> str:
    """Join a server folder and a relative file path with forward slashes.

    On Windows a relative path can contain backslashes (assets\\index.js);
    the server is Linux, so we always use "/".
    """
    relative = relative.replace("\\", "/").lstrip("/")
    return remote_dir.rstrip("/") + "/" + relative


def wsgi_file_path(domain: str) -> str:
    """The WSGI file PythonAnywhere uses, for example /var/www/demo_pythonanywhere_com_wsgi.py."""
    return "/var/www/" + domain.replace(".", "_") + "_wsgi.py"


def python_version_code(version: str) -> str:
    """"3.13" -> "python313" (the format of the webapps API)."""
    if not re.fullmatch(r"3\.\d{1,2}", version):
        raise DeployError(f"Python version must look like 3.13, not {version!r}.")
    return "python" + version.replace(".", "")


def api_base(cfg: Config) -> str:
    return f"https://{cfg.host}/api/v0/user/{cfg.username}"


def files_url(cfg: Config, server_file: str) -> str:
    """Files API URL for one absolute server path (spaces and other odd characters are %-encoded)."""
    return api_base(cfg) + "/files/path" + quote(server_file, safe="/")


def tree_url(cfg: Config) -> str:
    return api_base(cfg) + "/files/tree/"


def webapp_url(cfg: Config) -> str:
    return api_base(cfg) + f"/webapps/{cfg.domain}/"


def reload_url(cfg: Config) -> str:
    return webapp_url(cfg) + "reload/"


def list_dist_files(dist_dir: Path) -> list[str]:
    """All files of the built app, as relative paths with "/", index.html last.

    index.html goes last on purpose: until it is replaced, the old page keeps
    naming the old JS and CSS files, which are still on the server. So a
    visitor never gets a page that names a file that is not uploaded yet.
    """
    if not (dist_dir / "index.html").is_file():
        raise DeployError(f"{dist_dir} has no index.html. Build the app first (or drop --skip-build).")
    files = []
    for path in sorted(dist_dir.rglob("*")):
        if path.is_file():
            files.append(path.relative_to(dist_dir).as_posix())
    files.sort(key=lambda rel: rel == "index.html")  # stable sort: False (other files) first
    return files


def select_stale(server_files: list[str], keep: set[str], remote_dir: str) -> list[str]:
    """Server files that the new build does not have. Folders (ending in "/") are skipped.

    Safety: every path must be inside remote_dir (backend/staticfiles). If the
    server lists anything else, we stop before deleting anything.
    """
    root = remote_dir.rstrip("/")
    outside = []
    stale = []
    for path in server_files:
        path = str(path)
        if path.rstrip("/") == root:
            continue  # the folder itself
        if not posixpath.normpath(path).startswith(root + "/"):
            outside.append(path)
        elif not path.endswith("/") and path not in keep:
            stale.append(path)
    if outside:
        raise DeployError(
            f"--prune stopped: the server listed {len(outside)} path(s) outside {root}/ "
            f"(for example {outside[0]}). Nothing was deleted."
        )
    return sorted(stale)


def render_wsgi(template: str, repo_dir: str) -> str:
    """Put the real repo folder into the REPO_DIR line of the WSGI template."""
    pattern = re.compile(r'^REPO_DIR = ".*"$', re.MULTILINE)
    if not pattern.search(template):
        raise DeployError("The WSGI template has no REPO_DIR line.")
    return pattern.sub(f'REPO_DIR = "{repo_dir}"', template, count=1)


# ---------------------------------------------------------------------------
# Settings from .env
# ---------------------------------------------------------------------------


def read_env_file(env_file: Path) -> dict:
    """Read KEY=value lines of the .env file with django-environ, without changing os.environ."""

    class FileOnlyEnv(environ.Env):
        ENVIRON = {}  # read_env() writes into this dict instead of os.environ

    # django-environ logs bad lines with their full text. The .env file holds
    # secrets, so we keep those log lines quiet.
    logging.getLogger("environ").setLevel(logging.ERROR)
    if env_file.is_file():
        FileOnlyEnv.read_env(str(env_file))
    return dict(FileOnlyEnv.ENVIRON)


def load_config(env_file: Path, environ_vars) -> Config:
    """Build the Config from real environment variables first, then the .env file."""
    file_values = read_env_file(env_file)

    def get(name: str, default: str = "") -> str:
        value = environ_vars.get(name) or file_values.get(name) or default
        return value.strip()

    username = get("PA_USERNAME")
    if not username:
        raise DeployError("PA_USERNAME is missing. Add PA_USERNAME=<your PythonAnywhere user name> to the .env file.")
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", username):
        raise DeployError(f"PA_USERNAME {username!r} has characters a PythonAnywhere user name cannot have.")

    host = get("PA_HOST", DEFAULT_HOST).lower()
    host = host.removeprefix("https://").removeprefix("http://").rstrip("/")
    if host not in KNOWN_HOSTS:
        raise DeployError(f"PA_HOST must be one of {', '.join(KNOWN_HOSTS)}, not {host!r}.")

    repo_dir = get("PA_REPO_DIR", f"/home/{username}/safe-truck-route").rstrip("/")
    if not repo_dir.startswith("/"):
        raise DeployError(f"PA_REPO_DIR must be an absolute path like /home/{username}/safe-truck-route.")

    token = get("PA_API_TOKEN")
    return Config(username, token, host, repo_dir, site_domain(username, host))


# ---------------------------------------------------------------------------
# PythonAnywhere API client
# ---------------------------------------------------------------------------


def explain_http_error(cfg: Config, status: int, body: str, what: str) -> str:
    """A clear message for a failed API call. The body is masked before it is cut."""
    if status == 401:
        return (
            f"PythonAnywhere did not accept the API token (HTTP 401) while {what}. "
            "Make a new token (Account page > API token tab) and put it in PA_API_TOKEN in .env."
        )
    if status == 403:
        return (
            f"PythonAnywhere refused access (HTTP 403) while {what}. "
            f"The token may be wrong, or it may belong to another user than PA_USERNAME ({cfg.username})."
        )
    if status == 404:
        return (
            f"Not found (HTTP 404) while {what}. Check PA_USERNAME (now {cfg.username}) and "
            f"PA_HOST (now {cfg.host}; use eu.pythonanywhere.com for an EU account). "
            "If the web app does not exist yet, follow the guide's Web tab step or use --setup."
        )
    return f"HTTP {status} from PythonAnywhere while {what}: {mask(body, cfg.token)[:300]}"


class PAClient:
    """A small wrapper around the PythonAnywhere API.

    It adds the token header, a timeout, a short wait when PythonAnywhere
    answers 429 (too many requests), and clear, masked error messages.
    """

    def __init__(self, cfg: Config, session=None, sleep=time.sleep):
        self.cfg = cfg
        self.session = session if session is not None else requests.Session()
        self.sleep = sleep

    def call(self, method: str, url: str, what: str, ok=(200, 201, 204), **kwargs):
        """Send one API request. Returns the response if its status is in `ok`."""
        headers = {"Authorization": f"Token {self.cfg.token}", "User-Agent": USER_AGENT}
        response = None
        for attempt in range(MAX_TRIES):
            try:
                response = self.session.request(method, url, headers=headers, timeout=API_TIMEOUT_S, **kwargs)
            except requests.RequestException as exc:
                message = (
                    f"Could not reach {self.cfg.host} while {what} ({type(exc).__name__}: {mask(exc, self.cfg.token)[:200]}). "
                    "Check your internet connection and PA_HOST."
                )
                raise DeployError(mask(message, self.cfg.token)) from None
            if response.status_code == 429 and attempt < MAX_TRIES - 1:
                print(f"  PythonAnywhere says 'too many requests'. Waiting {RETRY_WAIT_S} s ...")
                self.sleep(RETRY_WAIT_S)
                continue
            break
        if response.status_code not in ok:
            message = explain_http_error(self.cfg, response.status_code, response.text, what)
            raise DeployError(mask(message, self.cfg.token))
        return response


# ---------------------------------------------------------------------------
# Deploy steps
# ---------------------------------------------------------------------------


def run_build(frontend_dir: Path) -> None:
    """Run "npm run build" in frontend/ (TypeScript check + Vite build into frontend/dist)."""
    npm = shutil.which("npm")  # finds npm.cmd on Windows
    if npm is None:
        raise DeployError("npm was not found. Install Node.js 22, or build yourself and use --skip-build.")
    print("Building the frontend (npm run build) ...")
    result = subprocess.run([npm, "run", "build"], cwd=frontend_dir)
    if result.returncode != 0:
        raise DeployError("npm run build failed. Fix the error above and run the script again.")


def upload_files(client: PAClient, dist_dir: Path, files: list[str], remote_dir: str) -> None:
    """Upload each file. The Files API creates missing folders and overwrites old files."""
    for number, relative in enumerate(files, start=1):
        target = remote_path(remote_dir, relative)
        content = (dist_dir / relative).read_bytes()
        print(f"  [{number}/{len(files)}] {target}")
        client.call(
            "POST",
            files_url(client.cfg, target),
            what=f"uploading {relative}",
            ok=(200, 201),  # 201 = new file, 200 = file replaced
            files={"content": (Path(relative).name, content)},
        )


def prune_files(client: PAClient, files: list[str], remote_dir: str) -> None:
    """Delete server files in remote_dir that are not part of the new build."""
    response = client.call(
        "GET", tree_url(client.cfg), what="listing the static folder", ok=(200,), params={"path": remote_dir + "/"}
    )
    server_files = response.json()
    if not isinstance(server_files, list):
        raise DeployError("--prune stopped: the folder listing was not a list. Nothing was deleted.")
    keep = {remote_path(remote_dir, relative) for relative in files}
    stale = select_stale(server_files, keep, remote_dir)
    if not stale:
        print("  Nothing to delete.")
    for path in stale:
        print(f"  delete {path}")
        client.call("DELETE", files_url(client.cfg, path), what=f"deleting {path}", ok=(200, 204))


def reload_webapp(client: PAClient) -> None:
    """Reload the web app so it picks up new files and code.

    HTTP 409 with "slow_startup_error" means the app took long to start. That
    is only a warning: the app may still be fine, so we let the checks decide.
    """
    response = client.call("POST", reload_url(client.cfg), what="reloading the web app", ok=(200, 201, 204, 409))
    if response.status_code != 409:
        print("  Reloaded.")
        return
    try:
        error = response.json().get("error", "")
    except ValueError:
        error = ""
    if error == "slow_startup_error":
        print("  Warning: the web app was slow to start. Check the error log on the Web tab if the checks fail.")
        return
    raise DeployError(mask(f"Reload failed (HTTP 409, {error or mask(response.text, client.cfg.token)[:200]}).", client.cfg.token))


def fetch(session, url: str):
    """GET a page of the deployed site (no token header). Returns the response or None."""
    try:
        return session.request("GET", url, headers={"User-Agent": USER_AGENT}, timeout=SITE_TIMEOUT_S)
    except requests.RequestException as exc:
        print(f"  could not reach {url} ({type(exc).__name__})")
        return None


def check_site(session, domain: str) -> bool:
    """Check /api/health/, the home page and one JS file of the deployed site."""
    base = f"https://{domain}"
    all_ok = True

    health = fetch(session, base + "/api/health/")
    health_ok = False
    if health is not None and health.status_code == 200:
        try:
            health_ok = health.json().get("ok") is True
        except ValueError:
            health_ok = False
    print(f"  {'OK  ' if health_ok else 'FAIL'} {base}/api/health/" + ("" if health_ok else _status_text(health)))
    all_ok = all_ok and health_ok

    home = fetch(session, base + "/")
    home_ok = home is not None and home.status_code == 200 and 'id="root"' in home.text
    detail = ""
    if home is not None and "Frontend not built" in home.text:
        detail = " (index.html is missing in backend/staticfiles: run this script without --dry-run)"
    elif not home_ok:
        detail = _status_text(home)
    print(f"  {'OK  ' if home_ok else 'FAIL'} {base}/" + detail)
    all_ok = all_ok and home_ok

    # One JS file named in the page: this tests the /static/ mapping (or WhiteNoise).
    match = re.search(r'src="(/static/[^"]+\.js)"', home.text) if home_ok else None
    if match:
        asset = fetch(session, base + match.group(1))
        asset_ok = asset is not None and asset.status_code == 200
        print(f"  {'OK  ' if asset_ok else 'FAIL'} {base}{match.group(1)}" + ("" if asset_ok else _status_text(asset)))
        all_ok = all_ok and asset_ok
    return all_ok


def _status_text(response) -> str:
    if response is None:
        return " (no answer)"
    return f" (HTTP {response.status_code})"


# ---------------------------------------------------------------------------
# --setup: create and configure the web app with the Webapps API
# ---------------------------------------------------------------------------


def find_webapp(client: PAClient) -> dict | None:
    """Return our web app from the list of the user's web apps, or None.

    We read the LIST and do not GET the web app itself: for a web app that does
    not exist yet, PythonAnywhere answers that GET with 403 ("You do not have
    permission"), not 404, so we could not tell it apart from a bad token.
    """
    response = client.call("GET", api_base(client.cfg) + "/webapps/", what="listing your web apps", ok=(200,))
    try:
        webapps = response.json()
    except ValueError:
        webapps = []
    if not isinstance(webapps, list):
        webapps = []
    for webapp in webapps:
        if isinstance(webapp, dict) and webapp.get("domain_name") == client.cfg.domain:
            return webapp
    return None


def ensure_webapp(client: PAClient, python_version: str) -> None:
    """Create the web app (manual configuration) if it does not exist yet."""
    cfg = client.cfg
    code = python_version_code(python_version)
    webapp = find_webapp(client)
    if webapp is not None:
        current = webapp.get("python_version", "?")
        print(f"  Web app {cfg.domain} exists (Python: {current}).")
        if current not in (python_version, code):  # GET answers "3.13"; the create call takes "python313"
            print(f"  Note: it uses Python {current}, not {python_version}. The virtualenv must use the same version.")
        return
    response = client.call(
        "POST",
        api_base(cfg) + "/webapps/",
        what="creating the web app",
        ok=(200, 201),
        data={"domain_name": cfg.domain, "python_version": code},
    )
    try:
        body = response.json()
    except ValueError:
        body = {}
    if isinstance(body, dict) and body.get("status") == "ERROR":
        raise DeployError(mask(f"Creating the web app failed: {mask(response.text, cfg.token)[:300]}", cfg.token))
    print(f"  Created web app {cfg.domain} ({code}).")


def configure_webapp(client: PAClient, venv_name: str) -> None:
    """Set the virtualenv, the source folder and Force HTTPS.

    The API page documents source_directory and virtualenv_path, but not the
    Web tab's "Working directory" field, so we do not send it. The app does
    not need it: settings.py and the WSGI file use absolute paths.
    """
    cfg = client.cfg
    venv_path = f"/home/{cfg.username}/.virtualenvs/{venv_name}"
    try:
        client.call(
            "PATCH",
            webapp_url(cfg),
            what="setting the virtualenv, source folder and Force HTTPS",
            ok=(200,),
            data={"virtualenv_path": venv_path, "source_directory": cfg.repo_dir, "force_https": "true"},
        )
    except DeployError as exc:
        raise DeployError(
            f"{exc} Make sure the virtualenv {venv_path} exists (guide step 4) and the repo is at {cfg.repo_dir}."
        ) from None
    print(f"  Virtualenv: {venv_path}")
    print(f"  Source code: {cfg.repo_dir}")
    print("  Force HTTPS: on")


def ensure_static_mapping(client: PAClient) -> None:
    """Make sure /static/ is served from backend/staticfiles by PythonAnywhere itself.

    Then static files do not use the free plan's only web worker.
    """
    cfg = client.cfg
    target = static_dir(cfg.repo_dir)
    mappings_url = webapp_url(cfg) + "static_files/"
    mappings = client.call("GET", mappings_url, what="listing static file mappings", ok=(200,)).json()
    for mapping in mappings:
        if mapping.get("url") != STATIC_URL:
            continue
        if mapping.get("path", "").rstrip("/") == target:
            print(f"  Static mapping {STATIC_URL} -> {target} exists.")
            return
        client.call(
            "PATCH",
            f"{mappings_url}{mapping['id']}/",
            what="fixing the /static/ mapping",
            ok=(200,),
            json={"path": target},
        )
        print(f"  Static mapping {STATIC_URL} now points to {target}.")
        return
    client.call(
        "POST", mappings_url, what="adding the /static/ mapping", ok=(200, 201), json={"url": STATIC_URL, "path": target}
    )
    print(f"  Added static mapping {STATIC_URL} -> {target}.")


def upload_wsgi_file(client: PAClient, template_file: Path) -> None:
    """Fill REPO_DIR into deploy/pythonanywhere_wsgi.py and upload it to /var/www."""
    cfg = client.cfg
    text = render_wsgi(template_file.read_text(encoding="utf-8"), cfg.repo_dir)
    target = wsgi_file_path(cfg.domain)
    client.call(
        "POST",
        files_url(cfg, target),
        what="uploading the WSGI file",
        ok=(200, 201),
        files={"content": ("wsgi.py", text.encode("utf-8"))},
    )
    print(f"  WSGI file written: {target}")


def run_setup(client: PAClient, python_version: str, venv_name: str, template_file: Path) -> None:
    print("Setting up the web app (Webapps API) ...")
    ensure_webapp(client, python_version)
    configure_webapp(client, venv_name)
    ensure_static_mapping(client)
    upload_wsgi_file(client, template_file)


def print_setup_plan(cfg: Config, python_version: str, venv_name: str) -> None:
    print("--setup would:")
    print(f"  create the web app {cfg.domain} with {python_version_code(python_version)} if it does not exist")
    print(f"  set virtualenv /home/{cfg.username}/.virtualenvs/{venv_name}, source code {cfg.repo_dir}, Force HTTPS on")
    print(f"  add the static mapping {STATIC_URL} -> {static_dir(cfg.repo_dir)} if it is missing")
    print(f"  write {wsgi_file_path(cfg.domain)} from deploy/pythonanywhere_wsgi.py")


def print_console_reminder() -> None:
    print()
    print("The API cannot run commands on a free account. These steps are always done by you,")
    print("in a PythonAnywhere Bash console (see docs/deploy-pythonanywhere.md):")
    print("  - git clone, mkvirtualenv, pip install -r requirements.txt, the server .env, migrate")
    print("  - later: git pull when backend code changed")
    print("  - about once a month: Web tab > 'Run until 1 month from today', or the site stops")


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------


def parse_args(argv=None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Deploy the built React app to PythonAnywhere and reload it.")
    parser.add_argument("--dry-run", action="store_true", help="only list what would happen; no build, no network")
    parser.add_argument("--skip-build", action="store_true", help="do not run npm run build; use frontend/dist as it is")
    parser.add_argument("--prune", action="store_true", help="delete old files in backend/staticfiles on the server")
    parser.add_argument("--no-check", action="store_true", help="do not check the site after the reload")
    parser.add_argument("--setup", action="store_true", help="first deploy: create and configure the web app too")
    parser.add_argument("--python", default=DEFAULT_PYTHON, help=f"Python version for --setup (default {DEFAULT_PYTHON})")
    parser.add_argument("--venv", default=DEFAULT_VENV, help=f"virtualenv name for --setup (default {DEFAULT_VENV})")
    parser.add_argument("--env-file", type=Path, default=DEFAULT_ENV_FILE, help="the .env file to read (default: repo root)")
    parser.add_argument("--dist", type=Path, default=DEFAULT_DIST_DIR, help="the built app folder (default frontend/dist)")
    return parser.parse_args(argv)


def print_dry_run(cfg: Config, args, files: list[str], remote_dir: str) -> None:
    print("DRY RUN: nothing is built, uploaded or reloaded.")
    print(f"User: {cfg.username}   API host: {cfg.host}   Site: https://{cfg.domain}")
    print(f"API token: {'set' if cfg.token else 'NOT SET (needed for a real run)'}")
    if args.setup:
        print_setup_plan(cfg, args.python, args.venv)
    if not args.skip_build:
        print("Would run: npm run build (in frontend/)")
    print(f"Would upload {len(files)} files from {args.dist} (as they are now):")
    for relative in files:
        print(f"  {remote_path(remote_dir, relative)}")
    if args.prune:
        print(f"Would delete files in {remote_dir} that are not in this list.")
    print(f"Would reload: POST {reload_url(cfg)}")
    if not args.no_check:
        print(f"Would check: https://{cfg.domain}/api/health/ and https://{cfg.domain}/")


def deploy(args, cfg: Config, session=None) -> int:
    """The real run. Returns an exit code; raises DeployError on a clear failure."""
    if not cfg.token:
        raise DeployError("PA_API_TOKEN is missing. Add it to the .env file (Account page > API token tab).")
    if not args.skip_build:
        run_build(FRONTEND_DIR)
    files = list_dist_files(args.dist)
    remote_dir = static_dir(cfg.repo_dir)

    client = PAClient(cfg, session=session)
    if args.setup:
        run_setup(client, args.python, args.venv, WSGI_TEMPLATE)

    print(f"Uploading {len(files)} files to {remote_dir} ...")
    upload_files(client, args.dist, files, remote_dir)
    if args.prune:
        print("Deleting old files ...")
        prune_files(client, files, remote_dir)
    print(f"Reloading {cfg.domain} ...")
    reload_webapp(client)

    if args.setup:
        print_console_reminder()
    if args.no_check:
        print(f"Done: https://{cfg.domain}")
        return EXIT_OK
    print("Checking the site ...")
    if check_site(client.session, cfg.domain):
        print(f"Done: https://{cfg.domain}")
        return EXIT_OK
    print("Some checks failed. Open the error log (Web tab > Log files) and see the guide's troubleshooting table.")
    return EXIT_CHECK_FAILED


def main(argv=None, session=None, environ_vars=None) -> int:
    args = parse_args(argv)
    cfg = None
    try:
        cfg = load_config(args.env_file, environ_vars if environ_vars is not None else os.environ)
        if args.dry_run:
            files = list_dist_files(args.dist)
            print_dry_run(cfg, args, files, static_dir(cfg.repo_dir))
            return EXIT_OK
        return deploy(args, cfg, session=session)
    except DeployError as exc:
        print(f"ERROR: {mask(exc, cfg.token if cfg else '')}", file=sys.stderr)
        return EXIT_ERROR


if __name__ == "__main__":
    sys.exit(main())
