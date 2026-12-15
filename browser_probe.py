from playwright.sync_api import sync_playwright
import re
from urllib.parse import urljoin, urlsplit

with sync_playwright() as pw:
    browser = pw.chromium.launch(headless=True)
    for name, url in [("FL.ru", "https://www.fl.ru/projects/"), ("Kwork", "https://kwork.ru/projects")]:
        page = browser.new_page()
        try:
            response = page.goto(url, wait_until="domcontentloaded", timeout=45000)
            page.wait_for_timeout(3000)
            hrefs = page.locator("a[href]").evaluate_all("els => els.map(e => e.getAttribute('href'))")
            links = []
            for href in hrefs:
                absolute = urljoin(url, href or "")
                parsed = urlsplit(absolute)
                if (parsed.hostname or "").lower() not in ("fl.ru", "www.fl.ru", "kwork.ru", "www.kwork.ru"): continue
                if re.match(r"^/projects/\\d+(/|$)", parsed.path): links.append(absolute)
            links = list(dict.fromkeys(links))
            print(name, "HTTP", response.status if response else "нет ответа", "unique_project_urls", len(links), flush=True)
            if links:
                detail = browser.new_page()
                try:
                    d = detail.goto(links[0], wait_until="domcontentloaded", timeout=45000)
                    detail.wait_for_timeout(2000)
                    text = detail.locator("body").inner_text()
                    print(name, "detail_HTTP", d.status if d else "нет ответа", "detail_text_chars", len(text), "heading_count", detail.locator("h1").count(), flush=True)
                except Exception as exc:
                    print(name, "detail_error", type(exc).__name__, flush=True)
                detail.close()
        except Exception as exc:
            print(name, "ошибка", type(exc).__name__, flush=True)
        page.close()
    browser.close()
