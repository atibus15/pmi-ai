# --------------------------------------------------------------------------------------------
# FILE DEFINITION  (e2e/test_widget.py)
#   Purpose   : Browser tests of the widget on the demo page: streaming + citations, context
#               changes, tool activity, XSS, keyboard, report download.
#   Data flow : tests for DF-2, DF-6
#   Input     : running stack
#   Output    : assertions
#   Used by   : pytest-playwright
#   See docs/data-flow.md for the diagrams of each flow.
# --------------------------------------------------------------------------------------------
"""Chat widget end-to-end tests against the running dev stack (demo CMS page + real API/MCP/mock CMS)."""

import re

from playwright.sync_api import Page, expect


def open_widget(page: Page, base_url: str) -> None:
    page.goto(f"{base_url}/demo/")
    expect(page.locator("#who")).to_contain_text("signed in", timeout=15000)
    page.locator("pmij-chat").locator(".launcher").click()
    expect(page.locator("pmij-chat").locator(".panel")).to_have_class(re.compile("open"))


def test_widget_answers_with_citations_and_streaming(page: Page, base_url: str) -> None:
    open_widget(page, base_url)
    widget = page.locator("pmij-chat")
    expect(widget.locator(".suggestions button").first).to_be_visible(timeout=10000)
    widget.locator("textarea").fill("How do I fix error E-1042?")
    widget.locator("textarea").press("Enter")
    expect(widget.locator(".action-btn")).to_have_text("Stop")  # streaming in progress
    answer = widget.locator(".msg.assistant").last
    expect(answer).to_contain_text("KB-1042", timeout=30000)
    expect(widget.locator(".action-btn")).to_have_text("Send", timeout=30000)
    expect(answer.locator("details.sources summary")).to_contain_text("Sources")
    expect(answer.locator(".cite").first).to_be_visible()
    expect(answer.locator(".actions button", has_text="Copy")).to_be_visible()


def test_widget_context_follows_turbo_navigation(page: Page, base_url: str) -> None:
    open_widget(page, base_url)
    widget = page.locator("pmij-chat")
    expect(widget.locator(".ctx")).to_contain_text("DEV-0006")
    page.get_by_role("link", name="Device DEV-0002").click()
    expect(widget.locator(".ctx")).to_contain_text("DEV-0002")
    page.get_by_role("link", name="Dashboard (no context)").click()
    expect(widget.locator(".ctx")).to_be_hidden()


def test_widget_operational_query_shows_tool_activity(page: Page, base_url: str) -> None:
    open_widget(page, base_url)
    page.evaluate("PmijChat.sendMessage('Which devices are offline?')")
    answer = page.locator("pmij-chat").locator(".msg.assistant").last
    expect(answer.locator(".activity")).to_contain_text("get offline devices", timeout=30000)
    expect(answer.locator("table")).to_be_visible(timeout=30000)


def test_widget_sanitizes_html(page: Page, base_url: str) -> None:
    open_widget(page, base_url)
    page.evaluate("window.__xss = 0")
    payload = '<img src=x onerror="window.__xss=1"> **hello** <script>window.__xss=1</script>'
    page.evaluate(f"PmijChat.sendMessage({payload!r})")
    widget = page.locator("pmij-chat")
    expect(widget.locator(".msg.user").last).to_contain_text("<img src=x")
    expect(widget.locator(".action-btn")).to_have_text("Send", timeout=30000)
    assert widget.locator(".msg img").count() == 0
    assert widget.locator(".msg script").count() == 0
    assert page.evaluate("window.__xss") == 0


def test_widget_keyboard_and_close(page: Page, base_url: str) -> None:
    open_widget(page, base_url)
    widget = page.locator("pmij-chat")
    widget.locator("textarea").focus()
    page.keyboard.press("Escape")
    expect(widget.locator(".panel")).not_to_have_class(re.compile("open"))
    expect(widget.locator(".launcher")).to_have_attribute("aria-expanded", "false")


def test_report_request_from_widget(page: Page, base_url: str) -> None:
    open_widget(page, base_url)
    page.evaluate("PmijChat.sendMessage('Generate a daily operations report for yesterday as excel')")
    attachment = page.locator("pmij-chat").locator(".attachment").last
    expect(attachment).to_contain_text("Daily Operations Report", timeout=30000)
    expect(attachment.locator("a", has_text="Download XLSX")).to_be_visible(timeout=90000)
