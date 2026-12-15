from playwright.sync_api import sync_playwright

with sync_playwright() as pw:
    browser = pw.chromium.launch(headless=True)
    for name, url in [("FL.ru", "https://www.fl.ru/projects/"), ("Kwork", "https://kwork.ru/projects")]:
        page = browser.new_page()
        try:
            response = page.goto(url, wait_until="domcontentloaded", timeout=45000)
            page.wait_for_timeout(3000)
            print(name, "HTTP", response.status if response else "нет ответа", "project_links", page.locator("a[href*=\"/projects/\"]").count(), "page_title", page.title()[:100], flush=True)
        except Exception as exc:
            print(name, "ошибка", type(exc).__name__, flush=True)
        page.close()
    browser.close()
