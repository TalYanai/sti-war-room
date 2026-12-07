"""Launch STI War Room: opens browser if already running, otherwise starts server + opens browser."""
import sys
import threading
import time
import urllib.request
import webbrowser

import uvicorn

from app.config import settings


def _is_already_running(url: str) -> bool:
    try:
        with urllib.request.urlopen(f"{url}/api/knowledge", timeout=1.2) as resp:
            return resp.status == 200
    except Exception:
        return False


def main() -> None:
    url = f"http://{settings.host}:{settings.port}"
    want_browser = settings.open_browser and "--no-browser" not in sys.argv

    if _is_already_running(url):
        print(f"\n  STI War Room is already running -> opening {url}\n")
        if want_browser:
            webbrowser.open(url)
        return

    if want_browser:
        threading.Thread(target=lambda: (time.sleep(1.5), webbrowser.open(url)), daemon=True).start()
    print(f"\n  STI War Room  ->  {url}\n  (Close this window or press Ctrl+C to stop)\n")
    uvicorn.run("app.main:app", host=settings.host, port=settings.port, log_level="info")


if __name__ == "__main__":
    main()
