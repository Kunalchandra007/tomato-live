import argparse
import hmac
import json
import os
import time
from uuid import uuid4

import httpx
from dotenv import load_dotenv

load_dotenv()


def signed(order_id, amount, event_id=None, timestamp=None):
    raw = json.dumps(
        {
            "id": event_id or str(uuid4()),
            "type": "payment.succeeded",
            "data": {"order_id": order_id, "amount": amount},
        }
    ).encode()
    stamp = str(timestamp if timestamp is not None else int(time.time()))
    secret = os.getenv("PAYMENT_WEBHOOK_SECRET", "whsec_aiopen_r2_test")
    signature = hmac.digest(secret.encode(), stamp.encode() + b"." + raw, "sha256").hex()
    return {
        "headers": {"Content-Type": "application/json", "X-Signature": f"t={stamp},v1={signature}"},
        "content": raw,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("order_id")
    parser.add_argument("amount", type=float)
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    args = parser.parse_args()
    response = httpx.post(
        args.base_url.rstrip("/") + "/api/payments/webhook", **signed(args.order_id, args.amount)
    )
    print(response.text)
    response.raise_for_status()
