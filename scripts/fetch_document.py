#!/usr/bin/env python3
"""Download one document for a headless /encode-bill run (p452).

In CI the model's Bash can run only this script and compute_impacts.py, so
this replaces curl and pdftotext: it fetches an http or https URL, with a
timeout and a size cap, saves it under encode-out/docs/, and writes a PDF's
text to a .txt file next to it. It prints the paths it saved.

Usage:
    python scripts/fetch_document.py URL [--name NAME] [--out-dir encode-out/docs]

--out-dir must be inside encode-out/: the model may run this script, and a
file it could save elsewhere (scripts/numpy.py, say) would run the next time
compute_impacts.py starts.
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path
from urllib.parse import urlparse

DEFAULT_OUT_DIR = "encode-out/docs"
ALLOWED_ROOT = "encode-out"
MAX_BYTES = 25 * 1024 * 1024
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


def fetch(url, name=None, out_dir=DEFAULT_OUT_DIR, get=None, max_bytes=MAX_BYTES) -> list[Path]:
    """Download url into out_dir. Returns the saved paths: the document and,
    for a PDF, its text."""
    check_url(url)
    if get is None:
        import requests

        get = requests.get
    response = get(url, stream=True, timeout=TIMEOUT, headers={"User-Agent": USER_AGENT}, allow_redirects=True)
    try:
        response.raise_for_status()
        final_url = getattr(response, "url", None) or url
        check_url(final_url)
        length = response.headers.get("Content-Length")
        if length and length.isdigit() and int(length) > max_bytes:
            raise FetchError(f"the document is larger than {max_bytes} bytes")
        data = bytearray()
        for chunk in response.iter_content(CHUNK):
            data.extend(chunk)
            if len(data) > max_bytes:
                raise FetchError(f"the document is larger than {max_bytes} bytes")
    finally:
        close = getattr(response, "close", None)
        if close:
            close()
    directory = Path(out_dir)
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
