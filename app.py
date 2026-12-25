"""Скидки Радар: приложение со своим окном (pywebview) и локальным сервером данных."""
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time
import webbrowser
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

import agents
import sources

DATA_DIR = Path(os.environ.get("APPDATA") or Path.home()) / "SkidkiRadar"
PORT = 47815
DEFAULTS = {"cc": "kz", "interval": 10, "min_discount": 75, "notify": True, "autostart": False,
            "provider": "Google Gemini", "base_url": agents.PROVIDERS["Google Gemini"][0],
            "model": agents.PROVIDERS["Google Gemini"][1], "api_key": "", "watchlist": [], "seen": []}
UI_FILE = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent)) / "ui.html"


class Radar:
    def __init__(self):
        self.lock = threading.RLock()
        self.cfg = dict(DEFAULTS)
        try:
            self.cfg.update(json.loads((DATA_DIR / "config.json").read_text(encoding="utf-8")))
        except (OSError, ValueError):
            pass
        self.deals, self.giveaways, self.prices, self.news = [], [], {}, []
        self.status, self.busy = "Загрузка…", False
        self.wake = threading.Event()

    def save(self):
        with self.lock:
            DATA_DIR.mkdir(parents=True, exist_ok=True)
            tmp = DATA_DIR / "config.tmp"
            tmp.write_text(json.dumps(self.cfg, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(DATA_DIR / "config.json")

    # ---------- обновление ----------
    def loop(self):
        while True:
            self.wake.clear()
            try:
                self.refresh()
            except Exception as exc:
                self.status, self.busy = f"Ошибка: {exc}", False
            self.wake.wait(self.cfg["interval"] * 60)

    def refresh(self):
        self.busy = True
        cc, minimum = self.cfg["cc"], self.cfg["min_discount"]
        free, errors = sources.all_giveaways(cc)
        deals = None
        try:
            deals = sources.steam_deals(cc, minimum)
        except Exception as exc:
            errors.append(f"Скидки Steam: {exc}")
        prices = {}
        for game in list(self.cfg["watchlist"]):
            try:
                prices[game["appid"]] = sources.get_price(game["appid"], cc)
            except Exception as exc:
                errors.append(f'{game["title"]}: {exc}')
        with self.lock:
            if free or not errors:  # при сбое не стираем прошлые данные
                self.giveaways = free
            if deals is not None:
                self.deals = deals
            self.prices.update(prices)
            self.collect_news()
            self.status = f"Обновлено в {datetime.now():%H:%M}"
            if errors:
                self.status += ". Не всё загрузилось: " + errors[0][:120]
            self.busy = False

    def collect_news(self):
        seen, found = set(self.cfg["seen"]), []
        for g in self.giveaways:
            found.append((g["key"], f'Бесплатно ({g["store"]}): {g["title"]}'))
        for w in self.cfg["watchlist"]:
            p = self.prices.get(w["appid"])
            if p and p["available"] and p["discount"] >= w["target"]:
                found.append((f'watch:{w["appid"]}:{p["discount"]}:{p["price"]}',
                              f'{w["title"]}: -{p["discount"]}%, {p["price"]}'))
        found = [(k, t) for k, t in found if k not in seen]
        if found:
            if self.cfg["notify"]:
                self.news += [t for _, t in found]
                system_notify([t for _, t in found])
            self.cfg["seen"] = (self.cfg["seen"] + [k for k, _ in found])[-2000:]
            self.save()

    # ---------- действия ----------
    def state(self, since):
        with self.lock:
            public = {k: v for k, v in self.cfg.items() if k not in ("api_key", "seen", "watchlist")}
            watch = [{**w, **self.prices.get(w["appid"], {}), "image": sources.header_image(w["appid"])}
                     for w in self.cfg["watchlist"]]
            return {"deals": self.deals, "giveaways": self.giveaways, "watchlist": watch,
                    "status": self.status, "busy": self.busy, "config": public,
                    "has_key": bool(self.cfg["api_key"]), "news": self.news[since:], "news_count": len(self.news),
                    "providers": agents.PROVIDERS, "agents": list(agents.AGENTS)}

    def add_watch(self, appid, title, target):
        with self.lock:
            self.cfg["watchlist"] = [w for w in self.cfg["watchlist"] if w["appid"] != appid]
            self.cfg["watchlist"].append({"appid": appid, "title": title, "target": max(1, min(100, target))})
            self.save()
        self.wake.set()

    def remove_watch(self, appid):
        with self.lock:
            self.cfg["watchlist"] = [w for w in self.cfg["watchlist"] if w["appid"] != appid]
            self.save()

    def settings(self, data):
        with self.lock:
            new = {"cc": str(data["cc"]).strip().lower()[:2] or "kz",
                   "interval": max(2, int(data["interval"])),
                   "min_discount": max(0, min(100, int(data["min_discount"]))),
                   "provider": str(data["provider"]), "base_url": str(data["base_url"]).strip(),
                   "model": str(data["model"]).strip(),
                   "notify": bool(data["notify"]), "autostart": bool(data["autostart"])}
            if new["base_url"] != self.cfg["base_url"]:
                self.cfg["api_key"] = ""  # ключ одного сервиса не должен уйти другому
            if data.get("api_key"):
                self.cfg["api_key"] = str(data["api_key"]).strip()
            self.cfg.update(new)
            self.save()
        set_autostart(self.cfg["autostart"])
        self.wake.set()

    def ask(self, agent, history):
        cfg = dict(self.cfg)
        url = urlsplit(cfg["base_url"])
        local = url.hostname in ("localhost", "127.0.0.1")
        if not cfg["model"] or (not cfg["api_key"] and not local):
            raise ValueError("Укажите в «Настройках» модель и API-ключ и нажмите «Сохранить».")
        if not local and url.scheme != "https":
            raise ValueError("Адрес API должен начинаться с https://")
        return agents.run_agent(agent, history[-9:], AgentContext(self), cfg["base_url"], cfg["api_key"], cfg["model"])

    def action(self, path, data):
        if path == "/api/refresh":
            self.wake.set()
        elif path == "/api/search":
            return sources.search_game(str(data["term"]), self.cfg["cc"])
        elif path == "/api/steam":
            return sources.steam_page(self.cfg["cc"], max(0, int(data["start"])), str(data["sort"]), int(data["discount"]))
        elif path == "/api/epic":
            return sources.epic_deals(max(0, int(data["start"])), str(data["sort"]))
        elif path == "/api/cover":
            return {"image": sources.cover(int(data["appid"]))}
        elif path == "/api/open":
            open_link(str(data["url"]))
        elif path == "/api/info":
            return sources.game_info(int(data["appid"]), self.cfg["cc"])
        elif path == "/api/watch":
            self.add_watch(int(data["appid"]), str(data["title"]), int(data["target"]))
        elif path == "/api/unwatch":
            self.remove_watch(int(data["appid"]))
        elif path == "/api/settings":
            self.settings(data)
        elif path == "/api/ask":
            return {"answer": self.ask(data["agent"], data["history"])}
        else:
            raise ValueError("неизвестный запрос")
        return {"ok": True}


class AgentContext:
    def __init__(self, radar):
        self.radar = radar

    def cc(self):
        return self.radar.cfg["cc"]

    def deals(self):
        return list(self.radar.deals)

    def giveaways(self):
        return list(self.radar.giveaways)

    def watchlist(self):
        return list(self.radar.cfg["watchlist"])

    def add_watch(self, appid, title, target):
        self.radar.add_watch(appid, title, target)


def make_handler(radar, token, touch):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def send(self, code, body, kind="application/json"):
            self.send_response(code)
            self.send_header("Content-Type", kind + "; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def local(self):  # защита от чужих сайтов, открытых в браузере
            return self.headers.get("Host") == f"127.0.0.1:{self.server.server_port}"

        def do_GET(self):
            if self.local() and urlsplit(self.path).path == "/":
                self.send(200, UI_FILE.read_bytes(), "text/html")
            else:
                self.send(404, b"{}")

        def do_POST(self):
            if not self.local() or not secrets.compare_digest(self.headers.get("X-Token", ""), token):
                return self.send(403, b"{}")
            try:
                data = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
                if self.path == "/api/state":
                    touch()
                    result = radar.state(int(data.get("since", 0)))
                else:
                    result = radar.action(self.path, data)
                self.send(200, json.dumps(result, ensure_ascii=False).encode())
            except Exception as exc:
                self.send(400, json.dumps({"error": str(exc)}, ensure_ascii=False).encode())
    return Handler


def set_autostart(enabled):
    if sys.platform != "win32":
        return
    import winreg
    if getattr(sys, "frozen", False):
        command = f'"{sys.executable}" --hidden'
    else:
        command = f'"{Path(sys.executable).with_name("pythonw.exe")}" "{Path(__file__).resolve()}" --hidden'
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Run",
                        0, winreg.KEY_SET_VALUE) as key:
        if enabled:
            winreg.SetValueEx(key, "SkidkiRadar", 0, winreg.REG_SZ, command)
        else:
            try:
                winreg.DeleteValue(key, "SkidkiRadar")
            except FileNotFoundError:
                pass


STEAM_PAGE = re.compile(r"https://store\.steampowered\.com/(app|sub|bundle)/(\d+)(?:[/?][\w/?=&.%-]*)?")


def steam_installed():
    if sys.platform != "win32":
        return False
    import winreg
    try:
        winreg.CloseKey(winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, r"steam\Shell\Open\Command"))
        return True
    except OSError:
        return False


def steam_link(url):
    """Адрес страницы магазина Steam -> ссылка для клиента Steam, иначе None."""
    m = STEAM_PAGE.fullmatch(url)
    if not m:
        return None
    kind, number = m.groups()
    if kind == "app":
        return "steam://store/" + number
    return f"steam://openurl/https://store.steampowered.com/{kind}/{number}/"


def open_link(url):
    """Страницы Steam открывает в клиенте (если он установлен), остальное — в браузере."""
    client = steam_link(url)
    if client and steam_installed():
        os.startfile(client)
    elif url.startswith("https://"):
        webbrowser.open(url)


def system_notify(lines):
    """Уведомление Windows. Текст передаётся через переменную окружения, а не в код команды."""
    if sys.platform != "win32":
        return
    script = ("Add-Type -AssemblyName System.Windows.Forms,System.Drawing;"
              "$n=New-Object System.Windows.Forms.NotifyIcon;$n.Icon=[System.Drawing.SystemIcons]::Information;"
              "$n.Visible=$true;$n.ShowBalloonTip(10000,'Скидки Радар',$env:RADAR_TEXT,'Info');"
              "Start-Sleep 11;$n.Dispose()")
    text = "\n".join(lines[:3]) + (f"\n…и ещё {len(lines) - 3}" if len(lines) > 3 else "")
    subprocess.Popen(["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                     env={**os.environ, "RADAR_TEXT": text[:250]}, creationflags=subprocess.CREATE_NO_WINDOW)


def native_window(url, minimized=False):
    """Собственное окно приложения (pywebview). False, если библиотека не установлена."""
    try:
        import webview
    except ImportError:
        return False
    webview.create_window("Скидки Радар", url, width=1280, height=820, min_size=(800, 560),
                          minimized=minimized, background_color="#121a25")
    webview.start()  # возвращается, когда окно закрыли
    return True


def open_window(url, minimized=False):
    candidates = [shutil.which("msedge"), shutil.which("chrome")]
    for root in (os.environ.get("ProgramFiles(x86)"), os.environ.get("ProgramFiles"), os.environ.get("LOCALAPPDATA")):
        if root:
            candidates += [str(Path(root, r"Microsoft\Edge\Application\msedge.exe")),
                           str(Path(root, r"Google\Chrome\Application\chrome.exe"))]
    for exe in candidates:
        if exe and Path(exe).is_file():
            args = [exe, f"--app={url}", "--window-size=1280,820"]
            subprocess.Popen(args + (["--start-minimized"] if minimized else []))
            return
    webbrowser.open(url)


def main():
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    token_file = DATA_DIR / "session"
    radar, token, last = Radar(), secrets.token_urlsafe(24), [time.monotonic()]

    def touch():
        last[0] = time.monotonic()

    class Server(ThreadingHTTPServer):
        allow_reuse_address = sys.platform != "win32"
        daemon_threads = True

    try:
        server = Server(("127.0.0.1", PORT), make_handler(radar, token, touch))
    except OSError:  # уже запущено: открываем окно к работающей копии
        url = f"http://127.0.0.1:{PORT}/#{token_file.read_text()}"
        if not native_window(url):
            open_window(url)
        return
    token_file.write_text(token)
    threading.Thread(target=radar.loop, daemon=True).start()
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url, hidden = f"http://127.0.0.1:{PORT}/#{token}", "--hidden" in sys.argv
    if native_window(url, hidden):
        server.shutdown()
        return
    open_window(url, hidden)  # запасной вариант: окно Edge или Chrome

    misses = 0
    while misses < 2:  # окно закрыли: выходим (проверка дважды, чтобы пережить сон компьютера)
        time.sleep(30)
        misses = misses + 1 if time.monotonic() - last[0] > 180 else 0
    server.shutdown()


if __name__ == "__main__":
    main()
