"""
Thin wrapper around the Pabau API.

Auth: Pabau embeds the API key directly in the URL path
(https://api.oauth.pabau.com/{api_key}/invoices), not as a header.

The API key is read from the PABAU_API_KEY environment variable rather
than being hardcoded anywhere in this file or passed in plain text on
the command line, keep it out of shell history and out of anything that
might get pasted into a chat or a commit.

    In your .env file: PABAU_API_KEY=your-real-key-here
    python3 main.py --live

Confirmed real API params (from Pabau's own Postman docs) for the
invoices list endpoint: contact_id, user_id, inv_no, order_by. There is
NO date-range parameter, pulling by date means fetching and filtering
client-side, see get_invoices_since() below.

Also confirmed empirically against the live account: the `total` field
in list responses CANNOT be trusted, it's been observed reporting a
fixed value regardless of actual date range or account history size.
Pagination logic here never relies on it to decide when to stop.
"""

import os
import time
import requests
from dotenv import load_dotenv

load_dotenv()  # reads a .env file in the project root, if present

BASE_URL = "https://api.oauth.pabau.com"

_DEFAULT_PAGE_PARAM = "page"
_DEFAULT_LIMIT_PARAM = "limit"

MAX_RETRIES = 4
RETRY_BACKOFF_SECONDS = 2  # doubles each retry: 2s, 4s, 8s, 16s


class PabauAPIError(Exception):
    pass


class PabauClient:
    def __init__(self, api_key: str | None = None, base_url: str = BASE_URL):
        self.api_key = api_key or os.environ.get("PABAU_API_KEY")
        if not self.api_key:
            raise PabauAPIError(
                "No Pabau API key found. Set the PABAU_API_KEY environment "
                "variable (via .env), or pass api_key= explicitly."
            )
        self.base_url = base_url.rstrip("/")

    def _url(self, path: str) -> str:
        return f"{self.base_url}/{self.api_key}/{path.lstrip('/')}"

    def _get(self, path: str, params: dict | None = None) -> dict:
        url = self._url(path)
        last_error = None
        for attempt in range(1, MAX_RETRIES + 1):
            resp = requests.get(url, params=params, timeout=30)

            if resp.status_code == 200:
                return resp.json()

            if resp.status_code == 429:
                wait = RETRY_BACKOFF_SECONDS * (2 ** (attempt - 1))
                print(f"  [rate limited] waiting {wait}s before retry "
                      f"({attempt}/{MAX_RETRIES})...")
                time.sleep(wait)
                last_error = f"429 rate limited: {resp.text[:200]}"
                continue

            if resp.status_code >= 500:
                wait = RETRY_BACKOFF_SECONDS * (2 ** (attempt - 1))
                print(f"  [server error {resp.status_code}] retrying in "
                      f"{wait}s ({attempt}/{MAX_RETRIES})...")
                time.sleep(wait)
                last_error = f"{resp.status_code}: {resp.text[:200]}"
                continue

            raise PabauAPIError(
                f"Pabau API returned {resp.status_code} for {path}: "
                f"{resp.text[:500]}"
            )

        raise PabauAPIError(
            f"Pabau API request to {path} failed after {MAX_RETRIES} "
            f"retries. Last error: {last_error}"
        )

    def get_invoices_page(self, page: int = 1, limit: int = 20,
                           order_by: str = "last_updated",
                           **extra_params) -> dict:
        """One page of the invoices list. Confirmed real query params
        (from Pabau's own API docs): contact_id, user_id, inv_no,
        order_by. There is no date-range parameter on this endpoint."""
        params = {
            _DEFAULT_PAGE_PARAM: page,
            _DEFAULT_LIMIT_PARAM: limit,
            "order_by": order_by,
        }
        params.update(extra_params)
        return self._get("invoices", params=params)

    def get_all_invoices(self, limit: int = 20, max_pages: int = 500,
                          **extra_params) -> list[dict]:
        """Pages through the full invoices list.

        IMPORTANT: `total` in Pabau's response cannot be trusted as a
        signal for "you've fetched everything" (observed reporting a
        fixed value regardless of actual history size). We never stop
        based on it.

        Instead we stop when:
          - a page comes back completely empty, or
          - a page returns the exact same invoice IDs as the previous
            page, which means the `page` parameter isn't actually being
            respected by the API, rather than us having reached the
            real end of the data. This gets flagged loudly rather than
            looping uselessly or double-counting.
        `max_pages` is a hard safety cap so neither detection path can
        loop forever if something unexpected happens.
        """
        all_invoices = []
        page = 1
        previous_ids = None
        pagination_broken = False

        while page <= max_pages:
            data = self.get_invoices_page(page=page, limit=limit, **extra_params)
            batch = data.get("invoices", [])
            current_ids = {inv["details"]["id"] for inv in batch}

            print(f"  fetched page {page}: {len(batch)} invoices "
                  f"(reported total={data.get('total')}, "
                  f"running total {len(all_invoices) + len(batch)})")

            if not batch:
                break  # genuinely empty page, we've reached the real end

            if previous_ids is not None and current_ids == previous_ids:
                print(f"  STOPPING: page {page} returned the exact same "
                      f"invoices as page {page - 1}. The 'page' parameter "
                      f"isn't being respected by the API, pagination is "
                      f"not actually advancing past page 1. You're only "
                      f"getting the {len(batch)} most recent invoices, "
                      f"not full history. This needs the real pagination "
                      f"parameter name from Natalie or Pabau support.")
                pagination_broken = True
                break

            all_invoices.extend(batch)
            previous_ids = current_ids
            page += 1
        else:
            print(f"  WARNING: hit max_pages={max_pages} safety cap.")

        if pagination_broken:
            print(f"  Returning the {len(all_invoices)} invoices actually "
                  f"confirmed unique so far.")

        return all_invoices

    def get_invoices_since(self, since_date, limit: int = 20,
                            max_pages: int = 500, **extra_params) -> list[dict]:
        """Fetches invoices on or after `since_date` (a "YYYY-MM-DD"
        string or a date/datetime), stopping early once we're clearly
        past it, rather than fetching your entire history every time.

        Relies on invoices being returned mostly newest-first (the
        default with order_by='last_updated'). If an entire page comes
        back older than `since_date` AND the sort order looks strictly
        correct, we stop immediately, further pages will only be older.

        Real account data has shown the sort isn't always perfectly
        strict (occasional local reordering). If we detect that, we
        stop trusting the single-page shortcut and fall back to a
        heuristic: stop once we've seen ZERO_MATCH_STOP_THRESHOLD
        consecutive pages with zero matches. This is a practical
        tradeoff, not a mathematical guarantee, correct for a
        weekly/monthly bulk pull, not for a "must not miss a single
        stray backdated invoice" audit pull.
        """
        from datetime import datetime as _dt
        if isinstance(since_date, str):
            since_date = _dt.strptime(since_date, "%Y-%m-%d")

        def parse_date(inv):
            return _dt.strptime(inv["details"]["invoice_date"], "%d/%m/%Y %H:%M")

        matched = []
        page = 1
        previous_ids = None
        trust_sort_order = True
        consecutive_zero_match_pages = 0
        ZERO_MATCH_STOP_THRESHOLD = 15

        while page <= max_pages:
            data = self.get_invoices_page(page=page, limit=limit, **extra_params)
            batch = data.get("invoices", [])
            current_ids = {inv["details"]["id"] for inv in batch}

            if not batch:
                print(f"  page {page}: empty, reached the end of history.")
                break

            if previous_ids is not None and current_ids == previous_ids:
                print(f"  page {page}: identical to previous page, "
                      f"pagination isn't advancing, stopping here.")
                break

            dates = [parse_date(inv) for inv in batch]
            page_has_newer = any(d >= since_date for d in dates)
            page_all_older = all(d < since_date for d in dates)
            page_match_count = sum(1 for d in dates if d >= since_date)

            if trust_sort_order and dates != sorted(dates, reverse=True):
                print(f"  page {page}: invoices are NOT in the expected "
                      f"newest-first order, can't safely early-stop on a "
                      f"single all-older page anymore this run, falling "
                      f"back to a {ZERO_MATCH_STOP_THRESHOLD}-consecutive"
                      f"-zero-match-pages heuristic instead.")
                trust_sort_order = False

            matched.extend(inv for inv in batch if parse_date(inv) >= since_date)
            print(f"  page {page}: {len(batch)} invoices, dates "
                  f"{min(dates).date()} to {max(dates).date()}, "
                  f"{page_match_count} match so far "
                  f"(running total {len(matched)})")

            if trust_sort_order and page_all_older and not page_has_newer:
                print(f"  page {page}: entirely older than {since_date.date()}, "
                      f"stopping early (found {len(matched)} matching invoices "
                      f"across {page} pages instead of fetching full history).")
                break

            if not trust_sort_order:
                if page_match_count == 0:
                    consecutive_zero_match_pages += 1
                else:
                    consecutive_zero_match_pages = 0
                if consecutive_zero_match_pages >= ZERO_MATCH_STOP_THRESHOLD:
                    print(f"  page {page}: {ZERO_MATCH_STOP_THRESHOLD} "
                          f"consecutive pages with zero matches, stopping "
                          f"here (found {len(matched)} matching invoices "
                          f"across {page} pages). Note: since the data "
                          f"wasn't strictly sorted, there's a small chance "
                          f"a stray older-dated invoice further back would "
                          f"have matched, this is a practical tradeoff, "
                          f"not a guarantee.")
                    break

            previous_ids = current_ids
            page += 1
        else:
            print(f"  WARNING: hit max_pages={max_pages} safety cap.")

        return matched

    def get_client(self, contact_id: int) -> dict:
        return self._get(f"clients/{contact_id}")
