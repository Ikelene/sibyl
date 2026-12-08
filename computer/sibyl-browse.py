#!/usr/bin/env python3
"""Runs a Playwright script from stdin in a headless Chromium. `page`, `context` and `browser` are ready, plus:
  text()      the page's visible text         shot(name)  saves a screenshot to /work/<name>.png and prints its path
Whatever the script prints is what comes back. Every run starts a fresh browser."""
import sys
import traceback

from playwright.sync_api import sync_playwright

SOURCE = sys.stdin.read()
ARGS = ["--no-sandbox", "--disable-dev-shm-usage", "--disable-gpu", "--no-zygote", "--disable-extensions"]

with sync_playwright() as p:
    browser = p.chromium.launch(headless=True, args=ARGS)
    context = browser.new_context(viewport={"width": 1280, "height": 800}, accept_downloads=False, service_workers="block")
    context.set_default_timeout(15000)
    context.set_default_navigation_timeout(25000)
    page = context.new_page()

    def text(limit=8000):
        body = page.inner_text("body")
        return " ".join(body.split())[:limit] if limit else body

    def shot(name="screenshot", full_page=False):
        name = "".join(c for c in str(name).removesuffix(".png") if c.isalnum() or c in "-_") or "screenshot"
        path = f"/work/{name}.png"
        page.screenshot(path=path, full_page=full_page)
        print(f"[screenshot saved: {path}]")
        return path

    code = 0
    try:
        exec(compile(SOURCE, "browser-script", "exec"), {"page": page, "context": context, "browser": browser, "text": text, "shot": shot, "p": p})
    except BaseException:  # noqa: BLE001
        traceback.print_exc(limit=-3, file=sys.stderr)
        code = 1
    finally:
        try:
            browser.close()
        except Exception:  # noqa: BLE001
            pass
    sys.stdout.flush()
    sys.exit(code)
