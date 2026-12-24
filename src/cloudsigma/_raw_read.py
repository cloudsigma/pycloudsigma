"""Shared complete object responses for specialized readers."""
import copy
import json
from decimal import Decimal
from cloudsigma.generic import GenericClient


class _RawReadClient(GenericClient):
    def _login_session(self):
        # Login decoding is the inherited auth contract, not a resource response.
        self._decoding_login = True
        try:
            return super()._login_session()
        finally:
            self._decoding_login = False

    def _process_response(self, resp, return_list=False):
        if getattr(self, '_decoding_login', False) or resp.status_code != 200:
            return super()._process_response(resp, return_list)
        value = json.loads(resp.text, parse_float=Decimal)
        if type(value) is not dict:
            raise ValueError('response must be an object')
        return copy.deepcopy(value)
