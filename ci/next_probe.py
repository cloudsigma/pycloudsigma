"""Run only from trusted master with python3 -I -S -B. No SDK, retries or redirects."""
import base64
import http.client
import json
import os
from pathlib import Path
import ssl
import sys
import time

if __name__ == '__main__':
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from ci.next_contract import HOST, PREFIX, ROUTES, VERSION, valid

MAX_BYTES = 1024 * 1024


def reject(*_):
    raise ValueError


def unique(pairs):
    body = dict(pairs)
    if len(body) != len(pairs):
        reject()
    return body


def read(route, auth):
    # Explicit hosted Ubuntu CA bundle; no proxies, netrc, cookies, SDK config,
    # SSL_CERT_FILE overrides or implicit redirect machinery.
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.load_verify_locations('/etc/ssl/certs/ca-certificates.crt')
    conn = http.client.HTTPSConnection(HOST, timeout=12, context=context)
    try:
        conn.request('GET', PREFIX + ROUTES[route], headers={
            'Authorization': auth, 'Accept': 'application/json', 'Connection': 'close'})
        response = conn.getresponse()
        if (response.status != 200 or response.getheader('Retry-After') is not None
                or response.getheader('X-RateLimit-Remaining', '').strip() == '0'
                or response.getheader('Content-Encoding', 'identity') != 'identity'
                or response.getheader('Content-Type', '').split(';')[0].strip().lower() != 'application/json'):
            return False
        data = response.read(MAX_BYTES + 1)
        length = response.getheader('Content-Length')
        if len(data) > MAX_BYTES or (length is not None and int(length) != len(data)):
            return False
        return valid(route, json.loads(data.decode('utf-8'), parse_constant=reject,
                                       object_pairs_hook=unique))
    finally:
        conn.close()


def main():
    route = 'configuration'
    try:
        user = os.environ.pop('CLOUDSIGMA_QA_USERNAME')
        password = os.environ.pop('CLOUDSIGMA_QA_PASSWORD')
        if not user.strip() or not password.strip() or ':' in user or not (user + password).isprintable():
            reject()
        auth = 'Basic ' + base64.b64encode(f'{user}:{password}'.encode('latin1')).decode('ascii')
        for route in ROUTES:
            if not read(route, auth):
                reject()
            print(route, '200 shape OK')
            time.sleep(1)
    except Exception:
        # Includes SSL, HTTP, authentication, rate limits and JSON errors. Neither
        # response data nor exception text is safe for Actions output.
        print(route, 'failed')
        return 1
    print(VERSION)
    return 0


if __name__ == '__main__':
    sys.exit(main())
