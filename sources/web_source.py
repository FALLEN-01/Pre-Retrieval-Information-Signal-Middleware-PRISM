from collections import deque
from html.parser import HTMLParser
from http.client import HTTPException
from time import monotonic, sleep
from urllib.parse import urldefrag, urljoin, urlsplit
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, Request, build_opener


USER_AGENT = "PRISM"
MAX_RESPONSE_BYTES = 2 * 1024 * 1024
MAX_ROBOTS_BYTES = 512 * 1024


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _origin(url):
    parts = urlsplit(url)
    if parts.scheme not in {"http", "https"} or not parts.hostname or parts.username is not None:
        raise ValueError("expected an HTTP(S) URL")
    port = parts.port if parts.port is not None else (443 if parts.scheme == "https" else 80)
    return parts.scheme, parts.hostname, port


class _PageLinks(HTMLParser):
    def __init__(self, visit):
        super().__init__()
        self.visit = visit

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            href = dict(attrs).get("href")
            if href:
                self.visit(href)


class WebSource:
    """Fetch readable HTML with size, time and crawl limits."""

    def __init__(self, timeout: int = 10):
        self.timeout = timeout
        self.opener = build_opener(_NoRedirect())

    def _fetch(self, url, limit, accepted_types):
        deadline = monotonic() + self.timeout
        headers = {"User-Agent": USER_AGENT, "Accept-Encoding": "identity"}
        try:
            response = self.opener.open(Request(url, headers=headers), timeout=self.timeout)
        except HTTPError as exc:
            with exc:
                return exc.code, None
        with response:
            if response.status != 200:
                return response.status, None
            if (
                response.headers.get_content_type() not in accepted_types
                or response.headers.get("Content-Encoding", "identity").lower() != "identity"
            ):
                return response.status, None
            data = bytearray()
            while block := response.read1(16384):
                if monotonic() > deadline or len(data) + len(block) > limit:
                    return response.status, None
                data.extend(block)
            encoding = response.headers.get_content_charset() or "utf-8"
            try:
                return response.status, data.decode(encoding, errors="replace")
            except LookupError:
                return response.status, data.decode("utf-8", errors="replace")

    @staticmethod
    def _extract(html):
        from trafilatura import bare_extraction

        result = bare_extraction(html, include_comments=False, include_tables=True, with_metadata=True)
        if result is None or not result.text:
            return None, None
        return result.text, result.title

    def _page(self, url):
        try:
            _, html = self._fetch(url, MAX_RESPONSE_BYTES, {"text/html", "application/xhtml+xml"})
        except (OSError, HTTPException):
            return None
        return html

    def fetch(self, url: str) -> str | None:
        _origin(url)
        html = self._page(url)
        return self._extract(html)[0] if html else None

    def _document(self, url, html):
        text, title = self._extract(html)
        if not text:
            return None
        doc = {"source": url, "source_type": "web", "content": text}
        if title:
            doc["title"] = title
        return doc

    def fetch_many(self, urls):
        return list(self.iter_documents(urls))

    def iter_documents(self, urls):
        for url in urls:
            _origin(url)
            html = self._page(url)
            doc = self._document(url, html) if html else None
            if doc:
                yield doc

    def crawl(self, seed, *, max_pages=10, max_depth=1):
        from protego import Protego

        if max_pages < 1 or max_depth < 0:
            raise ValueError("max_pages must be positive and max_depth cannot be negative")
        seed = urldefrag(seed).url
        origin = _origin(seed)
        robots_url = urljoin(seed, "/robots.txt")
        try:
            status, rules = self._fetch(robots_url, MAX_ROBOTS_BYTES, {"text/plain"})
        except (OSError, HTTPException):
            return
        if status not in {404, 410} and rules is None:
            return
        robots = Protego.parse(rules or "")
        delay = max(0.25, robots.crawl_delay(USER_AGENT) or 0)
        if delay > self.timeout:
            return
        request_after = monotonic() + delay

        queue = deque([(seed, 0)])
        seen = {seed}
        while queue:
            url, depth = queue.popleft()
            if not robots.can_fetch(url, USER_AGENT):
                continue
            sleep(max(0, request_after - monotonic()))
            html = self._page(url)
            request_after = monotonic() + delay
            if not html:
                continue
            doc = self._document(url, html)
            if doc:
                yield doc
            if depth >= max_depth or len(seen) >= max_pages:
                continue

            def visit(href):
                if len(seen) >= max_pages:
                    return
                try:
                    target = urldefrag(urljoin(url, href)).url
                    if _origin(target) != origin or target in seen or not robots.can_fetch(target, USER_AGENT):
                        return
                except ValueError:
                    return
                seen.add(target)
                queue.append((target, depth + 1))

            _PageLinks(visit).feed(html)
