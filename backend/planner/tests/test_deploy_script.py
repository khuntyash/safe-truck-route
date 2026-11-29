"""Tests for scripts/deploy_pythonanywhere.py (the local PythonAnywhere deploy script).

The script is not a Python package, so we load it from its file with importlib.
No test touches the network: a FakeSession answers every HTTP call.
"""

import importlib.util
import sys
from pathlib import Path

import pytest
import requests

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT = REPO_ROOT / "scripts" / "deploy_pythonanywhere.py"
TOKEN = "tok-SECRET-1234567890"


def load_script():
    spec = importlib.util.spec_from_file_location("deploy_pythonanywhere", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses look the module up here
    spec.loader.exec_module(module)
    return module


deploy = load_script()


class FakeResponse:
    def __init__(self, status_code=200, json_data=None, text=None, headers=None):
        self.status_code = status_code
        self._json = json_data
        if text is None:
            text = "" if json_data is None else str(json_data)
        self.text = text
        self.headers = headers or {}

    def json(self):
        if self._json is None:
            raise ValueError("not JSON")
        return self._json


class FakeSession:
    """Records every call. `routes` maps (METHOD, url-suffix) to a response or a list of responses."""

    def __init__(self, routes=None, default=None):
        self.routes = routes or {}
        self.default = default
        self.calls = []

    def request(self, method, url, **kwargs):
        self.calls.append({"method": method, "url": url, **kwargs})
        for (route_method, suffix), answer in self.routes.items():
            if route_method == method and url.endswith(suffix):
                if isinstance(answer, list):
                    return answer.pop(0)
                return answer
        if self.default is not None:
            return self.default
        raise AssertionError(f"unexpected call {method} {url}")


class NoNetworkSession:
    def request(self, *args, **kwargs):
        raise AssertionError("no HTTP call is allowed here")


def make_cfg(token=TOKEN, host="www.pythonanywhere.com"):
    return deploy.Config(
        username="demo",
        token=token,
        host=host,
        repo_dir="/home/demo/safe-truck-route",
        domain=deploy.site_domain("demo", host),
    )


@pytest.fixture
def dist(tmp_path):
    """A fake frontend/dist folder."""
    folder = tmp_path / "dist"
    (folder / "assets" / "sub").mkdir(parents=True)
    (folder / "index.html").write_text('<div id="root"></div><script src="/static/assets/index-abc12345.js"></script>')
    (folder / "favicon.svg").write_text("<svg/>")
    (folder / "assets" / "index-abc12345.js").write_text("console.log(1)")
    (folder / "assets" / "sub" / "x-12345678.css").write_text("a{}")
    return folder


def site_routes():
    """Answers for a healthy deployed site."""
    return {
        ("GET", "pythonanywhere.com/api/health/"): FakeResponse(200, {"ok": True}),
        ("GET", "demo.pythonanywhere.com/"): FakeResponse(
            200, text='<div id="root"></div><script src="/static/assets/index-abc12345.js"></script>'
        ),
        ("GET", "/static/assets/index-abc12345.js"): FakeResponse(200, text="js"),
    }


# --- pure helpers --------------------------------------------------------------


def test_list_dist_files_uses_forward_slashes_and_puts_index_last(dist):
    files = deploy.list_dist_files(dist)
    assert files == ["assets/index-abc12345.js", "assets/sub/x-12345678.css", "favicon.svg", "index.html"]


def test_list_dist_files_without_index_html_is_a_clear_error(tmp_path):
    with pytest.raises(deploy.DeployError, match="no index.html"):
        deploy.list_dist_files(tmp_path)


def test_remote_path_turns_windows_backslashes_into_slashes():
    base = "/home/demo/safe-truck-route/backend/staticfiles/"
    assert deploy.remote_path(base, "assets\\sub\\x.css") == base + "assets/sub/x.css"
    assert deploy.remote_path(base.rstrip("/"), "/index.html") == base + "index.html"


def test_static_dir_and_wsgi_file_path():
    assert deploy.static_dir("/home/demo/safe-truck-route/") == "/home/demo/safe-truck-route/backend/staticfiles"
    assert deploy.wsgi_file_path("demo.pythonanywhere.com") == "/var/www/demo_pythonanywhere_com_wsgi.py"


def test_site_domain_for_us_and_eu_accounts():
    assert deploy.site_domain("Demo", "www.pythonanywhere.com") == "demo.pythonanywhere.com"
    assert deploy.site_domain("demo", "eu.pythonanywhere.com") == "demo.eu.pythonanywhere.com"


def test_python_version_code():
    assert deploy.python_version_code("3.13") == "python313"
    assert deploy.python_version_code("3.9") == "python39"
    with pytest.raises(deploy.DeployError):
        deploy.python_version_code("python3.13")


def test_files_url_encodes_odd_characters():
    url = deploy.files_url(make_cfg(), "/home/demo/my app/index.html")
    assert url == "https://www.pythonanywhere.com/api/v0/user/demo/files/path/home/demo/my%20app/index.html"


def test_reload_url():
    assert deploy.reload_url(make_cfg()) == (
        "https://www.pythonanywhere.com/api/v0/user/demo/webapps/demo.pythonanywhere.com/reload/"
    )
    assert deploy.reload_url(make_cfg(host="eu.pythonanywhere.com")) == (
        "https://eu.pythonanywhere.com/api/v0/user/demo/webapps/demo.eu.pythonanywhere.com/reload/"
    )


def test_select_stale_keeps_new_files_and_skips_folders():
    base = "/home/demo/safe-truck-route/backend/staticfiles/"
    server = [base + "assets/", base + "assets/old-11111111.js", base + "assets/new-22222222.js", base + "index.html"]
    keep = {base + "assets/new-22222222.js", base + "index.html"}
    assert deploy.select_stale(server, keep, base) == [base + "assets/old-11111111.js"]


@pytest.mark.parametrize(
    "outside",
    [
        "/home/demo/safe-truck-route/backend/settings.py",
        "/home/demo/safe-truck-route/backend/staticfiles/../db.sqlite3",
        "/home/demo/safe-truck-route/backend/staticfiles-old/x.js",
        "/home/demo/",
    ],
)
def test_select_stale_stops_on_paths_outside_staticfiles(outside):
    base = "/home/demo/safe-truck-route/backend/staticfiles"
    server = [base + "/", base + "/assets/old-11111111.js", outside]
    with pytest.raises(deploy.DeployError, match="Nothing was deleted"):
        deploy.select_stale(server, set(), base)


def test_mask_hides_the_token():
    assert deploy.mask(f"bad token {TOKEN}!", TOKEN) == "bad token ***!"
    assert deploy.mask("nothing to hide", "") == "nothing to hide"


def test_render_wsgi_fills_repo_dir_and_is_valid_python():
    template = (REPO_ROOT / "deploy" / "pythonanywhere_wsgi.py").read_text(encoding="utf-8")
    assert 'REPO_DIR = "/home/YOUR_PA_USERNAME/safe-truck-route"' in template
    text = deploy.render_wsgi(template, "/home/demo/safe-truck-route")
    assert 'REPO_DIR = "/home/demo/safe-truck-route"' in text
    assert 'os.environ["DJANGO_SETTINGS_MODULE"] = "config.settings"' in text
    compile(text, "wsgi.py", "exec")  # raises SyntaxError if the result is broken
    with pytest.raises(deploy.DeployError):
        deploy.render_wsgi("no repo line here", "/home/demo/x")


# --- settings from .env ---------------------------------------------------------


def test_load_config_reads_env_file_and_real_env_wins(tmp_path):
    env_file = tmp_path / ".env"
    env_file.write_text(f"PA_USERNAME=fromfile\nPA_API_TOKEN={TOKEN}\nTOMTOM_API_KEY=other-secret\n")
    cfg = deploy.load_config(env_file, {"PA_USERNAME": "demo"})
    assert cfg.username == "demo"
    assert cfg.token == TOKEN
    assert cfg.host == "www.pythonanywhere.com"
    assert cfg.repo_dir == "/home/demo/safe-truck-route"
    assert cfg.domain == "demo.pythonanywhere.com"


def test_load_config_does_not_change_os_environ(tmp_path, monkeypatch):
    monkeypatch.delenv("PA_TEST_ONLY_VALUE", raising=False)
    env_file = tmp_path / ".env"
    env_file.write_text("PA_USERNAME=demo\nPA_TEST_ONLY_VALUE=1\n")
    deploy.load_config(env_file, {})
    import os

    assert "PA_TEST_ONLY_VALUE" not in os.environ


def test_load_config_eu_host_and_custom_repo_dir(tmp_path):
    cfg = deploy.load_config(
        tmp_path / "missing.env",
        {"PA_USERNAME": "demo", "PA_HOST": "https://eu.pythonanywhere.com/", "PA_REPO_DIR": "/home/demo/app/"},
    )
    assert cfg.host == "eu.pythonanywhere.com"
    assert cfg.domain == "demo.eu.pythonanywhere.com"
    assert cfg.repo_dir == "/home/demo/app"


@pytest.mark.parametrize(
    "values, message",
    [
        ({}, "PA_USERNAME is missing"),
        ({"PA_USERNAME": "demo", "PA_HOST": "example.com"}, "PA_HOST must be"),
        ({"PA_USERNAME": "de/mo"}, "cannot have"),
        ({"PA_USERNAME": "demo", "PA_REPO_DIR": "safe-truck-route"}, "absolute path"),
    ],
)
def test_load_config_errors(tmp_path, values, message):
    with pytest.raises(deploy.DeployError, match=message):
        deploy.load_config(tmp_path / "missing.env", values)


# --- API client -----------------------------------------------------------------


def test_401_gives_a_clear_error_without_the_token():
    session = FakeSession(default=FakeResponse(401, text=f'{{"detail": "Invalid token {TOKEN}"}}'))
    client = deploy.PAClient(make_cfg(), session=session, sleep=lambda s: None)
    with pytest.raises(deploy.DeployError) as info:
        client.call("POST", deploy.reload_url(make_cfg()), what="reloading the web app")
    message = str(info.value)
    assert "did not accept the API token" in message
    assert TOKEN not in message


def test_other_errors_show_the_body_masked():
    session = FakeSession(default=FakeResponse(500, text=f"boom {TOKEN}"))
    client = deploy.PAClient(make_cfg(), session=session, sleep=lambda s: None)
    with pytest.raises(deploy.DeployError) as info:
        client.call("GET", "https://www.pythonanywhere.com/x", what="testing")
    assert "HTTP 500" in str(info.value)
    assert TOKEN not in str(info.value)


def test_token_across_the_cut_point_is_still_masked():
    body = "x" * 290 + TOKEN + " end"  # the token starts before character 300 and ends after it
    session = FakeSession(default=FakeResponse(500, text=body))
    client = deploy.PAClient(make_cfg(), session=session, sleep=lambda s: None)
    with pytest.raises(deploy.DeployError) as info:
        client.call("GET", "https://www.pythonanywhere.com/x", what="testing")
    assert TOKEN[:8] not in str(info.value)


def test_network_error_with_token_across_the_cut_point_is_masked():
    class BrokenSession:
        def request(self, *args, **kwargs):
            raise requests.ConnectionError("y" * 195 + TOKEN)

    client = deploy.PAClient(make_cfg(), session=BrokenSession(), sleep=lambda s: None)
    with pytest.raises(deploy.DeployError) as info:
        client.call("GET", "https://www.pythonanywhere.com/x", what="testing")
    assert TOKEN[:5] not in str(info.value)


def test_404_mentions_username_and_host():
    session = FakeSession(default=FakeResponse(404, text="Not found"))
    client = deploy.PAClient(make_cfg(), session=session, sleep=lambda s: None)
    with pytest.raises(deploy.DeployError, match="PA_USERNAME.*PA_HOST"):
        client.call("GET", "https://www.pythonanywhere.com/x", what="testing")


def test_network_error_is_clear_and_masked():
    class BrokenSession:
        def request(self, *args, **kwargs):
            raise requests.ConnectionError(f"proxy said no, token {TOKEN}")

    client = deploy.PAClient(make_cfg(), session=BrokenSession(), sleep=lambda s: None)
    with pytest.raises(deploy.DeployError) as info:
        client.call("GET", "https://www.pythonanywhere.com/x", what="testing")
    assert "Could not reach www.pythonanywhere.com" in str(info.value)
    assert TOKEN not in str(info.value)


def test_429_waits_and_tries_again():
    session = FakeSession(default=None, routes={("GET", "/x"): [FakeResponse(429), FakeResponse(200, {"a": 1})]})
    waits = []
    client = deploy.PAClient(make_cfg(), session=session, sleep=waits.append)
    response = client.call("GET", "https://www.pythonanywhere.com/x", what="testing")
    assert response.status_code == 200
    assert waits == [deploy.RETRY_WAIT_S]
    assert len(session.calls) == 2


def test_client_sends_the_token_header_with_the_word_token():
    session = FakeSession(default=FakeResponse(200, {}))
    deploy.PAClient(make_cfg(), session=session).call("GET", "https://www.pythonanywhere.com/x", what="testing")
    assert session.calls[0]["headers"]["Authorization"] == f"Token {TOKEN}"
    assert session.calls[0]["timeout"] == deploy.API_TIMEOUT_S


def test_reload_slow_startup_is_only_a_warning(capsys):
    session = FakeSession(default=FakeResponse(409, {"error": "slow_startup_error"}))
    deploy.reload_webapp(deploy.PAClient(make_cfg(), session=session))
    assert "slow to start" in capsys.readouterr().out
    assert session.calls[0]["method"] == "POST"
    assert session.calls[0]["url"] == deploy.reload_url(make_cfg())


def test_reload_other_409_is_an_error():
    session = FakeSession(default=FakeResponse(409, {"error": "cname_error"}))
    with pytest.raises(deploy.DeployError, match="cname_error"):
        deploy.reload_webapp(deploy.PAClient(make_cfg(), session=session))


# --- main ---------------------------------------------------------------------


def run_main(argv, session, capsys, username="demo", token=TOKEN):
    env = {"PA_USERNAME": username, "PA_API_TOKEN": token}
    code = deploy.main(argv, session=session, environ_vars=env)
    out = capsys.readouterr()
    return code, out.out, out.err


def test_dry_run_makes_no_http_calls_and_hides_the_token(dist, tmp_path, monkeypatch, capsys):
    def no_session(*args, **kwargs):
        raise AssertionError("dry run must not create an HTTP session")

    monkeypatch.setattr(deploy.requests, "Session", no_session)
    monkeypatch.setattr(deploy, "run_build", lambda folder: pytest.fail("dry run must not build"))
    argv = ["--dry-run", "--setup", "--prune", "--dist", str(dist), "--env-file", str(tmp_path / "none.env")]
    code, out, err = run_main(argv, NoNetworkSession(), capsys)
    assert code == deploy.EXIT_OK
    assert "/home/demo/safe-truck-route/backend/staticfiles/assets/index-abc12345.js" in out
    assert "/home/demo/safe-truck-route/backend/staticfiles/index.html" in out
    assert "webapps/demo.pythonanywhere.com/reload/" in out
    assert "API token: set" in out
    assert TOKEN not in out + err


def test_dry_run_works_without_a_token(dist, tmp_path, capsys):
    argv = ["--dry-run", "--skip-build", "--dist", str(dist), "--env-file", str(tmp_path / "none.env")]
    code, out, _ = run_main(argv, NoNetworkSession(), capsys, token="")
    assert code == deploy.EXIT_OK
    assert "NOT SET" in out


def test_real_run_without_token_is_a_clear_error(dist, tmp_path, capsys):
    argv = ["--skip-build", "--dist", str(dist), "--env-file", str(tmp_path / "none.env")]
    code, _, err = run_main(argv, NoNetworkSession(), capsys, token="")
    assert code == deploy.EXIT_ERROR
    assert "PA_API_TOKEN is missing" in err


def test_full_deploy_uploads_reloads_and_checks(dist, tmp_path, capsys):
    routes = {("POST", "/reload/"): FakeResponse(200, {"status": "OK"})}
    routes.update(site_routes())
    routes[("POST", ".js")] = FakeResponse(201)
    routes[("POST", ".css")] = FakeResponse(201)
    routes[("POST", ".svg")] = FakeResponse(201)
    routes[("POST", "index.html")] = FakeResponse(200)
    session = FakeSession(routes)
    argv = ["--skip-build", "--dist", str(dist), "--env-file", str(tmp_path / "none.env")]
    code, out, err = run_main(argv, session, capsys)
    assert code == deploy.EXIT_OK, err

    uploads = [c for c in session.calls if c["method"] == "POST" and "/files/path/" in c["url"]]
    assert len(uploads) == 4
    assert uploads[-1]["url"].endswith("/files/path/home/demo/safe-truck-route/backend/staticfiles/index.html")
    assert "content" in uploads[0]["files"]

    reload_index = next(i for i, c in enumerate(session.calls) if c["url"].endswith("/reload/"))
    assert reload_index == 4  # right after the 4 uploads

    site_calls = [c for c in session.calls if c["url"].startswith("https://demo.pythonanywhere.com/")]
    assert len(site_calls) == 3  # health, home page, one JS file
    for call in site_calls:
        assert "Authorization" not in call["headers"]  # never send the token to the site
    assert TOKEN not in out + err


def test_failed_site_check_gives_exit_code_2(dist, tmp_path, capsys):
    routes = {
        ("POST", "/reload/"): FakeResponse(200, {"status": "OK"}),
        ("GET", "/api/health/"): FakeResponse(200, {"ok": True}),
        ("GET", "demo.pythonanywhere.com/"): FakeResponse(503, text="Frontend not built. Run ..."),
    }
    session = FakeSession(routes, default=FakeResponse(201))
    argv = ["--skip-build", "--dist", str(dist), "--env-file", str(tmp_path / "none.env")]
    code, out, _ = run_main(argv, session, capsys)
    assert code == deploy.EXIT_CHECK_FAILED
    assert "index.html is missing" in out


def test_prune_never_deletes_outside_staticfiles(dist, tmp_path, capsys):
    base = "/home/demo/safe-truck-route/backend/staticfiles/"
    tree = [base + "assets/old-99999999.js", "/home/demo/safe-truck-route/backend/settings.py"]
    routes = {
        ("GET", "/files/tree/"): FakeResponse(200, tree),
        ("POST", "/reload/"): FakeResponse(200, {"status": "OK"}),
    }
    session = FakeSession(routes, default=FakeResponse(201))
    argv = ["--skip-build", "--prune", "--no-check", "--dist", str(dist), "--env-file", str(tmp_path / "none.env")]
    code, _, err = run_main(argv, session, capsys)
    assert code == deploy.EXIT_ERROR
    assert "Nothing was deleted" in err
    assert [c for c in session.calls if c["method"] == "DELETE"] == []


def test_prune_deletes_only_files_not_in_the_build(dist, tmp_path, capsys):
    base = "/home/demo/safe-truck-route/backend/staticfiles/"
    tree = [base + "assets/", base + "assets/index-abc12345.js", base + "assets/old-99999999.js", base + "index.html"]
    routes = {
        ("GET", "/files/tree/"): FakeResponse(200, tree),
        ("DELETE", "old-99999999.js"): FakeResponse(204),
        ("POST", "/reload/"): FakeResponse(200, {"status": "OK"}),
    }
    session = FakeSession(routes, default=FakeResponse(201))
    argv = ["--skip-build", "--prune", "--no-check", "--dist", str(dist), "--env-file", str(tmp_path / "none.env")]
    code, _, err = run_main(argv, session, capsys)
    assert code == deploy.EXIT_OK, err
    deletes = [c["url"] for c in session.calls if c["method"] == "DELETE"]
    assert deletes == [deploy.files_url(make_cfg(), base + "assets/old-99999999.js")]
    tree_call = next(c for c in session.calls if c["url"].endswith("/files/tree/"))
    assert tree_call["params"] == {"path": base}


def test_main_prints_masked_401_error(dist, tmp_path, capsys):
    session = FakeSession(default=FakeResponse(401, text=f"token {TOKEN} is invalid"))
    argv = ["--skip-build", "--dist", str(dist), "--env-file", str(tmp_path / "none.env")]
    code, out, err = run_main(argv, session, capsys)
    assert code == deploy.EXIT_ERROR
    assert "did not accept the API token" in err
    assert TOKEN not in out + err


def test_setup_creates_webapp_mapping_and_wsgi_file(dist, tmp_path, capsys):
    routes = {
        ("GET", "/api/v0/user/demo/webapps/"): FakeResponse(200, []),
        ("POST", "/api/v0/user/demo/webapps/"): FakeResponse(201, {"status": "OK"}),
        ("PATCH", "/webapps/demo.pythonanywhere.com/"): FakeResponse(200, {}),
        ("GET", "/static_files/"): FakeResponse(200, []),
        ("POST", "/static_files/"): FakeResponse(201, {"id": 1}),
        ("POST", "/reload/"): FakeResponse(200, {"status": "OK"}),
    }
    session = FakeSession(routes, default=FakeResponse(201))
    argv = ["--setup", "--skip-build", "--no-check", "--dist", str(dist), "--env-file", str(tmp_path / "none.env")]
    code, out, err = run_main(argv, session, capsys)
    assert code == deploy.EXIT_OK, err

    create = next(c for c in session.calls if c["method"] == "POST" and c["url"].endswith("/user/demo/webapps/"))
    assert create["data"] == {"domain_name": "demo.pythonanywhere.com", "python_version": "python313"}
    patch = next(c for c in session.calls if c["method"] == "PATCH")
    assert patch["data"]["virtualenv_path"] == "/home/demo/.virtualenvs/safe-truck-route-venv"
    assert patch["data"]["source_directory"] == "/home/demo/safe-truck-route"
    assert patch["data"]["force_https"] == "true"
    mapping = next(c for c in session.calls if c["method"] == "POST" and c["url"].endswith("/static_files/"))
    assert mapping["json"] == {"url": "/static/", "path": "/home/demo/safe-truck-route/backend/staticfiles"}
    wsgi = next(c for c in session.calls if c["url"].endswith("/var/www/demo_pythonanywhere_com_wsgi.py"))
    wsgi_text = wsgi["files"]["content"][1].decode("utf-8")
    assert 'REPO_DIR = "/home/demo/safe-truck-route"' in wsgi_text
    assert TOKEN not in wsgi_text
    assert "git clone" in out  # the console steps are listed


def test_setup_keeps_an_existing_correct_mapping(capsys):
    target = "/home/demo/safe-truck-route/backend/staticfiles"
    session = FakeSession({("GET", "/static_files/"): FakeResponse(200, [{"id": 7, "url": "/static/", "path": target}])})
    deploy.ensure_static_mapping(deploy.PAClient(make_cfg(), session=session))
    assert len(session.calls) == 1
    assert "exists" in capsys.readouterr().out


def test_setup_fixes_a_mapping_with_the_wrong_path():
    session = FakeSession(
        {
            ("GET", "/static_files/"): FakeResponse(200, [{"id": 7, "url": "/static/", "path": "/home/demo/old"}]),
            ("PATCH", "/static_files/7/"): FakeResponse(200, {}),
        }
    )
    deploy.ensure_static_mapping(deploy.PAClient(make_cfg(), session=session))
    assert session.calls[1]["json"] == {"path": "/home/demo/safe-truck-route/backend/staticfiles"}


@pytest.mark.parametrize("answer", ["3.13", "python313"])
def test_setup_existing_webapp_with_the_same_python_prints_no_note(answer, capsys):
    listing = [{"domain_name": "demo.pythonanywhere.com", "python_version": answer}]
    session = FakeSession({("GET", "/api/v0/user/demo/webapps/"): FakeResponse(200, listing)})
    deploy.ensure_webapp(deploy.PAClient(make_cfg(), session=session), "3.13")
    out = capsys.readouterr().out
    assert "exists" in out
    assert "Note:" not in out
    assert len(session.calls) == 1  # no create call


def test_setup_existing_webapp_with_another_python_prints_a_note(capsys):
    listing = [{"domain_name": "demo.pythonanywhere.com", "python_version": "3.10"}]
    session = FakeSession({("GET", "/api/v0/user/demo/webapps/"): FakeResponse(200, listing)})
    deploy.ensure_webapp(deploy.PAClient(make_cfg(), session=session), "3.13")
    assert "Note: it uses Python 3.10, not 3.13" in capsys.readouterr().out


def test_setup_finds_the_webapp_in_the_list_and_never_gets_a_missing_one(capsys):
    """Real PythonAnywhere answers GET webapps/<missing domain>/ with 403, so we only read the list."""
    session = FakeSession(
        {
            ("GET", "/api/v0/user/demo/webapps/"): FakeResponse(200, [{"domain_name": "other.pythonanywhere.com"}]),
            ("POST", "/api/v0/user/demo/webapps/"): FakeResponse(201, {"status": "OK"}),
        }
    )
    deploy.ensure_webapp(deploy.PAClient(make_cfg(), session=session), "3.13")
    assert [c["method"] for c in session.calls] == ["GET", "POST"]
    assert not any(c["url"].endswith("/webapps/demo.pythonanywhere.com/") for c in session.calls)
    assert "Created web app demo.pythonanywhere.com" in capsys.readouterr().out
