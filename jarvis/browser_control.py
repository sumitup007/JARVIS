"""Drives a dedicated, automated Chrome window via Playwright.

Playwright's sync API is thread-affine, so the browser lives on one long-lived
worker thread and every call is dispatched to it through a small command
queue. This lets JARVIS's per-turn QThreads (a different OS thread each time)
safely request browser actions without touching Playwright objects directly.
"""

import queue
import threading
from urllib.parse import quote_plus


class BrowserError(Exception):
    pass


class BrowserController:
    def __init__(self, headless: bool = False) -> None:
        self._headless = headless
        self._cmd_queue: queue.Queue = queue.Queue()
        self._ready = threading.Event()
        self._start_error: Exception | None = None
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        self._ready.wait(timeout=30)
        if self._start_error is not None:
            raise BrowserError(str(self._start_error))

    def _run(self) -> None:
        from playwright.sync_api import sync_playwright

        try:
            with sync_playwright() as p:
                self._browser = p.chromium.launch(headless=self._headless)
                self._context = self._browser.new_context()
                self._page = self._context.new_page()
                self._ready.set()

                while True:
                    item = self._cmd_queue.get()
                    if item is None:
                        break
                    func, args, kwargs, result_holder, done_event = item
                    try:
                        result_holder["value"] = func(self, *args, **kwargs)
                    except Exception as exc:  # noqa: BLE001
                        result_holder["error"] = exc
                    done_event.set()

                self._browser.close()
        except Exception as exc:  # noqa: BLE001
            self._start_error = exc
            self._ready.set()

    def _call(self, func, *args, **kwargs):
        result_holder: dict = {}
        done_event = threading.Event()
        self._cmd_queue.put((func, args, kwargs, result_holder, done_event))
        if not done_event.wait(timeout=30):
            raise BrowserError("Browser action timed out.")
        if "error" in result_holder:
            raise BrowserError(str(result_holder["error"]))
        return result_holder.get("value")

    def close(self) -> None:
        self._cmd_queue.put(None)

    # -- actions (each `_impl` runs on the browser thread) ------------------

    def open_url(self, url: str) -> str:
        return self._call(BrowserController._open_url_impl, url)

    def _open_url_impl(self, url: str) -> str:
        if not url.startswith(("http://", "https://")):
            url = "https://" + url
        self._page.goto(url, wait_until="domcontentloaded", timeout=15000)
        return f"Opened {self._page.url} (title: {self._page.title()})"

    def search_web(self, query: str) -> str:
        return self._call(BrowserController._search_web_impl, query)

    def _search_web_impl(self, query: str) -> str:
        url = "https://www.google.com/search?q=" + quote_plus(query)  # "&", "#", "+" stay in the query
        self._page.goto(url, wait_until="domcontentloaded", timeout=15000)
        return f"Searched for '{query}'. Page title: {self._page.title()}"

    def go_back(self) -> str:
        return self._call(lambda self_: (self_._page.go_back(timeout=10000), "Went back")[1])

    def go_forward(self) -> str:
        return self._call(lambda self_: (self_._page.go_forward(timeout=10000), "Went forward")[1])

    def reload(self) -> str:
        return self._call(lambda self_: (self_._page.reload(timeout=10000), "Reloaded")[1])

    def new_tab(self, url: str | None = None) -> str:
        return self._call(BrowserController._new_tab_impl, url)

    def _new_tab_impl(self, url: str | None) -> str:
        self._page = self._context.new_page()
        if url:
            if not url.startswith(("http://", "https://")):
                url = "https://" + url
            self._page.goto(url, wait_until="domcontentloaded", timeout=15000)
        return f"Opened new tab (now {len(self._context.pages)} tabs)"

    def close_tab(self) -> str:
        return self._call(BrowserController._close_tab_impl)

    def _close_tab_impl(self) -> str:
        pages = self._context.pages
        if len(pages) <= 1:
            return "Can't close the only remaining tab."
        self._page.close()
        self._page = self._context.pages[-1]
        self._page.bring_to_front()
        return f"Closed tab ({len(self._context.pages)} left)"

    def list_tabs(self) -> str:
        return self._call(BrowserController._list_tabs_impl)

    def _list_tabs_impl(self) -> str:
        lines = [
            f"{i}: {p.title()} ({p.url})" for i, p in enumerate(self._context.pages)
        ]
        return "\n".join(lines) if lines else "No tabs open."

    def switch_tab(self, index: int) -> str:
        return self._call(BrowserController._switch_tab_impl, index)

    def _switch_tab_impl(self, index: int) -> str:
        pages = self._context.pages
        if not 0 <= index < len(pages):
            return f"No tab at index {index}. There are {len(pages)} tabs (0-indexed)."
        self._page = pages[index]
        self._page.bring_to_front()
        return f"Switched to tab {index}: {self._page.title()}"

    def scroll(self, direction: str = "down", amount: int = 800) -> str:
        return self._call(BrowserController._scroll_impl, direction, amount)

    def _scroll_impl(self, direction: str, amount: int) -> str:
        delta = amount if direction == "down" else -amount
        self._page.mouse.wheel(0, delta)
        return f"Scrolled {direction}"

    def click(self, text: str) -> str:
        return self._call(BrowserController._click_impl, text)

    def _click_impl(self, text: str) -> str:
        locator = self._page.get_by_role("link", name=text, exact=False)
        if locator.count() == 0:
            locator = self._page.get_by_role("button", name=text, exact=False)
        if locator.count() == 0:
            locator = self._page.get_by_text(text, exact=False)
        if locator.count() == 0:
            return f"Couldn't find anything on the page matching '{text}'."
        locator.first.click(timeout=8000)
        return f"Clicked '{text}'"

    def fill(self, field_label: str, text: str, submit: bool = False) -> str:
        return self._call(BrowserController._fill_impl, field_label, text, submit)

    def _fill_impl(self, field_label: str, text: str, submit: bool) -> str:
        locator = self._page.get_by_label(field_label, exact=False)
        if locator.count() == 0:
            locator = self._page.get_by_placeholder(field_label, exact=False)
        if locator.count() == 0:
            locator = self._page.get_by_role("textbox", name=field_label, exact=False)
        if locator.count() == 0:
            return f"Couldn't find a field matching '{field_label}'."
        locator.first.fill(text, timeout=8000)
        if submit:
            locator.first.press("Enter")
        return f"Filled '{field_label}' with '{text}'" + (" and submitted" if submit else "")

    def read_page(self) -> str:
        return self._call(BrowserController._read_page_impl)

    def _read_page_impl(self) -> str:
        title = self._page.title()
        url = self._page.url
        text = self._page.inner_text("body")[:2000]
        return f"Title: {title}\nURL: {url}\n\n{text}"
