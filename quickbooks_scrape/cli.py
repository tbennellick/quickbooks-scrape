"""Command line interface for QuickBooks receipt scraper."""

import argparse
import csv
import json
import os
import sys
from datetime import datetime
from pathlib import Path

from dotenv import load_dotenv


def get_credentials() -> tuple[str, str]:
    """Get OAuth credentials from environment."""
    load_dotenv()

    client_id = os.getenv("QB_CLIENT_ID")
    client_secret = os.getenv("QB_CLIENT_SECRET")

    if not client_id or not client_secret:
        print("Error: QB_CLIENT_ID and QB_CLIENT_SECRET must be set.")
        print("Create a .env file with these values.")
        sys.exit(1)

    return client_id, client_secret


def cmd_auth(args):
    """Authorize with QuickBooks."""
    from .auth import authorize

    client_id, client_secret = get_credentials()
    redirect_uri = f"http://localhost:{args.port}/callback"
    authorize(client_id, client_secret, redirect_uri)


def cmd_download(args):
    """Download receipts and metadata."""
    from .api import QuickBooksClient, extract_metadata

    client_id, client_secret = get_credentials()

    start_date = None
    end_date = None

    if args.start:
        start_date = datetime.strptime(args.start, "%Y-%m-%d").date()
    if args.end:
        end_date = datetime.strptime(args.end, "%Y-%m-%d").date()

    output_dir = Path(args.output)
    output_dir.mkdir(parents=True, exist_ok=True)
    files_dir = output_dir / "files"
    files_dir.mkdir(exist_ok=True)

    print("Connecting to QuickBooks...")
    client = QuickBooksClient(client_id, client_secret, sandbox=args.sandbox)

    print(f"Fetching attachments", end="")
    if start_date:
        print(f" from {start_date}", end="")
    if end_date:
        print(f" to {end_date}", end="")
    print("...")

    attachables = client.get_attachables(start_date, end_date)
    print(f"Found {len(attachables)} attachments")

    if not attachables:
        print("No attachments found.")
        return

    # Build linked entity lookup
    print("Fetching linked transactions...")
    linked_entities = {}

    purchases = client.get_purchases(start_date, end_date)
    for p in purchases:
        key = f"Purchase_{p['Id']}"
        linked_entities[key] = {
            "date": p.get("TxnDate"),
            "total": p.get("TotalAmt"),
            "payment_type": p.get("PaymentType"),
            "account": p.get("AccountRef", {}).get("name"),
            "vendor": p.get("EntityRef", {}).get("name"),
            "memo": p.get("PrivateNote"),
        }

    bills = client.get_bills(start_date, end_date)
    for b in bills:
        key = f"Bill_{b['Id']}"
        linked_entities[key] = {
            "date": b.get("TxnDate"),
            "total": b.get("TotalAmt"),
            "due_date": b.get("DueDate"),
            "vendor": b.get("VendorRef", {}).get("name"),
            "memo": b.get("PrivateNote"),
        }

    # Download attachments
    all_metadata = []
    downloaded = 0
    failed = 0

    for i, attachable in enumerate(attachables, 1):
        filename = attachable.get("FileName", f"attachment_{attachable['Id']}")
        print(f"[{i}/{len(attachables)}] {filename}...", end=" ")

        metadata = extract_metadata(attachable, linked_entities)

        try:
            file_path = client.download_attachment(attachable, files_dir)

            if file_path:
                metadata["local_file"] = str(file_path)
                downloaded += 1
                print("OK")
            else:
                metadata["local_file"] = None
                metadata["download_error"] = "No download URL"
                failed += 1
                print("SKIP (no URL)")

        except Exception as e:
            metadata["local_file"] = None
            metadata["download_error"] = str(e)
            failed += 1
            print(f"FAIL ({e})")

        all_metadata.append(metadata)

    # Save JSON
    json_path = output_dir / "metadata.json"
    with open(json_path, "w") as f:
        json.dump(all_metadata, f, indent=2, default=str)

    # Save CSV
    csv_path = output_dir / "metadata.csv"
    if all_metadata:
        csv_rows = []
        for m in all_metadata:
            row = {
                "id": m["id"],
                "filename": m["filename"],
                "file_type": m["file_type"],
                "size_bytes": m["size_bytes"],
                "note": m["note"],
                "created_time": m["created_time"],
                "last_updated": m["last_updated"],
                "local_file": m.get("local_file"),
                "download_error": m.get("download_error"),
            }

            if m["linked_transactions"]:
                lt = m["linked_transactions"][0]
                row["linked_type"] = lt.get("type")
                row["linked_id"] = lt.get("id")
                if "details" in lt:
                    for k, v in lt["details"].items():
                        row[f"linked_{k}"] = v

            csv_rows.append(row)

        fieldnames = []
        for row in csv_rows:
            for k in row.keys():
                if k not in fieldnames:
                    fieldnames.append(k)

        with open(csv_path, "w", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=fieldnames)
            writer.writeheader()
            writer.writerows(csv_rows)

    print(f"\nComplete!")
    print(f"  Downloaded: {downloaded}")
    print(f"  Failed: {failed}")
    print(f"  Metadata: {json_path}")
    print(f"  CSV: {csv_path}")
    print(f"  Files: {files_dir}/")


def cmd_status(args):
    """Check authentication status."""
    from .auth import load_tokens

    tokens = load_tokens()

    if not tokens:
        print("Not authenticated. Run 'qb-scrape auth' first.")
        return

    print(f"Authenticated with QuickBooks")
    print(f"  Company ID: {tokens['realm_id']}")

    token = tokens.get("token", {})
    if "expires_at" in token:
        expires = datetime.fromtimestamp(token["expires_at"])
        print(f"  Token expires: {expires}")


def main():
    parser = argparse.ArgumentParser(
        description="Download receipts and metadata from QuickBooks Online"
    )
    subparsers = parser.add_subparsers(dest="command", help="Commands")

    # Auth command
    auth_parser = subparsers.add_parser("auth", help="Authorize with QuickBooks")
    auth_parser.add_argument(
        "--port", type=int, default=8080, help="Local port for OAuth callback (default: 8080)"
    )

    # Download command
    dl_parser = subparsers.add_parser("download", help="Download receipts")
    dl_parser.add_argument("--start", "-s", help="Start date (YYYY-MM-DD)")
    dl_parser.add_argument("--end", "-e", help="End date (YYYY-MM-DD)")
    dl_parser.add_argument(
        "--output", "-o", default="./receipts", help="Output directory (default: ./receipts)"
    )
    dl_parser.add_argument(
        "--sandbox", action="store_true", help="Use sandbox API (for development keys)"
    )

    # Status command
    subparsers.add_parser("status", help="Check authentication status")

    args = parser.parse_args()

    if args.command == "auth":
        cmd_auth(args)
    elif args.command == "download":
        cmd_download(args)
    elif args.command == "status":
        cmd_status(args)
    else:
        parser.print_help()


if __name__ == "__main__":
    main()
