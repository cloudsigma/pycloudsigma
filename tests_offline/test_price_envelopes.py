import json
import unittest
from decimal import Decimal
from unittest.mock import Mock

import requests

from cloudsigma import errors
from cloudsigma.resource import SubscriptionCalculator, Subscriptions


class PriceEnvelopeTests(unittest.TestCase):
    endpoint = 'https://fixture.invalid/api/2.0/'
    item = {'amount': 1, 'period': '30 days', 'resource': 'cpu'}

    def client(self, cls, body, status=200):
        resource = cls(api_endpoint=self.endpoint, username='fixture',
                       password='fixture', login_method='basic', retry_attempts=4)
        response = requests.Response()
        response.status_code = status
        response._content = body.encode()
        response.headers['X-REQUEST-ID'] = 'request-id'
        self.post = Mock(return_value=response)
        resource.c._session = Mock(post=self.post)
        return resource

    def check_wire(self, route, body):
        self.post.assert_called_once()
        args, kwargs = self.post.call_args
        self.assertEqual(args, (self.endpoint + route + '/',))
        self.assertEqual(json.loads(kwargs['data'], parse_float=Decimal), body)
        self.assertFalse(kwargs['allow_redirects'])
        return kwargs

    def test_quote_preserves_distinct_total_items_and_metadata(self):
        calculator = self.client(SubscriptionCalculator,
                                 '{"price":8,"objects":[{"price":3},{"price":6}],"currency":"USD"}')
        items = [self.item, dict(self.item, amount=2)]
        result = calculator.calculate_raw(items, {'detail': 1}, otp='123456')
        self.assertEqual(result, {'price': 8, 'objects': [{'price': 3}, {'price': 6}],
                                  'currency': 'USD'})
        kwargs = self.check_wire('subscriptioncalculator', {'objects': items})
        self.assertEqual(kwargs['params'], {'detail': 1})
        self.assertEqual(kwargs['headers']['OTP'], '123456')

    def test_purchase_preserves_zero_total_and_empty_list(self):
        subscriptions = self.client(Subscriptions, '{"price":0,"objects":[]}', 201)
        self.assertEqual(subscriptions.create_raw(self.item), {'price': 0, 'objects': []})
        self.check_wire('subscriptions', {'objects': [self.item]})

    def test_purchase_keeps_single_item_and_precise_numbers(self):
        subscriptions = self.client(Subscriptions,
            '{"price":1.0000000000000000001,"objects":[{"price":0.1234567890123456789}]}', 201)
        body = {'objects': [dict(self.item, amount=Decimal('1.0000000000000000001'))]}
        result = subscriptions.create_raw(body)
        self.assertEqual(result['price'], Decimal('1.0000000000000000001'))
        self.assertEqual(result['objects'], [{'price': Decimal('0.1234567890123456789')}])
        self.check_wire('subscriptions', body)

    def test_legacy_get_price_still_returns_item_float(self):
        calculator = self.client(SubscriptionCalculator, '{"price":2,"objects":[{"price":1.5}]}')
        price = calculator.get_price(1, '30 days', 'cpu')
        self.assertIsInstance(price, float)
        self.assertEqual(price, 1.5)
        self.check_wire('subscriptioncalculator', {'objects': [self.item]})

    def test_legacy_purchase_still_unwraps_item(self):
        subscriptions = self.client(Subscriptions, '{"price":2,"objects":[{"price":"1.20"}]}', 201)
        self.assertEqual(subscriptions.create(self.item), {'price': '1.20'})
        self.check_wire('subscriptions', {'objects': [self.item]})

    def test_purchase_errors_preserve_id_without_replay(self):
        for status, error in [(302, errors.ApiClientError), (400, errors.ClientError),
                              (429, errors.ClientError), (503, errors.ServerError)]:
            with self.subTest(status=status):
                subscriptions = self.client(Subscriptions, 'error', status)
                with self.assertRaises(error) as raised:
                    subscriptions.create_raw(self.item)
                self.assertEqual(raised.exception.request_id, 'request-id')
                self.assertEqual(raised.exception.status_code, status)
                self.check_wire('subscriptions', {'objects': [self.item]})

    def test_purchase_timeout_is_not_replayed(self):
        subscriptions = self.client(Subscriptions, '')
        self.post.side_effect = requests.Timeout()
        with self.assertRaises(requests.Timeout):
            subscriptions.create_raw(self.item)
        self.check_wire('subscriptions', {'objects': [self.item]})

    def test_malformed_quote_is_not_retried(self):
        calculator = self.client(SubscriptionCalculator, 'not JSON')
        with self.assertRaises(ValueError):
            calculator.calculate_raw(self.item)
        self.check_wire('subscriptioncalculator', {'objects': [self.item]})
