"""
Thin wrapper around the Xero Accounting API.

Auth model (confirmed against Xero's own docs): one app, one
authorization covering all 3 orgs, one refresh token, a `Xero-tenant-id`
header picks which org each call applies to. Run xero_authorize.py once
to generate xero_tokens.json before using this.

Refresh tokens ROTATE on every use, Xero issues a new one each time and
invalidates the old one. This client always saves the new refresh token
back to xero_tokens.json immediately after refreshing, losing a rotated
refresh token means having to re-run xero_authorize.py from scratch.
"""

import os
import json
import time
import requests
from dotenv import load_dotenv

from config import WALLET_CONFIG, XERO_INVOICE_STATUS

TOKENS_FILE = "xero_tokens.json"
TOKEN_URL = "https://identity.xero.com/connect/token"
API_BASE = "https://api.xero.com/api.xro/2.0"


class XeroAPIError(Exception):
    pass


class XeroClient:
    def __init__(self, client_id: str | None = None, tokens_file: str = TOKENS_FILE):
        load_dotenv()
        self.client_id = client_id or os.environ.get("XERO_CLIENT_ID")
        if not self.client_id:
            raise XeroAPIError(
                "No XERO_CLIENT_ID found, set it in .env (see xero_authorize.py)."
            )
        self.tokens_file = tokens_file
        self._load_tokens()
        self.access_token = None
        self.access_token_expires_at = 0

    def _load_tokens(self):
        try:
            with open(self.tokens_file, encoding="utf-8") as f:
                data = json.load(f)
        except FileNotFoundError:
            raise XeroAPIError(
                f"{self.tokens_file} not found. Run xero_authorize.py first "
                f"to connect your Xero organisations."
            )
        self.refresh_token = data["refresh_token"]
        self.tenants = data["tenants"]  # {"Ghosh Medical Limited": "tenant-id", ...}

    def _save_tokens(self):
        with open(self.tokens_file, "w", encoding="utf-8") as f:
            json.dump({"refresh_token": self.refresh_token, "tenants": self.tenants},
                       f, indent=2)

    def _ensure_access_token(self):
        if self.access_token and time.time() < self.access_token_expires_at - 60:
            return  # still valid, with a minute of buffer
        resp = requests.post(TOKEN_URL, data={
            "grant_type": "refresh_token",
            "client_id": self.client_id,
            "refresh_token": self.refresh_token,
        })
        if resp.status_code != 200:
            raise XeroAPIError(
                f"Token refresh failed ({resp.status_code}): {resp.text}. "
                f"If this says invalid_grant, the refresh token has expired "
                f"or rotated out from under you, run xero_authorize.py again."
            )
        data = resp.json()
        self.access_token = data["access_token"]
        self.access_token_expires_at = time.time() + data["expires_in"]
        self.refresh_token = data["refresh_token"]  # rotated, MUST persist
        self._save_tokens()

    def tenant_id_for_wallet(self, wallet: str) -> str:
        org_name = WALLET_CONFIG[wallet]["xero_org_name"]
        if org_name not in self.tenants:
            raise XeroAPIError(
                f"No connected Xero tenant found for {org_name!r}. "
                f"Connected tenants: {list(self.tenants.keys())}. "
                f"Run xero_authorize.py again and make sure this "
                f"organisation is ticked."
            )
        return self.tenants[org_name]

    def _headers(self, tenant_id: str) -> dict:
        self._ensure_access_token()
        return {
            "Authorization": f"Bearer {self.access_token}",
            "Xero-tenant-id": tenant_id,
            "Accept": "application/json",
            "Content-Type": "application/json",
        }

    def find_or_create_contact(self, tenant_id: str, name: str, email: str = "") -> str:
        """Returns a Xero ContactID, reusing an existing contact with
        this exact name if one exists, otherwise creates one."""
        name = name.strip() or "Unknown Client"
        search = requests.get(
            f"{API_BASE}/Contacts",
            headers=self._headers(tenant_id),
            params={"where": f'Name=="{name}"'},
        )
        if search.status_code != 200:
            raise XeroAPIError(f"Contact search failed: {search.status_code} {search.text}")
        existing = search.json().get("Contacts", [])
        if existing:
            return existing[0]["ContactID"]

        create = requests.post(
            f"{API_BASE}/Contacts",
            headers=self._headers(tenant_id),
            json={"Contacts": [{"Name": name, "EmailAddress": email}]},
        )
        if create.status_code not in (200, 201):
            raise XeroAPIError(f"Contact creation failed: {create.status_code} {create.text}")
        return create.json()["Contacts"][0]["ContactID"]

    def get_tax_rate_code(self, tenant_id: str, human_name: str) -> str:
        """Xero's API needs internal TaxType codes (e.g. 'OUTPUT2'), not
        the human-readable names ('20% (VAT on Income)') used in the CSV
        import UI. Rather than guess the code, look up this org's actual
        configured tax rates and match by name. Cached per tenant."""
        if not hasattr(self, "_tax_rate_cache"):
            self._tax_rate_cache = {}
        if tenant_id not in self._tax_rate_cache:
            resp = requests.get(f"{API_BASE}/TaxRates", headers=self._headers(tenant_id))
            if resp.status_code != 200:
                raise XeroAPIError(f"Fetching tax rates failed: {resp.status_code} {resp.text}")
            self._tax_rate_cache[tenant_id] = resp.json().get("TaxRates", [])

        for rate in self._tax_rate_cache[tenant_id]:
            if rate.get("Name", "").strip().lower() == human_name.strip().lower():
                return rate["TaxType"]

        available = [r.get("Name") for r in self._tax_rate_cache[tenant_id]]
        raise XeroAPIError(
            f"No tax rate named {human_name!r} found in this Xero org. "
            f"Available tax rate names: {available}. This needs a human "
            f"decision, not a guess, check config.py's "
            f"TAX_RATE_TO_XERO_TYPE mapping against what this org "
            f"actually has configured."
        )

    def create_invoice(self, wallet: str, *, contact_name: str, email: str,
                        invoice_number: str, reference: str, date: str,
                        due_date: str, line_items: list[dict],
                        status: str = XERO_INVOICE_STATUS) -> str:
        """line_items: list of {"Description", "Quantity", "UnitAmount",
        "AccountCode", "TaxType" (human-readable name, resolved to a
        real code here), "DiscountRate" (optional)}.
        Returns the Xero InvoiceID on success.
        """
        tenant_id = self.tenant_id_for_wallet(wallet)
        contact_id = self.find_or_create_contact(tenant_id, contact_name, email)

        resolved_items = []
        for item in line_items:
            resolved = dict(item)
            resolved["TaxType"] = self.get_tax_rate_code(tenant_id, item["TaxType"])
            resolved_items.append(resolved)

        payload = {
            "Invoices": [{
                "Type": "ACCREC",
                "Contact": {"ContactID": contact_id},
                "Date": date,
                "DueDate": due_date,
                "InvoiceNumber": invoice_number,
                "Reference": reference,
                "Status": status,
                "LineItems": resolved_items,
            }]
        }

        resp = requests.post(
            f"{API_BASE}/Invoices",
            headers=self._headers(tenant_id),
            json=payload,
        )
        if resp.status_code not in (200, 201):
            raise XeroAPIError(f"Invoice creation failed: {resp.status_code} {resp.text}")

        result = resp.json()
        invoice = result["Invoices"][0]
        if invoice.get("HasValidationErrors") or invoice.get("ValidationErrors"):
            raise XeroAPIError(
                f"Invoice {invoice_number!r} was rejected by Xero: "
                f"{invoice.get('ValidationErrors')}"
            )
        return invoice["InvoiceID"]
