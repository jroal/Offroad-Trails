import time

import requests

RETRYABLE_STATUS = {429, 500, 502, 503, 504}


def get_with_retry(url: str, attempts: int = 5, backoff_seconds: int = 20, **kwargs) -> requests.Response:
    """GET with retries on connection errors, timeouts, 429 and 5xx responses."""
    for attempt in range(1, attempts + 1):
        try:
            resp = requests.get(url, **kwargs)
            if resp.status_code in RETRYABLE_STATUS and attempt < attempts:
                print(f"GET {url} returned {resp.status_code} (attempt {attempt}), retrying")
                time.sleep(backoff_seconds * attempt)
                continue
            return resp
        except (requests.ConnectionError, requests.Timeout) as err:
            if attempt == attempts:
                raise
            print(f"GET {url} failed (attempt {attempt}): {err}, retrying")
            time.sleep(backoff_seconds * attempt)
    raise RuntimeError("unreachable")
