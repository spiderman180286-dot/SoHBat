import os
import time
import threading
import requests
import socket
import random

PORT = int(os.getenv("PORT", 10000))

def get_self_url():
    url = os.getenv("SELF_URL") or os.getenv("RENDER_EXTERNAL_URL")
    if url:
        return url.rstrip("/")
    hostname = os.getenv("RENDER_EXTERNAL_HOSTNAME")
    if hostname:
        return f"https://{hostname}"
    return None

SELF_URL = get_self_url()

def is_port_in_use(port):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        return s.connect_ex(('127.0.0.1', port)) == 0

def ping_loop():
    if not SELF_URL:
        return
    time.sleep(random.randint(30, 90))
    while True:
        try:
            time.sleep(random.randint(810, 870))
            requests.get(SELF_URL, timeout=15)
        except:
            time.sleep(60)

def run_web_server_if_needed():
    for _ in range(10):
        time.sleep(1)
        if is_port_in_use(PORT):
            return
    try:
        from flask import Flask
        app = Flask(__name__)

        @app.route("/")
        def home():
            return "ok", 200

        @app.route("/health")
        def health():
            return "alive", 200

        app.run(host="0.0.0.0", port=PORT, threaded=True)
    except ImportError:
        from http.server import HTTPServer, BaseHTTPRequestHandler

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"ok")

            def log_message(self, *a):
                return

        HTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
    except:
        pass

def run_original_app():
    candidates = ["app.py", "main.py", "bot.py", "index.py", "server.py", "run.py"]
    this_file = os.path.abspath(__file__)
    for fname in candidates:
        fpath = os.path.join(os.getcwd(), fname)
        if os.path.abspath(fpath) == this_file:
            continue
        if os.path.exists(fpath):
            with open(fpath, "r", encoding="utf-8") as f:
                code = compile(f.read(), fpath, 'exec')
                exec(code, {"__name__": "__main__", "__file__": fpath})
            return
    while True:
        time.sleep(3600)

if __name__ == "__main__":
    threading.Thread(target=ping_loop, daemon=True).start()
    threading.Thread(target=run_web_server_if_needed, daemon=True).start()
    run_original_app()
