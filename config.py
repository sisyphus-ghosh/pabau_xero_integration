"""
Central configuration for the Pabau -> Xero sync.

Everything company-specific lives here so that the logic in the other
modules never has to hardcode "Ghosh Medical" style strings.
"""

# --------------------------------------------------------------------------
# Wallet identification
# --------------------------------------------------------------------------
# Pabau's `issuing_company` field is the reliable signal for which of the
# three companies an invoice belongs to (confirmed against real invoice
# data). `location` was tested and rejected, it does not vary
# consistently between companies. The invoice_no prefix (GMG/GMAL/GMGP)
# was also tested and found to sometimes DISAGREE with issuing_company
# on real invoices, so issuing_company is the authoritative source.
ISSUING_COMPANY_TO_WALLET = {
    "Ghosh Medical Limited": "medical",
    "Ghosh Medical Aesthetics": "aesthetics",
    "GMG Pharmacy Limited": "pharmacy",
}

# --------------------------------------------------------------------------
# Per-wallet Xero settings
# --------------------------------------------------------------------------
# default_account_code: confirmed with the accountant, 200.1 is used
# consistently across all three profiles for services AND for pharmacy
# products.
WALLET_CONFIG = {
    "medical": {
        "xero_org_name": "Ghosh Medical Limited",
        "default_account_code": "200.1",
        "branding_theme": "Standard",
    },
    "aesthetics": {
        "xero_org_name": "Ghosh Medical Aesthetics",
        "default_account_code": "200.1",
        "branding_theme": "Standard",
    },
    "pharmacy": {
        "xero_org_name": "GMG Pharmacy Limited",
        "default_account_code": "200.1",
        "branding_theme": "Standard",
    },
}

# --------------------------------------------------------------------------
# Tax mapping
# --------------------------------------------------------------------------
# Pabau line items carry a tax_rate array, e.g. [{"id":2015,"name":"Exempt","rate":0}]
# Map the numeric rate to the Xero TaxType NAME (human-readable, as used
# in Xero's UI and CSV import). NOTE: the direct Xero API needs internal
# codes (e.g. 'NONE', 'OUTPUT2') not these names, xero_client.py resolves
# the name to the real code via a live lookup against each org's actual
# configured tax rates rather than guessing, see get_tax_rate_code().
TAX_RATE_TO_XERO_TYPE = {
    0: "No VAT",
    20: "20% (VAT on Income)",
}
DEFAULT_TAX_TYPE = "No VAT"  # used when a line item has no tax_rate at all

# --------------------------------------------------------------------------
# Deposit / Money-on-Account handling
# --------------------------------------------------------------------------
# Invoices whose invoice_no starts with this prefix are deposits taken
# before the wallet is known (issuing_company is null on these).
DEPOSIT_INVOICE_NO_PREFIX = "ACC"

# The item_category Pabau uses for a deposit line item.
DEPOSIT_ITEM_CATEGORY = "on account"

# --------------------------------------------------------------------------
# Xero direct API settings (Phase 2: live writes)
# --------------------------------------------------------------------------
# DRAFT is the safe default: invoices get created automatically but sit
# in Xero for a human to glance at and approve before they hit the
# ledger. Switch to "AUTHORISED" only once you've watched a batch of
# DRAFT invoices come through correctly and trust the pipeline.
XERO_INVOICE_STATUS = "DRAFT"

# --------------------------------------------------------------------------
# Output
# --------------------------------------------------------------------------
CSV_COLUMNS = [
    "*ContactName", "EmailAddress",
    "POAddressLine1", "POAddressLine2", "POAddressLine3", "POAddressLine4",
    "POCity", "PORegion", "POPostalCode", "POCountry",
    "*InvoiceNumber", "Reference", "*InvoiceDate", "*DueDate", "Total",
    "InventoryItemCode", "*Description", "*Quantity", "*UnitAmount",
    "Discount", "*AccountCode", "*TaxType", "TaxAmount",
    "TrackingName1", "TrackingOption1", "TrackingName2", "TrackingOption2",
    "Currency", "BrandingTheme",
]
