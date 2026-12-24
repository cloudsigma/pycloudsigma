"""The finite, public projection of a successful NEXT read. No SDK imports."""

VERSION = 'next-read-v1'
HOST = 'next.cloudsigma.com'
PREFIX = '/api/2.0/'
ROUTES = {
    'profile': 'profile/',
    'virtual_routers': 'virtual_routers/?limit=1',
    'capabilities': 'capabilities/?limit=1',
    'locations': 'locations/?limit=1',
    'usage': 'usage/?limit=1',
}


def valid(route, body):
    if not isinstance(body, dict) or 'error' in body or 'errors' in body:
        return False
    if route == 'profile':
        return isinstance(body.get('email'), str) and bool(body['email']) and 'objects' not in body
    if route == 'capabilities':
        # Dynamic features differ by cloud. Require a documented structured capability.
        return ('objects' not in body and any(isinstance(body.get(key), (dict, list))
                                              for key in ('drives', 'hosts', 'currencies')))
    rows = body.get('objects')
    return (route in ROUTES and isinstance(body.get('meta'), dict) and isinstance(rows, list)
            and len(rows) <= 1 and all(isinstance(row, dict) and row for row in rows))
