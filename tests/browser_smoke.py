"""Optional real-browser smoke test against a running server.

pip install playwright
playwright install chromium
python -m tests.browser_smoke
"""
import argparse
import time
from playwright.sync_api import sync_playwright, expect

def main(base):
    with sync_playwright() as p:
        browser=p.chromium.launch()
        context=browser.new_context(viewport={"width":1440,"height":1000})
        page=context.new_page()
        errors=[]
        page.on("pageerror",lambda error:errors.append(str(error)))
        page.goto(base)
        expect(page.locator("#connText")).to_contain_text("connected",timeout=15000)
        expect(page.locator("#score")).not_to_have_text("–/–")
        expect(page.locator("#feed .feed-item").first).to_be_visible(timeout=10000)
        page.locator("#authBtn").click()
        page.locator("#signupTab").click()
        page.locator("#name").fill("Browser Fan")
        page.locator("#email").fill(f"browser-{time.time_ns()}@example.com")
        page.locator("#password").fill("browser-test-pass-123")
        page.locator("#authSubmit").click()
        expect(page.locator("#authBtn")).to_contain_text("Sign out",timeout=15000)
        # A simulator ball may lock the visible over during a request; retry on a fresh over.
        for _ in range(5):
            if page.locator("#predictBtn").inner_text()=="Prediction submitted":break
            if page.locator('[data-bucket="6-10"]').is_enabled():
                page.locator('[data-bucket="6-10"]').click()
                page.locator("#predictBtn").click()
                page.wait_for_timeout(600)
            else:page.wait_for_timeout(1000)
        expect(page.locator("#predictBtn")).to_have_text("Prediction submitted",timeout=6000)
        page.locator("#chatText").fill("Great cricket!")
        page.locator("#chatForm .send-btn").click()
        expect(page.locator("#chatList")).to_contain_text("Great cricket!",timeout=10000)
        page.locator('[data-question="Who is the top scorer?"]').click()
        expect(page.locator("#askAnswer")).to_contain_text("as of ball #",timeout=12000)
        page.locator("#showFullScore").click()
        expect(page.locator("#scoreDialog")).to_be_visible()
        page.locator("#closeScore").click()
        # Ensure service worker is installed, then verify offline score display.
        page.evaluate("navigator.serviceWorker.ready")
        context.set_offline(True)
        expect(page.locator("#connText")).to_contain_text("Offline",timeout=10000)
        page.reload()
        expect(page.locator("#score")).not_to_have_text("–/–")
        context.set_offline(False)
        expect(page.locator("#connText")).to_contain_text("connected",timeout=20000)
        mobile=browser.new_page(viewport={"width":390,"height":844},is_mobile=True,device_scale_factor=1,has_touch=True)
        mobile.goto(base)
        expect(mobile.locator("#score")).not_to_have_text("–/–",timeout=15000)
        assert mobile.evaluate("document.documentElement.scrollWidth <= window.innerWidth"),"Mobile horizontal overflow"
        assert not errors,errors
        print("PASS: browser signup, prediction, chat, grounded Q&A, scorecard, offline reload, reconnect and mobile layout.")
        browser.close()

if __name__=="__main__":
    parser=argparse.ArgumentParser();parser.add_argument("--base-url",default="http://127.0.0.1:8000");args=parser.parse_args()
    main(args.base_url)
