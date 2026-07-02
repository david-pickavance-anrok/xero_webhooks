"""
Script 2 of 2 — Invoice processor.

Given a Xero tenant + invoice id, this:
  1. Fetches the invoice from the Xero Accounting API,
  2. For every line item that has NO Item attached, takes the first 6
     characters of the line's Description and finds the Item whose Code or
     Name matches, then attaches that Item (by setting the line's ItemCode),
  3. Writes the invoice back to Xero if anything changed.

It can be driven two ways:
  - imported and called by `webhook_listener.py` (see `dispatch_invoice_event`),
  - run directly from the command line to test one invoice:
        python process_invoice.py <tenant_id> <invoice_id>

------------------------------------------------------------------------------
THREE PLACES YOU WILL CUSTOMIZE (each is marked with `# >>> CUSTOMIZE`):
  1. get_accounting_api()  — how you authenticate to Xero (OAuth token storage)
  2. match_item()          — the rule for matching a Description to an Item
  3. is_editable()         — which invoice statuses you allow edits on
------------------------------------------------------------------------------
"""

import os
import sys
import logging

from xero_python.api_client import ApiClient, Configuration
from xero_python.api_client.oauth2 import OAuth2Token
from xero_python.accounting import AccountingApi, Invoice, Invoices, LineItem

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("process_invoice")

# How many leading characters of the Description to match on.
DESCRIPTION_MATCH_LENGTH = 6


# ---------------------------------------------------------------------------
# 1) AUTHENTICATION SEAM
# ---------------------------------------------------------------------------
# The Xero Accounting API uses OAuth2. Obtaining and refreshing tokens (the
# authorization-code consent flow, and where you persist the resulting token)
# is entirely YOUR setup — a database, a secrets manager, Redis, etc.
#
# To keep this example runnable, the token below is loaded once from an
# environment variable and held in memory. That is NOT suitable for
# production: real deployments must load the token from, and save the
# refreshed token back to, durable storage shared across processes.
#
# >>> CUSTOMIZE: replace `_load_token` / `_save_token` with your own storage.

_token_store = {}  # in-memory placeholder; replace with your real store.


def _load_token():
    """Return the current OAuth2 token as a dict, or None if not set."""
    if not _token_store and os.environ.get("XERO_ACCESS_TOKEN"):
        # Minimal token so the SDK can make calls. A real token dict also
        # carries refresh_token / expires_at so the SDK can auto-refresh.
        _token_store.update(
            {
                "access_token": os.environ["XERO_ACCESS_TOKEN"],
                "token_type": "Bearer",
                "refresh_token": os.environ.get("XERO_REFRESH_TOKEN"),
                "expires_at": float(os.environ.get("XERO_TOKEN_EXPIRES_AT", 0) or 0),
            }
        )
    return _token_store or None


def _save_token(token):
    """Persist a token the SDK has refreshed for us."""
    # >>> CUSTOMIZE: write `token` to your durable store here.
    _token_store.clear()
    _token_store.update(token)


def get_accounting_api():
    """Build an authenticated AccountingApi client.

    The client_id / client_secret come from the Xero app you register at
    https://developer.xero.com. See README for the one-time OAuth setup.
    """
    api_client = ApiClient(
        Configuration(
            oauth2_token=OAuth2Token(
                client_id=os.environ.get("XERO_CLIENT_ID", ""),
                client_secret=os.environ.get("XERO_CLIENT_SECRET", ""),
            )
        ),
        oauth2_token_getter=_load_token,
        oauth2_token_saver=_save_token,
    )
    return AccountingApi(api_client)


# ---------------------------------------------------------------------------
# 2) MATCHING RULE
# ---------------------------------------------------------------------------
# >>> CUSTOMIZE: this is the whole "which Item matches this line" decision.
def match_item(description, items):
    """Find the Item whose Code or Name matches the start of `description`.

    Default rule: take the first `DESCRIPTION_MATCH_LENGTH` characters of the
    description (case-insensitive) and return the first Item whose Code OR Name
    starts with that snippet.

    Common tweaks you might make here:
      - exact match instead of "starts with"
      - case-sensitive matching
      - match against Item.description as well
      - if multiple items match, decide how to break the tie / bail out
    """
    if not description:
        return None

    snippet = description[:DESCRIPTION_MATCH_LENGTH].strip().casefold()
    if not snippet:
        return None

    for item in items:
        code = (item.code or "").casefold()
        name = (item.name or "").casefold()
        if code.startswith(snippet) or name.startswith(snippet):
            return item
    return None


# ---------------------------------------------------------------------------
# 3) WHICH INVOICES MAY BE EDITED
# ---------------------------------------------------------------------------
# >>> CUSTOMIZE: Xero only lets you change line items on some statuses.
# DRAFT and SUBMITTED are always safe. AUTHORISED invoices can be updated with
# restrictions; PAID / VOIDED / DELETED cannot. Adjust to your policy.
EDITABLE_STATUSES = {"DRAFT", "SUBMITTED"}


def is_editable(invoice):
    status = getattr(invoice, "status", None)
    return str(status) in EDITABLE_STATUSES


# ---------------------------------------------------------------------------
# Core processing — you should not need to change this to change behaviour;
# the three seams above cover the expected customizations.
# ---------------------------------------------------------------------------
def process_invoice(tenant_id, invoice_id):
    """Fetch one invoice, attach Items to unmatched lines, save if changed."""
    api = get_accounting_api()

    invoice = api.get_invoice(tenant_id, invoice_id).invoices[0]
    log.info("Fetched invoice %s (status=%s)", invoice.invoice_id, invoice.status)

    if not is_editable(invoice):
        log.info("Invoice status %s is not editable — skipping.", invoice.status)
        return

    # Fetch the tenant's Items once and match against that list in memory.
    items = api.get_items(tenant_id).items or []
    log.info("Loaded %d Items to match against.", len(items))

    changed = False
    for line in invoice.line_items or []:
        # "Has no Item" == no ItemCode set on the line.
        if line.item_code:
            continue

        matched = match_item(line.description, items)
        if matched:
            line.item_code = matched.code
            changed = True
            log.info(
                "Matched line %r -> Item %s (%s)",
                (line.description or "")[:40],
                matched.code,
                matched.name,
            )
        else:
            log.info("No Item matched line %r", (line.description or "")[:40])

    if not changed:
        log.info("No lines updated — nothing to write back.")
        return

    # Xero replaces the invoice's line items on update, so send them all back.
    # Each existing line keeps its line_item_id so it is updated, not duplicated.
    update = Invoices(
        invoices=[Invoice(invoice_id=invoice.invoice_id, line_items=invoice.line_items)]
    )
    api.update_invoice(tenant_id, invoice_id, update)
    log.info("Updated invoice %s in Xero.", invoice_id)


if __name__ == "__main__":
    if len(sys.argv) != 3:
        print("Usage: python process_invoice.py <tenant_id> <invoice_id>")
        sys.exit(1)
    process_invoice(sys.argv[1], sys.argv[2])
