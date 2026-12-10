import argparse
import json
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from uuid import uuid4

parser = argparse.ArgumentParser(description="Buy one item on the local SRE Store lab.")
parser.add_argument("product_id", type=int)
parser.add_argument("--port", type=int, default=8080)
args = parser.parse_args()

request_id = f"checkout-smoke-{uuid4().hex}"
headers = {"Content-Type": "application/json", "X-Request-ID": request_id}


def request(path, data=None):
    body = json.dumps(data).encode() if data is not None else None
    url = f"http://127.0.0.1:{args.port}{path}"
    try:
        with urlopen(Request(url, body, headers), timeout=3) as response:
            return response.status, json.load(response)
    except HTTPError as error:
        raise SystemExit(f"{path}: HTTP {error.code}, request_id={request_id}")
    except (OSError, ValueError) as error:
        raise SystemExit(f"{path}: {error}, request_id={request_id}")


name = "checkout-smoke"
_, session = request("/api/session", {"name": name})
headers.update({"X-User-Name": name, "X-Session-Token": session["token"]})
status, checkout = request("/api/orders", {"items": [{"product_id": args.product_id, "quantity": 1}]})
order = checkout.get("order", {})
if status != 200 or order.get("status") != "paid" or not order.get("id"):
    raise SystemExit(f"Checkout did not return a paid order, request_id={request_id}")

_, history = request("/api/orders")
if not any(item["id"] == order["id"] and item["status"] == "paid" for item in history):
    raise SystemExit(f"Paid order is missing from history, request_id={request_id}")
print(f"HTTP {status}, product={args.product_id}, paid order={order['id']} in history, request_id={request_id}")
