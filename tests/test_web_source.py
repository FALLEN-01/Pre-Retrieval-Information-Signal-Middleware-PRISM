from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Thread

import pytest

from sources.web_source import WebSource


def article(title, links=""):
    return f"""<html><head><title>{title}</title></head><body><main><article>
    <h1>{title}</h1>
    <p>The audit confirmed that the annual revenue figures include only completed transactions.
    Refunds were excluded, and the final figures were checked against the original reports.</p>
    <p>The reviewed accounts distinguish transaction dates from invoice dates, with each
    total compared against the underlying evidence before publication.</p>
    </article>{links}</main></body></html>"""


@pytest.fixture
def site(monkeypatch):
    monkeypatch.setenv("no_proxy", "127.0.0.1")
    requested = []
    routes = {
        "/robots.txt": ("text/plain", "User-agent: *\nDisallow: /private/*\n"),
        "/": ("text/html", article(
            "Audit Index",
            '<a href="/private/results">Private</a><a href="/detail#top">Detail</a>'
            '<a href="/detail">Duplicate</a><a href="/overflow">Overflow</a>'
            '<a href="https://example.invalid">External</a>',
        )),
        "/detail": ("text/html", article("Revenue Review", '<a href="/deeper">More</a>')),
        "/overflow": ("text/html", article("Overflow")),
        "/private/results": ("text/html", article("Private")),
    }

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            requested.append(self.path)
            if self.path not in routes:
                self.send_error(404)
                return
            media_type, content = routes[self.path]
            body = content.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", f"{media_type}; charset=UTF-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}", requested
        finally:
            server.shutdown()
            thread.join()


def test_crawl_extracts_real_html_and_respects_robots_and_page_limit(site):
    base, requested = site
    documents = list(WebSource().crawl(base + "/", max_pages=2, max_depth=2))
    assert requested == ["/robots.txt", "/", "/detail"]
    assert [doc["source"] for doc in documents] == [base + "/", base + "/detail"]
    assert documents[1]["title"] == "Revenue Review"
    assert "Refunds were excluded" in documents[1]["content"]


def test_crawl_depth_and_download_size_are_bounded(site):
    base, requested = site
    source = WebSource()
    assert source._fetch(base + "/robots.txt", 1024, {"text/plain"})[0] == 200
    requested.clear()
    assert len(list(source.crawl(base + "/", max_depth=0))) == 1
    assert requested == ["/robots.txt", "/"]
    status, html = WebSource()._fetch(base + "/", 16, {"text/html"})
    assert status == 200
    assert html is None
