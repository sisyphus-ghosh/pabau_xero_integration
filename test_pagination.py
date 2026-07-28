"""
Simulates Pabau's real observed behaviour to prove get_all_invoices()
correctly pages through multiple pages instead of stopping too early,
and correctly detects broken pagination instead of looping forever.

Run with: python3 test_pagination.py
"""

import os
os.environ["PABAU_API_KEY"] = "test-key"

from unittest.mock import patch
from pabau_client import PabauClient


def fake_invoice(i):
    return {"details": {"id": i, "invoice_no": f"TEST-{i}"}}


def make_fake_get(total_invoices: int, page_size: int = 20):
    def fake_get(self, path, params=None):
        page = params.get("page", 1)
        start = (page - 1) * page_size
        end = min(start + page_size, total_invoices)
        batch = [fake_invoice(i) for i in range(start, end)]
        return {"success": True, "total": 20, "invoices": batch}  # total always misleading
    return fake_get


def test_case(total_invoices):
    with patch.object(PabauClient, "_get", make_fake_get(total_invoices)):
        client = PabauClient()
        invoices = client.get_all_invoices()
        assert len(invoices) == total_invoices, (
            f"FAIL: expected {total_invoices} invoices, got {len(invoices)}"
        )
        print(f"PASS: total_invoices={total_invoices} -> "
              f"fetched all {len(invoices)} correctly\n")


if __name__ == "__main__":
    print("Test 1: 13 invoices, 1 page (less than page size)")
    test_case(total_invoices=13)

    print("Test 2: 45 invoices, spans 3 pages (the case that was broken)")
    test_case(total_invoices=45)

    print("Test 3: exactly 20 invoices, exactly 1 full page")
    test_case(total_invoices=20)

    print("Test 4: 200 invoices, 10 pages")
    test_case(total_invoices=200)

    print("Test 5: broken pagination (page param ignored, same 20 every time)")
    def fake_get_broken(self, path, params=None):
        batch = [fake_invoice(i) for i in range(20)]
        return {"success": True, "total": 20, "invoices": batch}
    with patch.object(PabauClient, "_get", fake_get_broken):
        client = PabauClient()
        result = client.get_all_invoices()
        assert len(result) == 20, f"FAIL: expected exactly 20 (deduped), got {len(result)}"
        print(f"PASS: correctly detected broken pagination, stopped with "
              f"{len(result)} unique invoices (no infinite loop)\n")

    print("All pagination tests passed.")
