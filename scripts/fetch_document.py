#!/usr/bin/env python3
"""Download one document for a headless /encode-bill run (p452).

In CI the model's Bash can run only this script and compute_impacts.py, so
this replaces curl and pdftotext: it fetches an http or https URL, with a
timeout and a size cap, saves it under encode-out/docs/, and writes a PDF's
text to a .txt file next to it. It prints the paths it saved.

It fetches only from public addresses: a host that resolves to a private,
loopback, link-local or other non-public address (localhost, 10.x,
169.254.169.254) is refused, and so is a redirect to one. It follows
redirects itself, checking each. (A host whose DNS answer changes between the
check and the connection could still get through; the runner holds no cloud
credentials for such an address to give away.) The files under the output
directory may total at most MAX_TOTAL_BYTES.

Usage:
    python scripts/fetch_document.py URL [--name NAME] [--out-dir encode-out/docs]

--out-dir must be inside encode-out/: the model may run this script, and a
file it could save elsewhere (scripts/numpy.py, say) would run the next time
compute_impacts.py starts.
"""

from __future__ import annotations

import argparse
import ipaddress
import re
import socket
import sys
from pathlib import Path
from urllib.parse import urljoin, urlparse

DEFAULT_OUT_DIR = "encode-out/docs"
ALLOWED_ROOT = "encode-out"
MAX_BYTES = 25 * 1024 * 1024
MAX_TOTAL_BYTES = 200 * 1024 * 1024  # everything under the output directory
MAX_REDIRECTS = 5
REDIRECTS = (301, 302, 303, 307, 308)
TIMEOUT = (10, 60)  # seconds to connect, seconds between bytes
CHUNK = 64 * 1024
USER_AGENT = "policyengine-tracker-fetch/1.0"


class FetchError(Exception):
    pass


def check_url(url: str) -> str:
    parsed = urlparse(url or "")
    if parsed.scheme not in ("http", "https") or not parsed.netloc or re.search(r"\s", url):
        raise FetchError(f"only http and https URLs can be fetched, not {url!r}")
    return url


def _addresses(host: str) -> list[str]:
    """Every address host resolves to."""
    try:
        infos = socket.getaddrinfo(host, None)
    except socket.gaierror as e:
        raise FetchError(f"could not resolve {host}: {e}") from None
    return [info[4][0] for info in infos]


def check_public(url: str, resolve=None) -> str:
    """url, when every address its host resolves to is public."""
    host = urlparse(url).hostname
    if not host:
        raise FetchError(f"no host in {url!r}")
    addresses = (resolve or _addresses)(host)
    if not addresses:
        raise FetchError(f"{host} resolves to no address")
    for address in addresses:
        try:
            ip = ipaddress.ip_address(address.split("%")[0])
        except ValueError:
            raise FetchError(f"{host} resolves to {address!r}, not an IP address") from None
        if not ip.is_global:
            raise FetchError(f"{host} resolves to {ip}, which is not a public address")
    return url


def _total_size(directory: Path) -> int:
    if not directory.is_dir():
        return 0
    return sum(p.stat().st_size for p in directory.rglob("*") if p.is_file() and not p.is_symlink())


def safe_name(name: str | None, url: str) -> str:
    """A file name with no directory part: --name, else the URL's last path
    segment, else "document". Characters other than letters, digits, dots,
    dashes and underscores become dashes."""
    raw = name or Path(urlparse(url).path).name or "document"
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "-", Path(raw).name).strip(".-")
    return cleaned[:120] or "document"


def _with_suffix(name: str, content_type: str, head: bytes) -> str:
    if head.startswith(b"%PDF") or "application/pdf" in content_type:
        return name if name.lower().endswith(".pdf") else f"{name}.pdf"
    if "html" in content_type and not name.lower().endswith((".html", ".htm")):
        return f"{name}.html"
    return name


def _free_path(directory: Path, name: str) -> Path:
    path = directory / name
    stem, suffix = path.stem, path.suffix
    n = 1
    while path.exists():
        path = directory / f"{stem}-{n}{suffix}"
        n += 1
    return path


def pdf_text(path: Path) -> str:
    from pypdf import PdfReader

    reader = PdfReader(str(path))
    return "\n\n".join((page.extract_text() or "") for page in reader.pages)


def _open(url, get, resolve):
    """The response for url, following redirects itself so that every hop is
    checked: http or https, and a public address."""
    for _ in range(MAX_REDIRECTS + 1):
        check_public(check_url(url), resolve)
        response = get(url, stream=True, timeout=TIMEOUT, headers={"User-Agent": USER_AGENT}, allow_redirects=False)
        if response.status_code not in REDIRECTS:
            return response, url
        location = response.headers.get("Location")
        close = getattr(response, "close", None)
        if close:
            close()
        if not location:
            raise FetchError(f"a redirect from {url} names no location")
        url = urljoin(url, location)
    raise FetchError(f"more than {MAX_REDIRECTS} redirects")


def fetch(url, name=None, out_dir=DEFAULT_OUT_DIR, get=None, max_bytes=MAX_BYTES,
          resolve=None, max_total_bytes=MAX_TOTAL_BYTES) -> list[Path]:
    """Download url into out_dir. Returns the saved paths: the document and,
    for a PDF, its text."""
    check_url(url)
    if get is None:
        import requests

        get = requests.get
    directory = Path(out_dir)
    room = max_total_bytes - _total_size(directory)
    if room <= 0:
        raise FetchError(f"{directory} already holds {max_total_bytes} bytes of documents")
    response, final_url = _open(url, get, resolve)
    try:
        response.raise_for_status()
        length = response.headers.get("Content-Length")
        if length and length.isdigit() and int(length) > max_bytes:
            raise FetchError(f"the document is larger than {max_bytes} bytes")
        if length and length.isdigit() and int(length) > room:
            raise FetchError(f"the document would take {directory} past {max_total_bytes} bytes")
        data = bytearray()
        for chunk in response.iter_content(CHUNK):
            data.extend(chunk)
            if len(data) > max_bytes:
                raise FetchError(f"the document is larger than {max_bytes} bytes")
            if len(data) > room:
                raise FetchError(f"the document would take {directory} past {max_total_bytes} bytes")
    finally:
        close = getattr(response, "close", None)
        if close:
            close()
    directory.mkdir(parents=True, exist_ok=True)
    content_type = (response.headers.get("Content-Type") or "").lower()
    filename = _with_suffix(safe_name(name, final_url), content_type, bytes(data[:5]))
    path = _free_path(directory, filename)
    path.write_bytes(bytes(data))
    saved = [path]
    if path.suffix.lower() == ".pdf":
        try:
            text_path = path.with_suffix(".txt")
            text_path.write_text(pdf_text(path), encoding="utf-8")
            saved.append(text_path)
        except Exception as e:  # a PDF pypdf can't read is still saved
            print(f"Warning: could not extract text from {path.name}: {type(e).__name__}", file=sys.stderr)
    return saved


def inside_allowed_root(out_dir, root=None) -> bool:
    """Whether out_dir is root (ALLOWED_ROOT by default) or under it, after
    resolving .. and links."""
    base = Path(root or ALLOWED_ROOT).resolve()
    target = Path(out_dir).resolve()
    return target == base or base in target.parents


def main(argv=None, get=None) -> int:
    parser = argparse.ArgumentParser(description="Download a document for /encode-bill --ci")
    parser.add_argument("url")
    parser.add_argument("--name", help="File name to save as (no directories)")
    parser.add_argument("--out-dir", default=DEFAULT_OUT_DIR)
    args = parser.parse_args(argv)
    if not inside_allowed_root(args.out_dir):
        print(f"Error: --out-dir must be inside {ALLOWED_ROOT}/", file=sys.stderr)
        return 2
    try:
        saved = fetch(args.url, args.name, args.out_dir, get=get)
    except FetchError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 2
    except Exception as e:  # requests' errors: HTTP status, timeouts, DNS
        print(f"Error: could not fetch {args.url}: {type(e).__name__}: {e}", file=sys.stderr)
        return 1
    for path in saved:
        print(path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
