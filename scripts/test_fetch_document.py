"""Tests for fetch_document.py. No network: requests.get is a fake.

    uv run --with pytest --with pypdf pytest scripts/test_fetch_document.py
"""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

import fetch_document as fd  # noqa: E402


PUBLIC = "93.184.216.34"
REAL_ADDRESSES = fd._addresses


@pytest.fixture(autouse=True)
def allow_tmp_out_dir(tmp_path, monkeypatch):
    # The CLI saves only under encode-out/; the tests save under tmp_path.
    monkeypatch.setattr(fd, "ALLOWED_ROOT", str(tmp_path))


@pytest.fixture(autouse=True)
def public_dns(monkeypatch):
    # No network: every host resolves to one public address unless a test
    # says otherwise.
    monkeypatch.setattr(fd, "_addresses", lambda host: [PUBLIC])


@pytest.mark.parametrize("out_dir", ["scripts", "encode-out/../scripts", "/tmp/elsewhere"])
def test_the_cli_saves_only_inside_encode_out(out_dir, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(fd, "ALLOWED_ROOT", "encode-out")
    calls = []
    code = fd.main(["https://x.org/a.pdf", "--out-dir", out_dir], get=fake_get(Response(b"x"), calls))
    assert code == 2 and calls == []
    assert fd.inside_allowed_root("encode-out/docs") and fd.inside_allowed_root("encode-out")


def tiny_pdf(text: str) -> bytes:
    """A one-page PDF that shows text, with a correct xref table."""
    stream = f"BT /F1 12 Tf 72 712 Td ({text}) Tj ET".encode()
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R "
        b"/Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out, offsets = bytearray(b"%PDF-1.4\n"), []
    for n, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += f"{n} 0 obj\n".encode() + body + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    out += b"".join(f"{o:010d} 00000 n \n".encode() for o in offsets)
    out += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return bytes(out)


class Response:
    def __init__(self, body=b"", status=200, headers=None):
        self.body, self.status_code, self.headers = body, status, headers or {}
        self.closed = False

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def iter_content(self, size):
        for i in range(0, len(self.body), size):
            yield self.body[i:i + size]

    def close(self):
        self.closed = True


def fake_get(response, calls=None):
    """A get that answers every URL with response, or with responses[url]
    when response is a dict."""
    def get(url, **kwargs):
        if calls is not None:
            calls.append((url, kwargs))
        return response[url] if isinstance(response, dict) else response

    return get


@pytest.mark.parametrize("url", ["file:///etc/passwd", "ftp://x.org/a.pdf", "x.org/a.pdf", "", "https:///nohost",
                                 "https://x.org/a b"])
def test_only_http_and_https_urls(tmp_path, url, capsys):
    calls = []
    assert fd.main([url, "--out-dir", str(tmp_path)], get=fake_get(Response(b"x"), calls)) == 2
    assert calls == [] and list(tmp_path.iterdir()) == []


def test_a_redirect_off_http_is_refused(tmp_path):
    response = Response(status=302, headers={"Location": "file:///etc/passwd"})
    assert fd.main(["https://x.org/a", "--out-dir", str(tmp_path)], get=fake_get(response)) == 2
    assert list(tmp_path.iterdir()) == [] and response.closed


@pytest.mark.parametrize("address", ["127.0.0.1", "169.254.169.254", "10.0.0.5", "192.168.1.1", "::1",
                                     "fe80::1%eth0", "0.0.0.0", "100.64.0.1"])
def test_a_host_on_a_non_public_address_is_refused(tmp_path, monkeypatch, address, capsys):
    monkeypatch.setattr(fd, "_addresses", lambda host: [PUBLIC, address])
    calls = []
    assert fd.main(["https://x.org/a.pdf", "--out-dir", str(tmp_path)], get=fake_get(Response(b"x"), calls)) == 2
    assert calls == [] and list(tmp_path.iterdir()) == []
    assert "not a public address" in capsys.readouterr().err


def test_a_literal_private_address_is_refused_by_the_real_resolver(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(fd, "_addresses", REAL_ADDRESSES)  # a literal IP needs no DNS
    calls = []
    for url in ("http://169.254.169.254/latest/meta-data/", "http://127.0.0.1:8080/", "http://[::1]/"):
        assert fd.main([url, "--out-dir", str(tmp_path)], get=fake_get(Response(b"x"), calls)) == 2
        assert "not a public address" in capsys.readouterr().err
    assert calls == []


def test_redirects_are_followed_and_each_hop_is_checked(tmp_path, monkeypatch):
    hosts = {"x.org": [PUBLIC], "docs.x.org": [PUBLIC], "internal.x.org": ["10.1.2.3"]}
    monkeypatch.setattr(fd, "_addresses", lambda host: hosts[host])
    calls = []
    responses = {
        "https://x.org/a": Response(status=301, headers={"Location": "/b"}),
        "https://x.org/b": Response(status=302, headers={"Location": "https://docs.x.org/c.pdf"}),
        "https://docs.x.org/c.pdf": Response(b"%PDF-1.4 broken"),
    }
    (saved,) = fd.fetch("https://x.org/a", out_dir=tmp_path, get=fake_get(responses, calls))
    assert saved.name == "c.pdf"
    assert [url for url, _ in calls] == list(responses)
    assert all(kwargs["allow_redirects"] is False for _, kwargs in calls)
    blocked = {"https://x.org/a": Response(status=307, headers={"Location": "http://internal.x.org/"})}
    with pytest.raises(fd.FetchError, match="not a public address"):
        fd.fetch("https://x.org/a", out_dir=tmp_path, get=fake_get(blocked))


def test_too_many_redirects(tmp_path):
    loop = Response(status=302, headers={"Location": "https://x.org/a"})
    with pytest.raises(fd.FetchError, match="more than 5 redirects"):
        fd.fetch("https://x.org/a", out_dir=tmp_path, get=fake_get(loop))


def test_the_output_directory_has_a_total_cap(tmp_path):
    (tmp_path / "old.pdf").write_bytes(b"y" * 8)
    with pytest.raises(fd.FetchError, match="past 10 bytes"):
        fd.fetch("https://x.org/a", out_dir=tmp_path, get=fake_get(Response(b"z" * 3)), max_total_bytes=10)
    with pytest.raises(fd.FetchError, match="past 10 bytes"):
        fd.fetch("https://x.org/a", out_dir=tmp_path, get=fake_get(Response(b"z", headers={"Content-Length": "3"})),
                 max_total_bytes=10)
    (saved,) = fd.fetch("https://x.org/a", out_dir=tmp_path, get=fake_get(Response(b"zz")), max_total_bytes=10)
    assert saved.read_bytes() == b"zz"
    with pytest.raises(fd.FetchError, match="already holds 10 bytes"):
        fd.fetch("https://x.org/b", out_dir=tmp_path, get=fake_get(Response(b"z")), max_total_bytes=10)


def test_a_pdf_is_saved_with_its_text(tmp_path, capsys):
    calls = []
    response = Response(tiny_pdf("Section 1 cuts the rate"), headers={"Content-Type": "application/pdf"})
    code = fd.main(["https://legis.ga.gov/pdf/hb12", "--name", "ga hb12", "--out-dir", str(tmp_path)],
                   get=fake_get(response, calls))
    assert code == 0
    printed = capsys.readouterr().out.split()
    assert printed == [str(tmp_path / "ga-hb12.pdf"), str(tmp_path / "ga-hb12.txt")]
    assert "Section 1 cuts the rate" in (tmp_path / "ga-hb12.txt").read_text()
    assert response.closed
    (url, kwargs), = calls
    assert kwargs["timeout"] == fd.TIMEOUT and kwargs["stream"] is True


def test_the_default_name_comes_from_the_url_and_is_never_overwritten(tmp_path):
    get = fake_get(Response(b"<html>note</html>", headers={"Content-Type": "text/html; charset=utf-8"}))
    first = fd.fetch("https://x.org/notes/fiscal-note", out_dir=tmp_path, get=get)
    second = fd.fetch("https://x.org/notes/fiscal-note", out_dir=tmp_path, get=get)
    assert [p.name for p in first + second] == ["fiscal-note.html", "fiscal-note-1.html"]


@pytest.mark.parametrize("name", ["../../etc/passwd", "/abs/path.pdf", "..", "a/../../b"])
def test_a_name_never_leaves_the_directory(tmp_path, name):
    (saved,) = fd.fetch("https://x.org/doc", name=name, out_dir=tmp_path / "docs", get=fake_get(Response(b"x")))
    assert saved.parent == tmp_path / "docs"


def test_the_size_cap_by_header_and_by_bytes(tmp_path):
    big_header = Response(b"x", headers={"Content-Length": str(fd.MAX_BYTES + 1)})
    assert fd.main(["https://x.org/a", "--out-dir", str(tmp_path)], get=fake_get(big_header)) == 2
    with pytest.raises(fd.FetchError, match="larger than 10 bytes"):
        fd.fetch("https://x.org/a", out_dir=tmp_path, get=fake_get(Response(b"y" * 11)), max_bytes=10)
    assert list(tmp_path.iterdir()) == []


def test_an_http_error_exits_1(tmp_path, capsys):
    assert fd.main(["https://x.org/missing", "--out-dir", str(tmp_path)], get=fake_get(Response(status=404))) == 1
    assert "HTTP 404" in capsys.readouterr().err


def test_a_pdf_pypdf_cannot_read_is_still_saved(tmp_path, capsys):
    response = Response(b"%PDF-1.4 broken", headers={"Content-Type": "application/pdf"})
    saved = fd.fetch("https://x.org/a.pdf", out_dir=tmp_path, get=fake_get(response))
    assert [p.name for p in saved] == ["a.pdf"]
    assert "could not extract text" in capsys.readouterr().err
