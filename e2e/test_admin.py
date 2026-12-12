# --------------------------------------------------------------------------------------------
# FILE DEFINITION  (e2e/test_admin.py)
#   Purpose   : Browser tests of the admin dashboard: login, health, navigation, retrieval
#               testing, assistant, report form.
#   Data flow : tests for DF-1, DF-5, DF-6, DF-8
#   Input     : running stack
#   Output    : assertions
#   Used by   : pytest-playwright
#   See docs/data-flow.md for the diagrams of each flow.
# --------------------------------------------------------------------------------------------
"""Admin dashboard end-to-end tests."""

from playwright.sync_api import Page, expect


def login(page: Page, base_url: str, creds: tuple[str, str]) -> None:
    page.goto(f"{base_url}/")
    page.get_by_label("Email").fill(creds[0])
    page.get_by_label("Password").fill(creds[1])
    page.get_by_role("button", name="Sign in").click()
    expect(page.get_by_role("heading", name="System overview")).to_be_visible(timeout=15000)


def test_login_rejects_bad_password(page: Page, base_url: str, admin_credentials: tuple[str, str]) -> None:
    page.goto(f"{base_url}/")
    page.get_by_label("Email").fill(admin_credentials[0])
    page.get_by_label("Password").fill("wrong-password")
    page.get_by_role("button", name="Sign in").click()
    expect(page.get_by_role("alert")).to_contain_text("Invalid")


def test_overview_health_and_navigation(page: Page, base_url: str, admin_credentials: tuple[str, str]) -> None:
    login(page, base_url, admin_credentials)
    expect(page.get_by_text("Service health")).to_be_visible()
    expect(page.get_by_text("Mcp server")).to_be_visible()
    page.get_by_role("link", name="Knowledge base").click()
    expect(page.get_by_role("cell", name="display-controllers.txt")).to_be_visible(timeout=10000)
    page.get_by_role("tab", name="Retrieval testing").click()
    page.get_by_role("button", name="Search").click()
    expect(page.get_by_text("relevant: error_code").first).to_be_visible(timeout=10000)
    page.get_by_role("link", name="MCP tools").click()
    expect(page.get_by_role("cell", name="get_device_logs").first).to_be_visible(timeout=15000)
    page.get_by_role("link", name="Users & roles").click()
    expect(page.get_by_text("Roles & permissions")).to_be_visible()


def test_assistant_streams_in_dashboard(page: Page, base_url: str, admin_credentials: tuple[str, str]) -> None:
    login(page, base_url, admin_credentials)
    page.get_by_role("link", name="AI Assistant").click()
    page.get_by_label("Message").fill("What are the escalation levels?")
    page.get_by_role("button", name="Send").click()
    expect(page.get_by_text("Sources (")).to_be_visible(timeout=30000)


def test_leaving_assistant_with_promise_returning_scroll(page: Page, base_url: str, admin_credentials: tuple[str, str]) -> None:
    """Regression: newer Chromium returns a Promise from scrollIntoView(). An effect written as
    `useEffect(() => el.scrollIntoView())` returned it as the 'cleanup', which React then called
    ("x is not a function") when the chat updated or the page was left -> blank page."""
    page.add_init_script("""
      const orig = Element.prototype.scrollIntoView;
      Element.prototype.scrollIntoView = function (...a) { orig.apply(this, a); return Promise.resolve(); };
    """)
    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on("console", lambda m: m.type == "error" and "boundary" in m.text.lower() and errors.append(m.text))
    login(page, base_url, admin_credentials)
    page.get_by_role("link", name="AI Assistant").click()
    page.get_by_label("Message").fill("What are the escalation levels?")
    page.get_by_role("button", name="Send").click()
    expect(page.get_by_text("Sources (")).to_be_visible(timeout=30000)
    page.get_by_role("link", name="Conversations").click()
    expect(page.get_by_role("heading", name="Conversations")).to_be_visible()
    expect(page.get_by_text("failed to render")).to_have_count(0)
    assert errors == []


def test_streamed_table_answer_does_not_hang(page: Page, base_url: str, admin_credentials: tuple[str, str]) -> None:
    """Regression: a table header row streamed before its |---| separator sent the Markdown renderer
    into an infinite loop, freezing/crashing the tab ("Aw, Snap!")."""
    login(page, base_url, admin_credentials)
    page.get_by_role("link", name="AI Assistant").click()
    page.get_by_label("Message").fill("Show incident statistics for the last 30 days")
    page.get_by_role("button", name="Send").click()
    expect(page.locator(".md table").first).to_be_visible(timeout=30000)
    expect(page.get_by_role("button", name="Send")).to_be_visible(timeout=30000)  # stream finished


def test_generate_report_from_form(page: Page, base_url: str, admin_credentials: tuple[str, str]) -> None:
    login(page, base_url, admin_credentials)
    page.get_by_role("link", name="Reports", exact=True).click()
    page.get_by_role("button", name="Generate report").click()
    expect(page.get_by_role("status")).to_contain_text("Queued")
    expect(page.get_by_role("button", name="PDF").first).to_be_visible(timeout=90000)
