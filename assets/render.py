from pathlib import Path
import sys
from playwright.sync_api import sync_playwright

def render(html_path: str, out_path: str, scale: int = 1):
    html_file = Path(html_path).resolve()
    out_file = Path(out_path).resolve()
    out_file.parent.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        browser = None
        for channel in ("chrome", "msedge", None):
            try:
                kwargs = {"channel": channel} if channel else {}
                browser = p.chromium.launch(**kwargs)
                break
            except Exception:
                continue
        if browser is None:
            raise RuntimeError("No Chromium/Chrome/Edge browser available for Playwright.")
        page = browser.new_page(viewport={"width": 1280, "height": 640}, device_scale_factor=scale)
        page.goto(html_file.as_uri(), wait_until="load")
        page.screenshot(path=str(out_file), full_page=False)
        browser.close()
    print(f"Rendered: {out_file}")

if __name__ == "__main__":
    html = sys.argv[1] if len(sys.argv) > 1 else str(Path(__file__).parent / "poster.html")
    out = sys.argv[2] if len(sys.argv) > 2 else str(Path(__file__).parent / "demo-v1.png")
    scale = int(sys.argv[3]) if len(sys.argv) > 3 else 1
    render(html, out, scale)
