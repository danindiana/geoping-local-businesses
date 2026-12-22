"""Polite single-page HTTP probing, DNS resolution, and business enrichment."""

from __future__ import annotations

import argparse
import concurrent.futures
import html
import ipaddress
import random
import re
import socket
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from html.parser import HTMLParser

from geoping.config import EMAIL_RE, USER_AGENT, Business, clean_ws, domain_of
from geoping.scoring import detect_domain_hijack, score_business

_FALSE_POSITIVE_EMAIL_RE = re.compile(r"(example\.com|schema\.org|w3\.org|sentry\.io)", re.I)


class TitleParser(HTMLParser):
    """Minimal HTML <title> extractor."""

    def __init__(self) -> None:
        super().__init__()
        self.in_title = False
        self.parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() == "title":
            self.in_title = True

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() == "title":
            self.in_title = False

    def handle_data(self, data: str) -> None:
        if self.in_title:
            self.parts.append(data)

    @property
    def title(self) -> str:
        return clean_ws(html.unescape(" ".join(self.parts)))[:180]


def _is_blocked_ip(ip_str: str) -> bool:
    """Return True if an IP literal is non-public (loopback, private, link-local, etc.)."""
    try:
        ip = ipaddress.ip_address(ip_str)
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return not ip.is_global


def _parse_ip_literal(hostname: str) -> str | None:
    """Normalize standard and legacy numeric IPv4/IPv6 literals (decimal/hex/octal IPv4)."""
    host = hostname.strip("[]")
    try:
        return str(ipaddress.ip_address(host))
    except ValueError:
        pass
    try:
        return socket.inet_ntoa(socket.inet_aton(host))
    except OSError:
        return None


def validate_public_url(url: str) -> tuple[bool, str | None]:
    """Validate that ``url`` is http/https and does not target loopback/private/link-local hosts."""
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc or not parsed.hostname:
        return False, "ERR:InvalidURL"
    try:
        port = parsed.port
    except ValueError:
        return False, "ERR:InvalidURL"

    hostname = parsed.hostname.lower().rstrip(".")
    if not hostname or hostname == "localhost" or hostname.endswith((".localhost", ".local", ".internal")):
        return False, "ERR:BlockedPrivateIP"

    literal = _parse_ip_literal(hostname)
    if literal is not None:
        if _is_blocked_ip(literal):
            return False, "ERR:BlockedPrivateIP"
        return True, None

    try:
        infos = socket.getaddrinfo(
            hostname,
            port or (443 if parsed.scheme.lower() == "https" else 80),
            type=socket.SOCK_STREAM,
        )
    except socket.gaierror:
        return True, None
    except OSError:
        return False, "ERR:InvalidURL"

    for info in infos:
        if _is_blocked_ip(info[4][0]):
            return False, "ERR:BlockedPrivateIP"
    return True, None


class _SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Block HTTP redirects to non-HTTP schemes or private/loopback/metadata IPs."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[override]
        target = urllib.parse.urljoin(req.full_url, newurl)
        ok, reason = validate_public_url(target)
        if not ok:
            raise urllib.error.URLError(reason or "ERR:BlockedPrivateIP")
        return super().redirect_request(req, fp, code, msg, headers, target)


def _open_public_url(req: urllib.request.Request, timeout: int, ctx: ssl.SSLContext):
    opener = urllib.request.build_opener(
        _SafeRedirectHandler(),
        urllib.request.HTTPSHandler(context=ctx),
    )
    return opener.open(req, timeout=timeout)


def fetch_homepage(url: str, timeout: int, max_bytes: int = 256_000) -> tuple[str, str, str, str]:
    """Fetch a single http/https homepage. Returns (status, final_url, title, first_email). Never raises."""
    if not url:
        return "", "", "", ""
    ok, reason = validate_public_url(url)
    if not ok:
        return reason or "ERR:InvalidURL", "", "", ""

    headers = {
        "User-Agent": USER_AGENT,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    }
    req = urllib.request.Request(url, headers=headers, method="GET")
    try:
        ctx = ssl.create_default_context()
        with _open_public_url(req, timeout=timeout, ctx=ctx) as resp:
            status = str(getattr(resp, "status", ""))
            final_url = resp.geturl()
            ctype = resp.headers.get("Content-Type", "")
            raw = resp.read(max_bytes)
        text = raw.decode("utf-8", errors="replace")
        title = ""
        if "html" in ctype.lower() or "<html" in text[:1000].lower() or "<title" in text[:2000].lower():
            parser = TitleParser()
            parser.feed(text[:200_000])
            title = parser.title
        emails = EMAIL_RE.findall(text)
        email_addr = ""
        for candidate in emails:
            cleaned = candidate.strip(" .,:;()[]{}<>\"'")
            if not _FALSE_POSITIVE_EMAIL_RE.search(cleaned):
                email_addr = cleaned
                break
        return status, final_url, title, email_addr
    except urllib.error.HTTPError as exc:
        return str(exc.code), getattr(exc, "url", url), "", ""
    except urllib.error.URLError as exc:
        if isinstance(exc.reason, str) and exc.reason.startswith("ERR:"):
            return exc.reason, "", "", ""
        return f"ERR:{type(exc).__name__}", "", "", ""
    except (ssl.SSLError, socket.timeout, TimeoutError, OSError, ValueError) as exc:
        return f"ERR:{type(exc).__name__}", "", "", ""


def dns_check(domain: str, timeout: float = 3.0) -> str:
    """Resolve `domain` with a bounded wall-clock timeout without mutating global socket state."""
    if not domain:
        return ""
    host = domain.split(":", 1)[0].strip()
    if not host:
        return "fail"

    pool = concurrent.futures.ThreadPoolExecutor(max_workers=1)
    future = pool.submit(socket.getaddrinfo, host, 443)
    timed_out = False
    try:
        future.result(timeout=timeout)
        return "ok"
    except concurrent.futures.TimeoutError:
        timed_out = True
        return "fail"
    except (OSError, ValueError):
        return "fail"
    finally:
        pool.shutdown(wait=not timed_out, cancel_futures=True)


def enrich(businesses: list[Business], args: argparse.Namespace) -> None:
    """Enrich businesses in-place with DNS checks, optional HTTP homepage probes, and lead scores."""
    to_fetch = [b for b in businesses if b.website]
    if args.no_http or args.dns_only:
        for b in businesses:
            b.domain = domain_of(b.website)
            b.dns_ok = dns_check(b.domain) if b.domain else ""
            b.lead_score, b.lead_angle = score_business(b, args.target)
        return

    random.shuffle(to_fetch)
    fetch_count = 0
    for b in to_fetch:
        if fetch_count >= args.max_http:
            break
        b.domain = domain_of(b.website)
        b.dns_ok = dns_check(b.domain) if b.domain else ""
        status, final_url, title, email_addr = fetch_homepage(b.website, timeout=args.http_timeout)
        b.http_status = status
        b.final_url = final_url
        b.homepage_title = title
        b.homepage_email = email_addr
        b.hijack_signal = detect_domain_hijack(b)
        fetch_count += 1
        if args.verbose:
            print(
                f"[{fetch_count}/{min(len(to_fetch), args.max_http)}] {b.name}: {status} {title[:60]}",
                file=sys.stderr,
            )
        if args.delay > 0:
            time.sleep(args.delay)

    for b in businesses:
        if not b.domain:
            b.domain = domain_of(b.website)
        if not b.dns_ok and b.domain:
            b.dns_ok = dns_check(b.domain)
        b.lead_score, b.lead_angle = score_business(b, args.target)
