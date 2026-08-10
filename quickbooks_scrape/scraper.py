"""Browser-based QuickBooks receipt scraper using Playwright."""

import json
import re
from datetime import date, datetime
from pathlib import Path

from playwright.sync_api import sync_playwright, Page, Browser

QBO_LOGIN_URL = "https://accounts.intuit.com/app/sign-in?app_group=QBO"
QBO_RECEIPTS_URL = "https://qbo.intuit.com/app/receipts"
QBO_EXPENSES_URL = "https://qbo.intuit.com/app/expenses"

STATE_FILE = Path("browser_state.json")


class QuickBooksScraper:
    """Scrape receipts from QuickBooks Online via browser automation."""

    def __init__(self, headless: bool = False, use_chrome_profile: bool = False):
        self.headless = headless
        self.use_chrome_profile = use_chrome_profile
        self.playwright = None
        self.browser: Browser | None = None
        self.context = None
        self.page: Page | None = None

    def __enter__(self):
        self.playwright = sync_playwright().start()

        if self.use_chrome_profile:
            # Use existing Chrome profile - will have your logged-in sessions
            # NOTE: Chrome must be completely closed first
            import os
            chrome_path = self._find_chrome()
            user_data_dir = self._find_chrome_profile()

            print(f"Using Chrome profile: {user_data_dir}")
            print("NOTE: Please close all Chrome windows first!\n")

            self.context = self.playwright.chromium.launch_persistent_context(
                user_data_dir,
                headless=self.headless,
                executable_path=chrome_path,
                slow_mo=100,
            )
            self.page = self.context.pages[0] if self.context.pages else self.context.new_page()
        else:
            self.browser = self.playwright.chromium.launch(
                headless=self.headless,
                slow_mo=100,
            )

            # Load saved state if available
            if STATE_FILE.exists():
                self.context = self.browser.new_context(storage_state=str(STATE_FILE))
                print("Loaded saved session")
            else:
                self.context = self.browser.new_context()

            self.page = self.context.new_page()

        self.page.set_default_timeout(60000)
        return self

    def _find_chrome(self) -> str | None:
        """Find Chrome executable."""
        import shutil
        paths = [
            shutil.which("google-chrome"),
            shutil.which("google-chrome-stable"),
            shutil.which("chromium"),
            shutil.which("chromium-browser"),
            "/usr/bin/google-chrome",
            "/usr/bin/chromium",
        ]
        for p in paths:
            if p and Path(p).exists():
                return p
        return None

    def _find_chrome_profile(self) -> str:
        """Find Chrome user data directory."""
        import os
        home = Path.home()
        paths = [
            home / ".config/google-chrome",
            home / ".config/chromium",
            home / "snap/chromium/common/chromium",
        ]
        for p in paths:
            if p.exists():
                return str(p)
        # Fallback to a new profile
        return str(Path.cwd() / "chrome_profile")

    def __exit__(self, exc_type, exc_val, exc_tb):
        if self.context and self.use_chrome_profile:
            self.context.close()
        if self.browser:
            self.browser.close()
        if self.playwright:
            self.playwright.stop()

    def save_state(self):
        """Save browser state for future sessions."""
        if self.page:
            self.page.context.storage_state(path=str(STATE_FILE))
            print(f"Session saved to {STATE_FILE}")

    def login(self) -> bool:
        """Navigate to login and wait for user to authenticate."""
        print("Opening QuickBooks login...")
        self.page.goto(QBO_LOGIN_URL)

        # Check if already logged in
        try:
            self.page.wait_for_url("**/app/**", timeout=5000)
            print("Already logged in!")
            return True
        except:
            pass

        print("\n" + "=" * 50)
        print("Please log in to QuickBooks in the browser window.")
        print("Complete any 2FA if required.")
        print("=" * 50 + "\n")

        # Wait for successful login (URL changes to app)
        try:
            self.page.wait_for_url("**/app/**", timeout=300000)  # 5 min timeout
            print("Login successful!")
            self.save_state()
            return True
        except:
            print("Login timed out or failed")
            return False

    def is_logged_in(self) -> bool:
        """Check if we're logged into QuickBooks."""
        try:
            self.page.goto("https://qbo.intuit.com/app/homepage", timeout=10000)
            self.page.wait_for_load_state("networkidle", timeout=10000)
            return "app" in self.page.url and "sign-in" not in self.page.url
        except:
            return False

    def get_receipts(self, start_date: date | None = None, end_date: date | None = None) -> list[dict]:
        """Scrape receipt list from QuickBooks."""
        print("Navigating to receipts...")
        self.page.goto(QBO_RECEIPTS_URL)
        self.page.wait_for_load_state("networkidle")

        # Wait for receipt list to load
        self.page.wait_for_timeout(3000)

        receipts = []

        # Try to find receipt items in the UI
        # QuickBooks uses various selectors, we'll try common patterns
        receipt_selectors = [
            "[data-testid='receipt-item']",
            ".receipt-item",
            "[data-automation='receipt-row']",
            "table tbody tr",
            ".receiptList tr",
        ]

        for selector in receipt_selectors:
            items = self.page.query_selector_all(selector)
            if items:
                print(f"Found {len(items)} receipt items")
                break

        # If we can't find structured data, try to intercept API calls
        # QuickBooks frontend makes API calls we can capture
        print("Capturing receipt data from network requests...")
        receipts = self._capture_receipt_data(start_date, end_date)

        return receipts

    def _capture_receipt_data(self, start_date: date | None, end_date: date | None) -> list[dict]:
        """Capture receipt data by intercepting network requests."""
        receipts = []
        captured_data = []

        def handle_response(response):
            if "/receipts" in response.url or "/attachable" in response.url:
                try:
                    data = response.json()
                    captured_data.append(data)
                except:
                    pass

        self.page.on("response", handle_response)

        # Refresh to capture the API calls
        self.page.reload()
        self.page.wait_for_load_state("networkidle")
        self.page.wait_for_timeout(3000)

        # Also try expenses page which often has receipt attachments
        self.page.goto(QBO_EXPENSES_URL)
        self.page.wait_for_load_state("networkidle")
        self.page.wait_for_timeout(3000)

        # Process captured data
        for data in captured_data:
            if isinstance(data, dict):
                # Handle various response formats
                items = data.get("receipts", data.get("QueryResponse", {}).get("Attachable", []))
                if isinstance(items, list):
                    for item in items:
                        receipt = self._parse_receipt(item)
                        if receipt and self._in_date_range(receipt, start_date, end_date):
                            receipts.append(receipt)

        return receipts

    def _parse_receipt(self, item: dict) -> dict | None:
        """Parse receipt data from API response."""
        if not item:
            return None

        return {
            "id": item.get("id") or item.get("Id"),
            "filename": item.get("fileName") or item.get("FileName"),
            "content_type": item.get("contentType") or item.get("ContentType"),
            "size": item.get("size") or item.get("Size"),
            "created_date": item.get("createdDate") or item.get("MetaData", {}).get("CreateTime"),
            "upload_date": item.get("uploadedDate"),
            "note": item.get("note") or item.get("Note"),
            "download_url": item.get("downloadUrl") or item.get("TempDownloadUri"),
            "raw": item,
        }

    def _in_date_range(self, receipt: dict, start_date: date | None, end_date: date | None) -> bool:
        """Check if receipt is within date range."""
        date_str = receipt.get("created_date") or receipt.get("upload_date")
        if not date_str:
            return True  # Include if no date

        try:
            # Parse various date formats
            if "T" in str(date_str):
                receipt_date = datetime.fromisoformat(date_str.replace("Z", "+00:00")).date()
            else:
                receipt_date = datetime.strptime(str(date_str)[:10], "%Y-%m-%d").date()

            if start_date and receipt_date < start_date:
                return False
            if end_date and receipt_date > end_date:
                return False
            return True
        except:
            return True  # Include if date parsing fails

    def download_receipt(self, receipt: dict, output_dir: Path) -> Path | None:
        """Download a single receipt file."""
        download_url = receipt.get("download_url")
        if not download_url:
            # Try to get download URL by clicking on receipt
            return self._download_via_ui(receipt, output_dir)

        filename = receipt.get("filename") or f"receipt_{receipt['id']}"
        output_path = output_dir / filename

        try:
            # Use page to download (handles auth cookies)
            with self.page.expect_download() as download_info:
                self.page.evaluate(f"window.open('{download_url}')")
            download = download_info.value
            download.save_as(output_path)
            return output_path
        except Exception as e:
            print(f"Download failed: {e}")
            return None

    def _download_via_ui(self, receipt: dict, output_dir: Path) -> Path | None:
        """Download receipt by interacting with the UI."""
        # This is a fallback method
        receipt_id = receipt.get("id")
        if not receipt_id:
            return None

        filename = receipt.get("filename") or f"receipt_{receipt_id}"
        output_path = output_dir / filename

        try:
            # Navigate to receipt detail and find download button
            self.page.goto(f"https://qbo.intuit.com/app/receipt/{receipt_id}")
            self.page.wait_for_load_state("networkidle")

            # Look for download button
            download_btn = self.page.query_selector("[data-testid='download'], .download-btn, [aria-label*='download' i]")
            if download_btn:
                with self.page.expect_download() as download_info:
                    download_btn.click()
                download = download_info.value
                download.save_as(output_path)
                return output_path
        except Exception as e:
            print(f"UI download failed: {e}")

        return None

    def scrape_all_receipts(
        self,
        output_dir: Path,
        start_date: date | None = None,
        end_date: date | None = None,
    ) -> list[dict]:
        """Main method: scrape and download all receipts."""
        output_dir.mkdir(parents=True, exist_ok=True)
        files_dir = output_dir / "files"
        files_dir.mkdir(exist_ok=True)

        # Ensure we're logged in
        if not self.is_logged_in():
            if not self.login():
                raise RuntimeError("Failed to log in to QuickBooks")

        # Get receipt list
        print(f"\nFetching receipts", end="")
        if start_date:
            print(f" from {start_date}", end="")
        if end_date:
            print(f" to {end_date}", end="")
        print("...\n")

        receipts = self.get_receipts(start_date, end_date)
        print(f"Found {len(receipts)} receipts")

        if not receipts:
            print("No receipts found. Trying alternative method...")
            receipts = self._scrape_from_expenses(start_date, end_date)

        # Download each receipt
        results = []
        for i, receipt in enumerate(receipts, 1):
            filename = receipt.get("filename", f"receipt_{receipt.get('id', i)}")
            print(f"[{i}/{len(receipts)}] {filename}...", end=" ")

            downloaded_path = self.download_receipt(receipt, files_dir)

            result = {
                **receipt,
                "local_file": str(downloaded_path) if downloaded_path else None,
                "download_status": "ok" if downloaded_path else "failed",
            }
            results.append(result)

            print("OK" if downloaded_path else "FAILED")

        return results

    def _scrape_from_expenses(self, start_date: date | None, end_date: date | None) -> list[dict]:
        """Alternative: scrape receipts attached to expenses."""
        print("Checking expenses for attached receipts...")
        self.page.goto(QBO_EXPENSES_URL)
        self.page.wait_for_load_state("networkidle")
        self.page.wait_for_timeout(3000)

        # This will be enhanced based on actual QBO UI structure
        # For now, return empty and rely on network capture
        return []
