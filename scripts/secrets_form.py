"""A tiny local form for filling in .env. Runs only on this computer (127.0.0.1).

    python scripts/secrets_form.py      then open http://127.0.0.1:8765

Leave a box empty to keep the current value. Values are written to .env only.
"""
import html
import re
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs

ENV = Path(__file__).resolve().parent.parent / ".env"

FIELDS = [
    ("EMAIL_ADDRESS", "1. Your email (the system's own mailbox)", "text",
     "Your school email. Reports go TO squad_1 and Karthik's rules come FROM squad_1; that is already set."),
    ("SEC_USER_AGENT", "2. SEC contact line", "text",
     "Write: Anchorline Pilot followed by your email."),
    ("DATABASE_URL", "3. Neon connection string", "password",
     "Neon tab: click the green Connect button, copy the text starting with postgresql://"),
    ("GEMINI_API_KEY", "4. Gemini API key", "password",
     "aistudio.google.com: Get API key. Make a new one (the old one was shared in chat)."),
    ("ALPACA_API_KEY", "5. Alpaca paper Key (starts with PK)", "password",
     "Alpaca tab: API Keys box on the right, Generate New Keys."),
    ("ALPACA_SECRET_KEY", "6. Alpaca paper Secret", "password",
     "Shown in the same Alpaca window as the Key. Copy it now; Alpaca shows it once."),
    ("EMAIL_PASSWORD", "7. Google App Password (optional for now)", "password",
     "myaccount.google.com > Security > App passwords. Leave empty if you don't have one yet."),
    ("KARTHIK_PASSWORD", "8. Dashboard password for Karthik", "password", "Make one up."),
    ("ANAND_PASSWORD", "9. Dashboard password for Anand", "password", "Make one up."),
    ("FAMILY_PASSWORD", "10. Dashboard password for the families", "password", "Make one up."),
]


def read_env() -> list[str]:
    return ENV.read_text(encoding="utf-8-sig").splitlines() if ENV.exists() else []


def current(lines: list[str], key: str) -> str:
    for line in lines:
        if line.startswith(key + "="):
            return line.split("=", 1)[1]
    return ""


def is_set(key: str, value: str) -> bool:
    if not value:
        return False
    if key == "DATABASE_URL" and value.startswith("sqlite"):
        return False
    if key == "SEC_USER_AGENT" and "example.com" in value:
        return False
    return True


def clean(key: str, value: str) -> str:
    value = value.strip().strip('"').strip("'")
    if key == "EMAIL_PASSWORD":
        value = re.sub(r"\s", "", value)
    if key == "DATABASE_URL":
        m = re.match(r"^psql\s+'?(.+?)'?$", value)
        if m:
            value = m.group(1)
    return value.replace("\n", "").replace("\r", "")


def page(message: str = "") -> bytes:
    lines = read_env()
    rows = []
    for key, label, kind, hint in FIELDS:
        cur = current(lines, key)
        status = '<span class="ok">saved</span>' if is_set(key, cur) else '<span class="no">empty</span>'
        value = html.escape(cur) if kind == "text" and is_set(key, cur) else ""
        rows.append(
            f'<div class="f"><label for="{key}">{label} {status}</label>'
            f'<input id="{key}" name="{key}" type="{kind}" value="{value}" autocomplete="off" spellcheck="false">'
            f'<small>{html.escape(hint)}</small></div>'
        )
    body = f"""<!doctype html><html><head><meta charset="utf-8"><title>Anchorline keys</title>
<style>
body{{font:15px system-ui,sans-serif;max-width:640px;margin:24px auto;padding:0 16px;color:#1d1d1f}}
h1{{font-size:20px}} .f{{margin:14px 0}} label{{display:block;font-weight:600;margin-bottom:4px}}
input{{width:100%;padding:8px;font:14px monospace;border:1px solid #bbb;border-radius:6px;box-sizing:border-box}}
small{{color:#666}} .ok{{color:#1a7f37;font-weight:400}} .no{{color:#b35900;font-weight:400}}
button{{margin-top:12px;padding:10px 22px;font-size:15px;background:#111;color:#fff;border:0;border-radius:6px;cursor:pointer}}
.msg{{background:#e7f6ec;border:1px solid #1a7f37;padding:10px;border-radius:6px}}
</style></head><body>
<h1>Anchorline: fill in your keys</h1>
<p>Paste each value into its box, then click <b>Save</b>. Empty boxes keep what is already saved.
Secret boxes show dots; that is normal. Everything is saved only into the .env file on this computer.</p>
{f'<p class="msg">{message}</p>' if message else ''}
<form method="post">{''.join(rows)}<button type="submit">Save</button></form>
</body></html>"""
    return body.encode("utf-8")


class Handler(BaseHTTPRequestHandler):
    def _send(self, data: bytes):
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self._send(page())

    def do_POST(self):
        size = int(self.headers.get("Content-Length", 0))
        form = parse_qs(self.rfile.read(size).decode("utf-8"))
        lines = read_env()
        saved = []
        for key, *_ in FIELDS:
            value = clean(key, form.get(key, [""])[0])
            if not value:
                continue
            for i, line in enumerate(lines):
                if line.startswith(key + "="):
                    lines[i] = f"{key}={value}"
                    break
            else:
                lines.append(f"{key}={value}")
            saved.append(key)
        ENV.write_text("\n".join(lines) + "\n", encoding="utf-8")
        print("saved:", ", ".join(saved) or "nothing", flush=True)
        msg = f"Saved {len(saved)} value(s). Go back to Claude and say: test again" if saved else "Nothing new to save."
        self._send(page(msg))

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    print("Open http://127.0.0.1:8765", flush=True)
    HTTPServer(("127.0.0.1", 8765), Handler).serve_forever()
