import html
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
import re
import urllib.error
import urllib.request

API_BASE_URL = os.getenv("SKILLHUB_API_URL", "http://127.0.0.1:8000").rstrip("/")


def render_card_html(title: str, description: str, encode: bool) -> str:
    rendered_title = html.escape(title) if encode else title
    rendered_description = html.escape(description) if encode else description
    status_text = "увімкнено" if encode else "вимкнено"
    return (
        "<!doctype html>"
        '<html lang="uk">'
        '<meta charset="utf-8">'
        "<title>SkillHub — HTML-картка</title>"
        '<body style="font: 20px/1.6 system-ui, sans-serif; max-width: 800px; margin: 3rem auto; padding: 0 1rem">'
        f"<p>Картку сформовано на backend. Кодування: {status_text}.</p>"
        f"<h1>{rendered_title}</h1>"
        f'<div id="description" style="white-space: pre-wrap; overflow-wrap: anywhere">{rendered_description}</div>'
        "</body>"
        "</html>"
    )


def fetch_course(course_id: int):
    url = f"{API_BASE_URL}/api/courses/{course_id}/"
    req = urllib.request.Request(url, headers={"Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            return data.get("title", ""), data.get("description") or ""
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return None
        raise


class XssDemoHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        match = re.fullmatch(r"/(safe|unsafe)/(\d+)/?", self.path)
        if not match:
            self.send_response(404)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write("Not found.".encode("utf-8"))
            return

        mode, raw_id = match.group(1), match.group(2)
        course = fetch_course(int(raw_id))
        if course is None:
            self.send_response(404)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write("Course not found.".encode("utf-8"))
            return

        body = render_card_html(course[0], course[1], encode=(mode == "safe"))
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write(body.encode("utf-8"))


def main():
    env = os.getenv("ENVIRONMENT", "development").lower()
    if env != "development":
        raise RuntimeError("The intentionally vulnerable XSS demo is for development only.")
    server = HTTPServer(("127.0.0.1", 5180), XssDemoHandler)
    print("XSS demo running on http://127.0.0.1:5180")
    server.serve_forever()


if __name__ == "__main__":
    main()
