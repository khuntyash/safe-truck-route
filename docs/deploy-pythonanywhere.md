# Deploy on PythonAnywhere (free)

This guide puts the app on a free PythonAnywhere account in about 20 minutes.
The site does not sleep, so there is no 60-second cold start like on Render's free tier.
You only have to click one button about **once a month** (step 11), or the site stops.

**In this guide, `YOURNAME` is your PythonAnywhere user name** (for example `khuntyash`).
Replace it everywhere you see it. The console commands use `$(whoami)`, which is your user name, so you can paste them as they are.

What runs where:

- **PythonAnywhere** runs Django (the API) and serves the built React app from `backend/staticfiles`.
- **Your computer** builds the React app and uploads it with `scripts/deploy_pythonanywhere.py`.
  We do not build on PythonAnywhere: Node.js plus `node_modules` would use most of the free 512 MB disk.
- The server only calls `api.tomtom.com` and `api.open-meteo.com`. Both are on PythonAnywhere's free allowlist
  (https://www.pythonanywhere.com/whitelist/). The browser loads map tiles from OpenFreeMap directly.
  With `WEATHER_SOURCE=browser` (step 5) the browser also downloads the weather from `api.open-meteo.com` itself.

Free plan limits that matter here: 1 web app at `YOURNAME.pythonanywhere.com`, 1 web worker (one request at a time),
512 MB disk, 2 consoles, no SSH, no scheduled tasks, and the web app expires after 1 month unless you extend it.

---

## 1. Create the free account (you do this)

1. Open https://www.pythonanywhere.com/pricing/ and sign up for the free **Beginner** plan (no card).
2. Choose your user name. Your site will be `https://YOURNAME.pythonanywhere.com`.
3. Confirm your email address.

If you picked the **EU** site (eu.pythonanywhere.com), your site is `https://YOURNAME.eu.pythonanywhere.com`.
Use that name in steps 5 and 6, and set `PA_HOST=eu.pythonanywhere.com` in step 7.

## 2. Create an API token

The local deploy script uses it to upload files and reload the site.

1. Open https://www.pythonanywhere.com/account/#api_token (Account page, **API token** tab).
2. Click **Create a new API token**. Keep the page open; you need the token in step 7.

Anyone with this token can control your account. Put it only in your local `.env` file (it is gitignored).
After the review you can revoke it on the same tab.

## 3. Make the repo reachable

**A. Public repo (recommended).** The repo must be public for the submission anyway.
On GitHub: repo **Settings > General > Danger Zone > Change repository visibility > Make public**.
Check first that no secret was ever committed: `.env` is gitignored, so it never was.

**B. Keep it private for now.** Use a read-only GitHub token:

1. GitHub > your photo > **Settings > Developer settings > Personal access tokens > Fine-grained tokens > Generate new token**.
2. Repository access: **Only select repositories** > `safe-truck-route`. Permissions: **Contents: Read-only**. Expiration: 90 days.
3. In step 4, run this line before `git clone`, so git saves the token on PythonAnywhere (in `~/.git-credentials`, never in the repo):
   ```bash
   git config --global credential.helper store
   ```
4. When `git clone` asks: **Username** = `khuntyash` (your GitHub name), **Password** = paste the GitHub token (nothing is shown while you paste).

Later, when the repo is public, you can run `rm ~/.git-credentials` and delete the GitHub token.

## 4. Bash console: get the code and install packages

PythonAnywhere > **Consoles** tab > **Bash**. Paste these lines one by one.

```bash
git clone https://github.com/khuntyash/safe-truck-route.git ~/safe-truck-route
```

Find the newest Python:

```bash
ls /usr/bin/python3.1*
```

If you see `/usr/bin/python3.13`, use it (the app is tested on 3.13):

```bash
mkvirtualenv --python=/usr/bin/python3.13 safe-truck-route-venv
```

If there is no 3.13, your account is on an old system image. Best fix: Account page > **System image** tab > choose the newest image, then open a new Bash console.
Or use the newest Python you see (3.12 or 3.11 also work with Django 5.2), and pick **the same version** in step 6.

The prompt now starts with `(safe-truck-route-venv)`. Install the packages (this takes a few minutes):

```bash
pip install --no-cache-dir -r ~/safe-truck-route/requirements.txt
```

In a new console later, turn the virtualenv on again with `workon safe-truck-route-venv`.

## 5. Bash console: create the server `.env`

Django reads `~/safe-truck-route/.env` by itself (`backend/config/settings.py`).

**5a.** Paste this line **alone** and press Enter. Then paste your TomTom key and press Enter. Nothing is shown while you paste (that is on purpose).

```bash
read -s -p "Paste your TomTom key, then press Enter: " TT; echo
```

**5b.** Now paste this whole block. It writes the file with a new random `SECRET_KEY`:

```bash
cat > ~/safe-truck-route/.env <<EOF
DEBUG=False
SECRET_KEY=$(python3 -c 'import secrets; print(secrets.token_urlsafe(50))')
ALLOWED_HOSTS=$(whoami).pythonanywhere.com
TOMTOM_API_KEY=$TT
ASSUMED_TARE_KG=15000
CACHE_DIR=/home/$(whoami)/strc-cache
FAKE_WEATHER=false
WEATHER_SOURCE=browser
EOF
unset TT
chmod 600 ~/safe-truck-route/.env
```

EU account: change the `ALLOWED_HOSTS` line to `ALLOWED_HOSTS=$(whoami).eu.pythonanywhere.com`.

Why `WEATHER_SOURCE=browser`: Open-Meteo's free limit is per IP address, and free PythonAnywhere accounts go out through a shared proxy. That IP is usually over Open-Meteo's daily limit already (it answers "Daily API request limit exceeded"). With `browser`, the server never calls Open-Meteo: it answers the page with the list of weather points and hours it needs, the visitor's browser downloads the forecast from Open-Meteo with its own IP, and the server then computes the risk, ranking and heatmap as usual. `auto` also works, but then each blocked period starts with one failed server call. See README, Decisions item 10.

**Server `.env` made before this setting existed:** add the line once, then Reload the web app:

```bash
echo "WEATHER_SOURCE=browser" >> ~/safe-truck-route/.env
```

Run it only once (check with `grep WEATHER_SOURCE ~/safe-truck-route/.env`). Without the line the server uses `auto`. Allowed values are `server`, `auto` and `browser`; any other value stops Django at start-up.

**5c.** Check the file without showing the key. The second command must print `1`:

```bash
grep -v TOMTOM ~/safe-truck-route/.env
grep -c "^TOMTOM_API_KEY=." ~/safe-truck-route/.env
```

If you prefer to edit the file by hand (Files tab), this one line prints a new random secret key:
`python3 -c "import secrets; print(secrets.token_urlsafe(50))"`

**5d.** Create the empty static folder and the SQLite file, then check the settings:

```bash
mkdir -p ~/safe-truck-route/backend/staticfiles
cd ~/safe-truck-route/backend
python manage.py migrate --no-input
python manage.py check --deploy
```

The empty folder stops a `No directory at: .../backend/staticfiles/` warning in the error log. Step 7 fills it.

The last line should say `System check identified no issues (4 silenced).`

Do **not** run `collectstatic` on the server. The deploy script in step 7 puts the files in place.

## 6. Web tab: create the web app

PythonAnywhere > **Web** tab.

1. Click **Add a new web app** > **Next** (it shows `YOURNAME.pythonanywhere.com`).
2. Choose **Manual configuration (including virtualenvs)**. Not "Django": that option is only for new projects.
3. Choose **Python 3.13** (the same version as the virtualenv in step 4) > **Next**.
4. Section **Code**:
   - **Source code**: click it, type `/home/YOURNAME/safe-truck-route`, click the check mark.
   - **Working directory**: the same, `/home/YOURNAME/safe-truck-route` (optional; the app uses absolute paths).
5. Section **Code** > **WSGI configuration file**: click the link (`/var/www/YOURNAME_pythonanywhere_com_wsgi.py`).
   The editor opens. Select all and delete. Paste the whole file [`deploy/pythonanywhere_wsgi.py`](../deploy/pythonanywhere_wsgi.py).
   In the line `REPO_DIR = "/home/YOUR_PA_USERNAME/safe-truck-route"`, change `YOUR_PA_USERNAME` to your user name.
   Click **Save**, then go back to the Web tab.
6. Section **Virtualenv**: click **Enter path to a virtualenv**, type `/home/YOURNAME/.virtualenvs/safe-truck-route-venv`, click the check mark.
7. Section **Static files**: in the empty row, click **Enter URL** and type `/static/` (check mark).
   Click **Enter path** and type `/home/YOURNAME/safe-truck-route/backend/staticfiles` (check mark).
   PythonAnywhere then serves the JS and CSS files itself, so they do not use the only web worker.
8. Section **Security**: switch **Force HTTPS** to **Enabled**.
9. Click the green **Reload YOURNAME.pythonanywhere.com** button at the top.

Now `https://YOURNAME.pythonanywhere.com/api/health/` should show `{"ok":true}`.
The home page shows "Frontend not built" until step 7.

**Shortcut instead of 6.4 to 6.8:** after step 7a below, run
`.venv/Scripts/python scripts/deploy_pythonanywhere.py --setup`.
It creates the web app if it is missing (Python 3.13), sets the source folder, the virtualenv, Force HTTPS and
the `/static/` mapping, and writes the WSGI file for you. Use `--python 3.12` if you used 3.12 in step 4.
If any step fails, do it by hand as above. Steps 4 and 5 are always done in the console:
a free account cannot run console commands through the API.

## 7. Upload the frontend (on your computer)

**7a.** Add these lines to the `.env` file in the repo root on **your computer** (the file is gitignored):

```
PA_USERNAME=YOURNAME
PA_API_TOKEN=paste-the-token-from-step-2
PA_HOST=www.pythonanywhere.com
```

**7b.** In Git Bash, in the repo root:

```bash
.venv/Scripts/python scripts/deploy_pythonanywhere.py --dry-run
.venv/Scripts/python scripts/deploy_pythonanywhere.py
```

The first command only lists what it would do (no network). The second one:

1. runs `npm run build` in `frontend/`,
2. uploads every file of `frontend/dist` to `/home/YOURNAME/safe-truck-route/backend/staticfiles/` (`index.html` last),
3. reloads the web app,
4. checks `/api/health/`, the home page and one JS file.

It ends with `Done: https://YOURNAME.pythonanywhere.com`. It never prints the token.

Options: `--skip-build` (use `frontend/dist` as it is), `--prune` (also delete old JS and CSS files on the server),
`--no-check`, `--setup` (see step 6). Why only `backend/staticfiles`: it is `STATIC_ROOT`; `collectstatic` would only
copy `frontend/dist` into it, and with `DEBUG=False` the page and its files are read from there.

## 8. Test

1. https://YOURNAME.pythonanywhere.com/api/health/ shows `{"ok":true}`.
2. https://YOURNAME.pythonanywhere.com/ shows the map and the trip form.
3. Make one plan in the page, for example Dallas, TX to Denver, CO. The first plan takes about 8 to 20 s (real TomTom and Open-Meteo calls). With `WEATHER_SOURCE=browser` the page shows "Downloading the weather forecast in your browser..." for a moment, and under the result a small grey note says the browser downloaded the weather. The routes come from the cache on the next plans; the browser's weather is not cached on the server, so it is downloaded again for each plan.
4. Or from your computer:
   ```bash
   .venv/Scripts/python scripts/try_plan.py --base-url https://YOURNAME.pythonanywhere.com
   ```
   With `WEATHER_SOURCE=browser` it prints "Weather: fetched by this script (server asked for it)": the script does the browser's job.
   Run it once before a demo to warm the route cache.

## 9. Update later

**Only frontend code changed:** on your computer, run

```bash
.venv/Scripts/python scripts/deploy_pythonanywhere.py
```

**Backend code changed:** push to GitHub first. Then, in a PythonAnywhere Bash console:

```bash
cd ~/safe-truck-route && git pull
```

If `requirements.txt` changed too:

```bash
workon safe-truck-route-venv && pip install --no-cache-dir -r ~/safe-truck-route/requirements.txt
```

Then run the deploy script on your computer as above (it also reloads the web app).
Or click the green **Reload** button on the Web tab if the frontend did not change.

Add `--prune` sometimes, so old JS files do not fill the disk.

## 10. Logs

Web tab > section **Log files**:

- **Error log**: Python errors and the app's own log lines (for example "TomTom routing failed with HTTP 403").
- **Server log**: start-up messages and timeouts.
- **Access log**: every request.

In a Bash console (the newest lines are at the end):

```bash
tail -n 50 /var/log/$(whoami).pythonanywhere.com.error.log
tail -n 50 /var/log/$(whoami).pythonanywhere.com.server.log
```

## 11. Keep the site running (expiry)

A free web app stops after **1 month** unless you extend it. Nothing is deleted when it stops; it only stops answering.

- Web tab, near the top: it shows the date when the site will be disabled, and a button **Run until 1 month from today**
  (the exact text may differ a little). Click it.
- Click it on the day you submit, and again about every 3 weeks while the reviewers may look at the app.
  Put a reminder in your calendar.
- PythonAnywhere also sends a reminder email before the date. Its link extends the site too.
- If it already stopped: log in, open the Web tab and click the same button. Then reload.

There is no API for this button and new free accounts have no scheduled tasks, so it cannot be automated.

## 12. Troubleshooting

| What you see | Cause | Fix |
|---|---|---|
| `Bad Request (400)`; error log says `DisallowedHost` | `ALLOWED_HOSTS` in the server `.env` does not match the site name | Set `ALLOWED_HOSTS=YOURNAME.pythonanywhere.com` (EU: `YOURNAME.eu.pythonanywhere.com`) in `~/safe-truck-route/.env`, then Reload |
| PythonAnywhere's "Something went wrong" page; error log says `SECRET_KEY must be set` | The server `.env` is missing or in another folder | `ls -la ~/safe-truck-route/.env`; if it is missing, do step 5 again, then Reload |
| Error log: `No module named 'django'` | Virtualenv not set, or a different Python version than the web app | Web tab > Virtualenv = `/home/YOURNAME/.virtualenvs/safe-truck-route-venv`; Python version on the Web tab = the one from step 4 |
| Error log: `No module named 'config'` or `Edit the WSGI file` | `REPO_DIR` in the WSGI file is wrong | Fix the `REPO_DIR` line (step 6.5), Save, Reload |
| Home page says "Frontend not built" (HTTP 503) | No `index.html` in `backend/staticfiles` | Run the deploy script (step 7) |
| Error log: `UserWarning: No directory at: .../backend/staticfiles/` | The folder does not exist yet (before step 7) | Harmless. Run `mkdir -p ~/safe-truck-route/backend/staticfiles`, or just do step 7 |
| Page is white; JS files give 404 | The `/static/` mapping points to the wrong folder | Web tab > Static files: path must be `/home/YOURNAME/safe-truck-route/backend/staticfiles`; Reload. Test: `https://YOURNAME.pythonanywhere.com/static/favicon.svg` |
| Plans fail with "TomTom request failed (timeout or network error)" or a weather network error | The free proxy blocked a host (`ProxyError ... Tunnel connection failed: 403 Forbidden`) or a network problem | Test in a Bash console: `curl -sS -o /dev/null -w "%{http_code}\n" "https://api.open-meteo.com/v1/forecast?latitude=40&longitude=-100&hourly=wind_speed_10m"` must print `200`. A 403 tunnel error means the host is not on the allowlist (check https://www.pythonanywhere.com/whitelist/) |
| Error log: `TomTom routing failed with HTTP 403` (or 401); the page says routing is unavailable | The TomTom key in the server `.env` is wrong | Do step 5a and 5b again with the right key (it makes a new `SECRET_KEY`, which is fine), then Reload |
| "Weather service is busy. Try again in N s" | Open-Meteo's free limit is per IP, and free PythonAnywhere accounts go out through a shared proxy, whose IP is usually over the daily limit | Set `WEATHER_SOURCE=browser` in the server `.env` (step 5, the `echo` line), then Reload. The browser then downloads the weather with the visitor's own IP |
| "Could not download the weather forecast." / "The weather service limit is used up for your network too." | The browser fallback ran, but Open-Meteo refused the visitor's own network too | Try again later (a countdown is shown for the per-minute limit), or from another network |
| The first plan is slow (8 to 20 s) and other requests wait | Real API calls, and the free plan has only 1 web worker (one request at a time) | Normal. Repeated plans come from the cache (about 1 s). Static files do not wait, because PythonAnywhere serves them |
| Reload says the app was slow to start | Start-up took longer than 20 s, usually because of an error | Read the error log and the server log |
| `Disk quota exceeded` (or error -122) | The 512 MB disk is full | Files tab shows the usage. Run `rm -rf ~/.cache/pip ~/strc-cache`, and deploy with `--prune` |
| Site is "disabled" or does not answer at all | The free web app expired | Step 11: click **Run until 1 month from today**, then Reload |
| Deploy script: "did not accept the API token (HTTP 401)" | Wrong or revoked token | Make a new token (step 2) and update `PA_API_TOKEN` in your local `.env` |
| Deploy script: "Not found (HTTP 404)" | Wrong `PA_USERNAME`, wrong `PA_HOST` (EU account?), or no web app yet | Check the `.env` values; do step 6 first |
| Deploy script: "Could not reach www.pythonanywhere.com" | No internet, or a firewall | Check your connection and try again |

## Notes

- **Settings are not changed for PythonAnywhere.** `NUM_PROXIES = 1` (used by the per-IP throttle) fits:
  PythonAnywhere's load balancer adds the real client IP as the last `X-Forwarded-For` item, and DRF uses the last item.
  HTTPS redirects come from the **Force HTTPS** switch, not from Django. The `requests` library uses PythonAnywhere's proxy settings by itself.
- **The cache folder** (`CACHE_DIR=/home/YOURNAME/strc-cache`) is not emptied by restarts, unlike `/tmp` on Render.
  Django's file cache deletes old entries itself (at most 20,000 files). You can delete the folder at any time.
- **Render stays as a backup.** `render.yaml` and `build.sh` need no changes for PythonAnywhere; see README section 11.
  Both hosts can run at the same time.
- **Secrets:** the TomTom key lives only in the server `.env` (mode 600) and your local `.env`.
  The PythonAnywhere API token lives only in your local `.env`. Neither is in the repo.
