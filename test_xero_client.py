"""
Tests xero_client.py against simulated Xero API responses. Can't hit the
real Xero API without live credentials, so this proves the request/
response handling logic is correct: token refresh (and rotation),
contact matching, tax code resolution, and invoice payload assembly.

Run with: python3 test_xero_client.py
"""

import os
import json
import time
os.environ["XERO_CLIENT_ID"] = "test-client-id"

from unittest.mock import patch, MagicMock
from xero_client import XeroClient, XeroAPIError


def make_tokens_file(path="/tmp/test_xero_tokens.json"):
    with open(path, "w") as f:
        json.dump({
            "refresh_token": "initial-refresh-token",
            "tenants": {
                "Ghosh Medical Limited": "tenant-medical-123",
                "Ghosh Medical Aesthetics": "tenant-aesthetics-456",
                "GMG Pharmacy Limited": "tenant-pharmacy-789",
            }
        }, f)
    return path


def fake_response(status_code, json_data):
    resp = MagicMock()
    resp.status_code = status_code
    resp.json.return_value = json_data
    resp.text = json.dumps(json_data)
    return resp


print("=== Test 1: tenant_id_for_wallet resolves correctly ===")
tokens_path = make_tokens_file()
client = XeroClient(tokens_file=tokens_path)
assert client.tenant_id_for_wallet("medical") == "tenant-medical-123"
assert client.tenant_id_for_wallet("aesthetics") == "tenant-aesthetics-456"
assert client.tenant_id_for_wallet("pharmacy") == "tenant-pharmacy-789"
print("PASS: all 3 wallets resolve to the right tenant\n")

print("=== Test 2: token refresh persists the ROTATED refresh token ===")
client = XeroClient(tokens_file=tokens_path)
with patch("requests.post") as mock_post:
    mock_post.return_value = fake_response(200, {
        "access_token": "new-access-token",
        "refresh_token": "ROTATED-refresh-token",
        "expires_in": 1800,
    })
    client._ensure_access_token()
    assert client.access_token == "new-access-token"
    assert client.refresh_token == "ROTATED-refresh-token"
    with open(tokens_path) as f:
        saved = json.load(f)
    assert saved["refresh_token"] == "ROTATED-refresh-token", \
        "FAIL: rotated token wasn't saved to disk, next run would break"
    print("PASS: rotated refresh token correctly saved to disk\n")

print("=== Test 3: contact search finds existing, doesn't recreate ===")
client = XeroClient(tokens_file=tokens_path)
client.access_token = "fake-valid-token"
client.access_token_expires_at = time.time() + 1000
with patch("requests.get") as mock_get:
    mock_get.return_value = fake_response(200, {
        "Contacts": [{"ContactID": "existing-contact-id", "Name": "Kevin Mckenzie"}]
    })
    contact_id = client.find_or_create_contact("tenant-medical-123", "Kevin Mckenzie")
    assert contact_id == "existing-contact-id"
    print("PASS: existing contact reused, no duplicate created\n")

print("=== Test 4: contact search finds nothing, creates new ===")
client = XeroClient(tokens_file=tokens_path)
client.access_token = "fake-valid-token"
client.access_token_expires_at = time.time() + 1000
with patch("requests.get") as mock_get, patch("requests.post") as mock_post:
    mock_get.return_value = fake_response(200, {"Contacts": []})
    mock_post.return_value = fake_response(200, {
        "Contacts": [{"ContactID": "new-contact-id", "Name": "New Patient"}]
    })
    contact_id = client.find_or_create_contact("tenant-medical-123", "New Patient", "x@x.com")
    assert contact_id == "new-contact-id"
    print("PASS: new contact created when none existed\n")

print("=== Test 5: tax rate resolution, found ===")
client = XeroClient(tokens_file=tokens_path)
client.access_token = "fake-valid-token"
client.access_token_expires_at = time.time() + 1000
with patch("requests.get") as mock_get:
    mock_get.return_value = fake_response(200, {
        "TaxRates": [
            {"Name": "No VAT", "TaxType": "NONE"},
            {"Name": "20% (VAT on Income)", "TaxType": "OUTPUT2"},
        ]
    })
    code = client.get_tax_rate_code("tenant-medical-123", "No VAT")
    assert code == "NONE"
    print("PASS: 'No VAT' correctly resolved to real Xero code 'NONE'\n")

print("=== Test 6: tax rate resolution, NOT found, fails loudly (not silently) ===")
client = XeroClient(tokens_file=tokens_path)
client.access_token = "fake-valid-token"
client.access_token_expires_at = time.time() + 1000
with patch("requests.get") as mock_get:
    mock_get.return_value = fake_response(200, {
        "TaxRates": [{"Name": "No VAT", "TaxType": "NONE"}]
    })
    try:
        client.get_tax_rate_code("tenant-medical-123", "Some Made Up Tax Type")
        print("FAIL: should have raised an error")
    except XeroAPIError as e:
        assert "No tax rate named" in str(e)
        print(f"PASS: correctly refused to guess -> {e}\n")

print("=== Test 7: full create_invoice happy path, correct payload assembled ===")
client = XeroClient(tokens_file=tokens_path)
client.access_token = "fake-valid-token"
client.access_token_expires_at = time.time() + 1000
captured_payload = {}

def fake_get_side_effect(url, headers=None, params=None):
    if "Contacts" in url:
        return fake_response(200, {"Contacts": []})
    if "TaxRates" in url:
        return fake_response(200, {"TaxRates": [{"Name": "No VAT", "TaxType": "NONE"}]})
    raise AssertionError(f"unexpected GET {url}")

def fake_post_side_effect(url, headers=None, json=None):
    if "Contacts" in url:
        return fake_response(200, {"Contacts": [{"ContactID": "contact-abc"}]})
    if "Invoices" in url:
        captured_payload.update(json)
        return fake_response(200, {"Invoices": [{"InvoiceID": "inv-xyz-123"}]})
    raise AssertionError(f"unexpected POST {url}")

with patch("requests.get", side_effect=fake_get_side_effect), \
     patch("requests.post", side_effect=fake_post_side_effect):
    invoice_id = client.create_invoice(
        "medical",
        contact_name="Kevin Mckenzie", email="k@example.com",
        invoice_number="GMG-TEST", reference="GMG-TEST",
        date="2026-07-14", due_date="2026-07-14",
        line_items=[{"Description": "Mega C IV Drip", "Quantity": 1,
                      "UnitAmount": "315.00", "AccountCode": "200.1",
                      "TaxType": "No VAT"}],
    )
    assert invoice_id == "inv-xyz-123"
    xero_inv = captured_payload["Invoices"][0]
    assert xero_inv["Type"] == "ACCREC"
    assert xero_inv["Contact"]["ContactID"] == "contact-abc"
    assert xero_inv["LineItems"][0]["TaxType"] == "NONE", \
        "FAIL: human-readable tax name leaked into the API payload uncoded"
    assert xero_inv["LineItems"][0]["AccountCode"] == "200.1"
    print("PASS: full invoice payload correctly assembled, tax code "
          "properly resolved from 'No VAT' to 'NONE'\n")

print("ALL XERO CLIENT TESTS PASSED")
