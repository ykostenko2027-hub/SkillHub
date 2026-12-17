from http.server import BaseHTTPRequestHandler, HTTPServer
import os
import threading

API_BASE_URL = os.getenv("SKILLHUB_API_URL", "http://127.0.0.1:8000").rstrip("/")

PAGE_HTML = (
    "<!doctype html>"
    '<html lang="uk">'
    '<meta charset="utf-8">'
    "<title>SkillHub — CORS</title>"
    '<body style="font: 18px/1.5 system-ui, sans-serif; max-width: 800px; margin: 3rem auto; padding: 0 1rem">'
    "<h1>Курси SkillHub</h1>"
    '<p id="origin"></p>'
    '<button id="health">Перевірити сервер</button> '
    '<button id="courses">Отримати курси</button> '
    '<button id="preflight">Отримати курси із X-Demo</button>'
    '<pre id="result" aria-live="polite">Оберіть запит.</pre>'
    "<script>"
    "document.getElementById('origin').textContent = 'Адреса сторінки: ' + location.origin;"
    f"const apiBase = '{API_BASE_URL}';"
    "async function request(path, headers = {}) {"
    "  const output = document.getElementById('result');"
    "  output.textContent = 'Очікуємо відповідь…';"
    "  try {"
    "    const response = await fetch(apiBase + path, {headers});"
    "    output.textContent = 'HTTP ' + response.status + '\\n' + await response.text();"
    "  } catch {"
    "    output.textContent = 'Не вдалося прочитати відповідь. Перевірте повідомлення в DevTools.';"
    "  }"
    "}"
    "document.getElementById('health').onclick = () => request('/health/');"
    "document.getElementById('courses').onclick = () => request('/api/courses/');"
    "document.getElementById('preflight').onclick = () => request('/api/courses/', {'X-Demo': 'cors'});"
    "</script>"
    "</body>"
    "</html>"
)


class CorsPageHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path != "/":
            self.send_response(404)
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write(PAGE_HTML.encode("utf-8"))


def run_port(port: int):
    server = HTTPServer(("localhost", port), CorsPageHandler)
    print(f"Сторінка: http://localhost:{port}")
    server.serve_forever()


def main():
    t1 = threading.Thread(target=run_port, args=(3000,), daemon=True)
    t2 = threading.Thread(target=run_port, args=(3001,), daemon=True)
    t1.start()
    t2.start()
    t1.join()
    t2.join()


if __name__ == "__main__":
    main()
