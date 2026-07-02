"""
Script 1 of 2 — Xero webhook receiver.

Xero POSTs a small payload here whenever an invoice is created or updated.
The payload does NOT contain the invoice itself — only an `events` array of
ids. This script:
  1. Verifies the payload signature (required by Xero),
  2. Picks out the invoice CREATE / UPDATE events,
  3. Hands each one off to the processor (see `dispatch_invoice_event`),
  4. Responds 200 quickly (Xero expects a reply within ~5 seconds).

Run it with any WSGI server; for a quick local test:
    python webhook_listener.py         # dev server on $PORT (default 8000)
Then point a public URL (e.g. an ngrok tunnel) at it and register that URL as
your webhook delivery URL in the Xero developer portal.

------------------------------------------------------------------------------
ONE PLACE YOU WILL CUSTOMIZE (marked with `# >>> CUSTOMIZE`):
  dispatch_invoice_event() — how a received event reaches your processing.
------------------------------------------------------------------------------
"""

import os
import hmac
import base64
import hashlib
import logging
import threading

from flask import Flask, request

import process_invoice

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("webhook_listener")

app = Flask(__name__)

# The signing key is shown in the Xero developer portal for your webhook.
# It is different from your app's client secret.
WEBHOOK_SIGNING_KEY = os.environ.get("XERO_WEBHOOK_SIGNING_KEY", "")

# The path Xero will POST to. Register the full public URL (host + this path)
# as your webhook delivery URL in the Xero developer portal.
WEBHOOK_PATH = "/webhooks/xero"


def verify_signature(raw_body, signature_header):
    """Return True if the payload signature is valid.

    Xero signs the *raw* request body with HMAC-SHA256 using your webhook
    signing key, base64-encodes it, and sends it in the `x-xero-signature`
    header. We recompute it and compare in constant time.
    """
    if not signature_header:
        return False
    computed = base64.b64encode(
        hmac.new(WEBHOOK_SIGNING_KEY.encode("utf-8"), raw_body, hashlib.sha256).digest()
    ).decode("utf-8")
    return hmac.compare_digest(computed, signature_header)


# ---------------------------------------------------------------------------
# HAND-OFF SEAM
# ---------------------------------------------------------------------------
# >>> CUSTOMIZE: this is the single point where a verified event reaches your
# processing. Because Xero expects a 200 within ~5 seconds, you should NOT do
# the (slower) API work inline before responding.
#
# The default below runs the processor on a background thread so this request
# can return immediately. That is fine for a demo. In production you would
# typically hand the (tenant_id, invoice_id) to durable infrastructure and let
# a separate worker process it, for example:
#   - publish to a queue (SQS / Pub/Sub / RabbitMQ / Redis)
#   - insert a row into a "to process" table
#   - POST to an internal processing service
# Doing so also gives you retries and idempotency, which this demo omits.
def dispatch_invoice_event(tenant_id, invoice_id):
    def _run():
        try:
            process_invoice.process_invoice(tenant_id, invoice_id)
        except Exception:
            log.exception("Failed to process invoice %s", invoice_id)

    threading.Thread(target=_run, daemon=True).start()


@app.post(WEBHOOK_PATH)
def receive_webhook():
    # The signature is computed over the raw bytes, so read them BEFORE any
    # JSON parsing. `request.get_data()` returns the unmodified body.
    raw_body = request.get_data()

    if not verify_signature(raw_body, request.headers.get("x-xero-signature")):
        # Invalid signature. Returning 401 is also how Xero's one-time
        # "intent to receive" validation handshake is failed/passed: a valid
        # (even empty) payload returns 200, an invalid one returns 401.
        log.warning("Rejected webhook with invalid signature.")
        return "", 401

    payload = request.get_json(silent=True) or {}
    for event in payload.get("events", []):
        if (
            event.get("eventCategory") == "INVOICE"
            and event.get("eventType") in ("CREATE", "UPDATE")
        ):
            log.info(
                "Invoice %s event for invoice %s",
                event.get("eventType"),
                event.get("resourceId"),
            )
            dispatch_invoice_event(event.get("tenantId"), event.get("resourceId"))

    # Respond 200 promptly. (An empty `events` array — the validation
    # handshake — falls through to here and also returns 200.)
    return "", 200


if __name__ == "__main__":
    # Development server only. Behind a real deployment, run this `app` with a
    # production WSGI server (gunicorn/uwsgi) and terminate TLS in front of it.
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 8000)))
