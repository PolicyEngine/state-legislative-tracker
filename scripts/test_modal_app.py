"""The site's server serves the built site's files, and only those."""

import ast
import os
from pathlib import Path

import pytest

MODAL_APP = Path(__file__).resolve().parents[1] / "modal_app.py"


def _helper(name):
    """A function of modal_app, without importing modal, which the tests don't install."""
    tree = ast.parse(MODAL_APP.read_text())
    helper = next(
        node
        for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name == name
    )
    namespace = {}
    exec(compile(ast.Module([helper], []), str(MODAL_APP), "exec"), namespace)
    return namespace[name]


@pytest.fixture(scope="module")
def is_site_file():
    return _helper("is_site_file")


@pytest.fixture
def site(tmp_path):
    """A built site, next to a file and a folder that are not part of it."""
    dist = tmp_path / "dist"
    (dist / "GA" / "ga-sb168").mkdir(parents=True)
    (dist / "index.html").write_text("home")
    (dist / "GA" / "ga-sb168" / "index.html").write_text("bill")
    (tmp_path / "outside.txt").write_text("outside")
    (tmp_path / "dist-old").mkdir()
    (tmp_path / "dist-old" / "index.html").write_text("old")
    return dist


@pytest.mark.parametrize(
    "path", ["index.html", "GA/ga-sb168/index.html", "GA/../index.html", "/index.html"]
)
def test_serves_the_sites_own_files(is_site_file, site, path):
    assert is_site_file(f"{site}/{path}", str(site))


@pytest.mark.parametrize(
    "path",
    [
        "../outside.txt",
        "GA/../../outside.txt",
        "../dist-old/index.html",
        "missing.html",
        "index.html/",
        "GA",
        "",
        "index.html\0",
    ],
)
def test_serves_nothing_else(is_site_file, site, path):
    assert not is_site_file(f"{site}/{path}", str(site))


def test_follows_no_link_out_of_the_site(is_site_file, site):
    os.symlink(site.parent / "outside.txt", site / "link.txt")
    assert not is_site_file(f"{site}/link.txt", str(site))


def test_the_page_route_checks_every_file_it_serves_by_path():
    source = MODAL_APP.read_text()
    route = source[source.index("async def serve_spa") :]
    assert "os.path.isfile" not in route
    assert route.count("is_site_file(") == 2


@pytest.mark.parametrize(
    ("key", "headers"),
    [
        ("sb_secret_x", {"apikey": "sb_secret_x"}),
        ("old.jwt.key", {"apikey": "old.jwt.key", "Authorization": "Bearer old.jwt.key"}),
    ],
)
def test_only_an_old_supabase_key_goes_in_authorization(key, headers):
    assert _helper("supabase_key_headers")(key) == headers
