"""QuickBooks Online API client."""

import time
from datetime import date
from pathlib import Path

import requests
from requests_oauthlib import OAuth2Session

from .auth import TOKEN_URL, load_tokens, save_tokens

BASE_URL = "https://quickbooks.api.intuit.com"
SANDBOX_URL = "https://sandbox-quickbooks.api.intuit.com"


class QuickBooksClient:
    """QuickBooks Online API client."""

    def __init__(self, client_id: str, client_secret: str, sandbox: bool = False):
        self.client_id = client_id
        self.client_secret = client_secret
        self.base_url = SANDBOX_URL if sandbox else BASE_URL
        self.token_data = load_tokens()

        if not self.token_data:
            raise ValueError("No tokens found. Run 'qb-scrape auth' first.")

        self.realm_id = self.token_data["realm_id"]
        self._session = None

    @property
    def session(self) -> OAuth2Session:
        """Get authenticated session, refreshing token if needed."""
        if self._session is None:
            self._session = OAuth2Session(
                self.client_id,
                token=self.token_data["token"],
                auto_refresh_url=TOKEN_URL,
                auto_refresh_kwargs={
                    "client_id": self.client_id,
                    "client_secret": self.client_secret,
                },
                token_updater=self._token_updater,
            )
        return self._session

    def _token_updater(self, token):
        """Update stored tokens when refreshed."""
        self.token_data["token"] = token
        save_tokens(self.token_data)

    def _api_url(self, endpoint: str) -> str:
        """Build API URL."""
        return f"{self.base_url}/v3/company/{self.realm_id}/{endpoint}"

    def _request(self, method: str, endpoint: str, **kwargs) -> dict:
        """Make API request with retry logic."""
        url = self._api_url(endpoint)
        headers = {"Accept": "application/json"}

        for attempt in range(3):
            try:
                response = self.session.request(method, url, headers=headers, **kwargs)

                if response.status_code == 401:
                    self._session = None
                    continue

                response.raise_for_status()
                return response.json()

            except requests.exceptions.RequestException as e:
                if attempt == 2:
                    raise
                time.sleep(2 ** attempt)

    def query(self, query: str) -> dict:
        """Execute a query and return results."""
        response = self._request("GET", "query", params={"query": query})
        return response.get("QueryResponse", {})

    def get_attachables(self, start_date: date | None = None, end_date: date | None = None) -> list:
        """Get all attachable items (receipts/documents) within date range."""
        query = "SELECT * FROM Attachable"

        conditions = []
        if start_date:
            conditions.append(f"MetaData.CreateTime >= '{start_date.isoformat()}'")
        if end_date:
            conditions.append(f"MetaData.CreateTime <= '{end_date.isoformat()}T23:59:59'")

        if conditions:
            query += " WHERE " + " AND ".join(conditions)

        query += " MAXRESULTS 1000"

        response = self.query(query)
        return response.get("Attachable", [])

    def get_purchases(self, start_date: date | None = None, end_date: date | None = None) -> list:
        """Get purchases (expenses) within date range."""
        query = "SELECT * FROM Purchase"

        conditions = []
        if start_date:
            conditions.append(f"TxnDate >= '{start_date.isoformat()}'")
        if end_date:
            conditions.append(f"TxnDate <= '{end_date.isoformat()}'")

        if conditions:
            query += " WHERE " + " AND ".join(conditions)

        query += " MAXRESULTS 1000"

        response = self.query(query)
        return response.get("Purchase", [])

    def get_bills(self, start_date: date | None = None, end_date: date | None = None) -> list:
        """Get bills within date range."""
        query = "SELECT * FROM Bill"

        conditions = []
        if start_date:
            conditions.append(f"TxnDate >= '{start_date.isoformat()}'")
        if end_date:
            conditions.append(f"TxnDate <= '{end_date.isoformat()}'")

        if conditions:
            query += " WHERE " + " AND ".join(conditions)

        query += " MAXRESULTS 1000"

        response = self.query(query)
        return response.get("Bill", [])

    def get_attachable(self, attachable_id: str) -> dict:
        """Get a single attachable with download URL."""
        response = self._request("GET", f"attachable/{attachable_id}")
        return response.get("Attachable", {})

    def download_attachment(self, attachable: dict, output_dir: Path) -> Path | None:
        """Download an attachment file."""
        attachable_id = attachable.get("Id")

        # Get fresh download URL
        fresh = self.get_attachable(attachable_id)
        download_url = fresh.get("TempDownloadUri")

        if not download_url:
            return None

        filename = attachable.get("FileName", f"attachment_{attachable_id}")
        output_path = output_dir / filename

        response = requests.get(download_url, stream=True)
        response.raise_for_status()

        with open(output_path, "wb") as f:
            for chunk in response.iter_content(chunk_size=8192):
                f.write(chunk)

        return output_path


def extract_metadata(attachable: dict, linked_entities: dict = None) -> dict:
    """Extract metadata from an attachable for export."""
    metadata = {
        "id": attachable.get("Id"),
        "filename": attachable.get("FileName"),
        "file_type": attachable.get("ContentType"),
        "size_bytes": attachable.get("Size"),
        "note": attachable.get("Note"),
        "created_time": attachable.get("MetaData", {}).get("CreateTime"),
        "last_updated": attachable.get("MetaData", {}).get("LastUpdatedTime"),
        "linked_transactions": [],
    }

    for ref in attachable.get("AttachableRef", []):
        entity_ref = ref.get("EntityRef", {})
        linked = {
            "type": entity_ref.get("type"),
            "id": entity_ref.get("value"),
        }

        if linked_entities:
            key = f"{linked['type']}_{linked['id']}"
            if key in linked_entities:
                linked["details"] = linked_entities[key]

        metadata["linked_transactions"].append(linked)

    return metadata
