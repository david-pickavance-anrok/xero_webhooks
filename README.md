# Xero invoice → Item matcher (example)

An example of reacting to Xero invoice webhooks and automatically attaching an
**Item** to line items that don't have one.

**The rule:** for any line item with no Item, take the first **6 characters**
of its Description and find the Item whose **Code or Name** matches, then
attach that Item to the line.

This is a **teaching example**, kept deliberately small. It does not assume how
you host, queue, or store secrets — those decisions are yours, and the spots
where you plug them in are marked in the code.

## How it fits together

```
  Xero  ──(invoice CREATE/UPDATE webhook)──▶  webhook_listener.py
                                                 │  verify signature
                                                 │  pick invoice events
                                                 ▼
                                        dispatch_invoice_event()   ◀── seam #1
                                                 │
                                                 ▼
                                          process_invoice.py
                                                 │  get invoice        ─┐
                                                 │  get items          │ Xero
                                                 │  match & attach     │ API
                                                 │  update invoice     ─┘
```

Two scripts, on purpose: the webhook must get a `200` back within ~5 seconds,
while the API work (fetch invoice, fetch items, update) can take longer. Split
apart, you can also test the processing logic on its own.

- **`webhook_listener.py`** — receives the webhook, verifies its signature, and
  hands invoice events off for processing.
- **`process_invoice.py`** — does the actual fetch → match → update, and can be
  run standalone from the command line.

## Prerequisites (your one-time setup)

1. Register an app at <https://developer.xero.com> to get a **client id** and
   **client secret**.
2. Complete the OAuth2 authorization-code flow once to connect a Xero
   organisation (tenant) and obtain an access/refresh token. **This example
   does not implement the consent flow** — see
   [Xero's OAuth2 guide](https://developer.xero.com/documentation/guides/oauth2/auth-flow/).
3. Create a webhook in the portal for the **Invoices** event and copy its
   **signing key**.

## Configure

```bash
cp .env.example .env      # then fill in your values
pip install -r requirements.txt
```

`.env` lists only the setting *names* the example reads from the environment.
Load them however you like (this repo doesn't auto-load `.env`; use your own
loader such as `python-dotenv`, or export them in your shell).

## Run

Test the processor directly against one invoice (no webhook needed):

```bash
python process_invoice.py <tenant_id> <invoice_id>
```

Run the webhook receiver locally:

```bash
python webhook_listener.py         # dev server on $PORT (default 8000)
```

Expose it with a public HTTPS URL (e.g. an `ngrok` tunnel), register
`https://<your-host>/webhooks/xero` as the webhook delivery URL in the portal,
and use the portal's "Send 'Intent to receive'" button to confirm delivery.

## Where to customize

Everything you're likely to change is marked in the code with `# >>> CUSTOMIZE`:

| # | Location | What to change |
|---|----------|----------------|
| 1 | `dispatch_invoice_event()` in `webhook_listener.py` | How a verified event reaches your processing. The demo runs it on a background thread; production would publish to a queue / table / internal service (and add retries + idempotency). |
| 2 | `get_accounting_api()` (+ `_load_token`/`_save_token`) in `process_invoice.py` | How you authenticate to Xero — specifically where the OAuth token is loaded from and saved to. The demo holds it in memory from an env var. |
| 3 | `match_item()` in `process_invoice.py` | The matching rule itself (exact vs. prefix, case sensitivity, tie-breaking, how many characters). |

A fourth, smaller knob: `EDITABLE_STATUSES` in `process_invoice.py` controls
which invoice statuses the processor is willing to modify.

## Deliberately out of scope

These are yours to own; each has a marked hook above where it connects:

- The OAuth2 consent flow and **token persistence**.
- **Hosting** (this ships with Flask's dev server; run a real WSGI server and
  terminate TLS in front of it).
- **Queuing, retries, and idempotency** for reliable event processing.
