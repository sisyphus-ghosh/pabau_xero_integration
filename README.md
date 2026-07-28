# Pabau -> Xero Invoice Sync

## What this does

Reads invoices from Pabau and either:
1. Writes Xero-import-ready CSVs (one per company), for manual review/import, or
2. With `--write-to-xero`, creates the invoices directly in Xero via the API (as DRAFT by default)

Routes each invoice to the correct company (Ghosh Medical / Ghosh Medical
Aesthetics / GMG Pharmacy) using Pabau's `issuing_company` field, handles
Money on Account deposits without double-counting revenue, and never
creates the same invoice twice even if run repeatedly on the same data.

## Setup

1. `python3 -m venv venv` then activate it
2. `pip install requests python-dotenv`
3. Copy `.env.example` to `.env`, fill in `PABAU_API_KEY`
4. Test: `python3 main.py sample_invoices.json` (should show 10 synced, 3 deposits, 1 allocated)
5. Test live Pabau: `python3 main.py --live`

### Only if you're ready to write directly to Xero:

6. Register an app at developer.xero.com/myapps, type "Mobile or desktop app", redirect URI `http://localhost:8080/callback`
7. Add the Client ID to `.env` as `XERO_CLIENT_ID`
8. Run `python3 xero_authorize.py` once, log in and tick **all 3 organisations**
9. Test: `python3 test_xero_client.py` (should show 7 passes, all mocked, no real API calls)
10. Try it for real: `python3 main.py --live --write-to-xero` (creates DRAFT invoices, safe to review before approving)

## Important: what's NOT automated yet

**Deposits (Money on Account) are never written to Xero**, in any mode.
They're tracked correctly in `sync_state.db` and matched against their
final invoice when it appears (visible in the log as "allocating
deposit X"), but nothing gets posted to Xero for the deposit itself yet.
This needs one more piece of information from the accountant: which
bank/account code a deposit should be recorded against as a Xero
Prepayment. Building that without a confirmed answer risks a real bad
posting, not worth guessing.

**Unroutable invoices** (no `issuing_company`, and not a deposit, this
has included membership/package auto-billing like Mounjaro/Ozempic
subscriptions, and credit notes) are written to `needs_review.csv`
rather than silently dropped or guessed at. Still needs a decision from
Natalie or the accountant on how these should be routed.

## Files

- `config.py` - wallet mapping, account codes, tax mapping, Xero invoice status default
- `pabau_client.py` - Pabau API: pagination (handles Pabau's unreliable `total` field), date-range fetching with an early-stop heuristic
- `xero_client.py` - Xero API: token refresh (handles rotation), contact matching, live tax-code resolution, invoice creation
- `xero_authorize.py` - one-time OAuth setup, run this before using `--write-to-xero`
- `sync_state.py` - SQLite state (idempotency + deposit matching)
- `classifier.py` - decides what to do with each invoice
- `csv_exporter.py` - builds both CSV rows and Xero API payloads from the same underlying transform
- `main.py` - orchestrates everything, run this
- `test_pagination.py`, `test_xero_client.py` - test suites, run these after any code change
- `sample_invoices.json` - real (sanitized) test data

## Usage

```
python3 main.py sample_invoices.json              # test against saved data
python3 main.py --live                             # live Pabau, recent invoices
python3 main.py --live --since 2026-06-14           # live Pabau, date range
python3 main.py --live --write-to-xero              # also create invoices in Xero
```

CSVs are always written regardless of mode, they're a free audit trail
even when writing directly to Xero.

## Security

- `.env` and `xero_tokens.json` are both gitignored, never commit either
- If your Pabau API key or Xero tokens are ever pasted somewhere shared (a chat, a screenshot, a public repo), regenerate them
- Xero refresh tokens rotate on every use, `xero_client.py` handles this automatically, but if `xero_tokens.json` ever gets out of sync (e.g. two processes refreshing at once), you'll need to re-run `xero_authorize.py`

## Before trusting this with real, unattended production data

1. Watch a batch of DRAFT invoices land correctly in Xero and get the accountant to check a sample against what they'd have entered manually
2. Resolve the deposit-to-Xero-prepayment account code question
3. Resolve the unroutable membership/credit-note cases
4. Only then consider switching `config.XERO_INVOICE_STATUS` to `"AUTHORISED"` and/or scheduling this to run unattended
