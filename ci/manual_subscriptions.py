"""Local operator only. No default API activity. See docs/subscription-qa.md."""
import getpass
import logging
import os
from pathlib import Path
import pwd
import resource
import signal
import stat
import sys
import warnings


def private_pin(home):
    from ci.subscription_once import locked
    from ci.subscription_plan import need, uid
    from ci.subscription_campaign import CAMPAIGN
    directory = home / CAMPAIGN.pin_directory
    with locked(directory) as fd:
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
        with os.fdopen(os.open('qa-account.pin', flags, dir_fd=fd), 'rb') as pin:
            info = os.fstat(pin.fileno())
            need(stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid()
                 and stat.S_IMODE(info.st_mode) == 0o600 and info.st_nlink == 1)
            data = pin.read(38)
            need(len(data) in (36, 37))
            return uid(data.removesuffix(b'\n').decode('ascii'))


def main(args):
    if not args:
        print('Offline; no subscriptions requested. See docs/subscription-qa.md.')
        return 0
    if not (sys.flags.isolated and sys.flags.dont_write_bytecode and not sys.flags.optimize):
        return 1
    os.environ['CLOUDSIGMA_CONFIG'] = os.devnull
    logging.disable(logging.CRITICAL)
    warnings.simplefilter('error', getpass.GetPassWarning)
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    signal.alarm(300)
    from cloudsigma import conf
    from importlib.metadata import distribution
    installed = Path(conf.__file__).resolve()
    if ('site-packages' not in installed.parts or conf.CONFIG_LOCATION != os.devnull or conf.config
            or installed != distribution('cloudsigma').locate_file('cloudsigma/conf.py').resolve()):
        return 1
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from ci.subscription_campaign import CAMPAIGN
    from ci.subscription_plan import SKUS, fingerprint, money, need, project, uid
    from ci.subscription_operator import approved_step, candidates, reservation
    from ci.subscription_once import reconcile, run
    from ci.subscription_sdk import Next, manual
    manual()
    need(args in (['plan'], ['reconcile'])
         or (len(args) == 2 and args[0] in ('quote', 'once', 'reserve-view', 'purchase') and args[1] in SKUS))
    sku = args[1] if len(args) == 2 else None
    if args[0] == 'once':
        # Legacy unreserved dispatch must never be enabled.
        print('HOLD: a scoped, expiring reservation is required.')
        return 1

    def approve(intent):
        manual()
        digest = fingerprint(intent)
        print('NEXT', sku, 'one unit / one month, no renewal; EUR', intent['price'],
              'ceiling', intent['ceiling'], 'prior', intent['prior'], 'cap', intent['cap'],
              'start', intent['request']['start_time'], 'end', intent['end'], 'includes', intent['includes'])
        print('Exact account, inventory, quote and request digest:', digest)
        return input('Confirm exclusive custody; type the digest to authorize once: ')

    need(input('Dedicated NEXT account, exclusive custody, no concurrent jobs. Type NEXT: ') == 'NEXT')
    home = Path(pwd.getpwuid(os.geteuid()).pw_dir)
    directory = home / '.next-subscription-qa'
    account = private_pin(home)
    need(account == uid(getpass.getpass('Independent QA account UUID: ')))
    def reserve():
        manual()
        need(account == private_pin(home))
        return reservation(home / CAMPAIGN.pin_directory, account, sku)

    if args[0] == 'purchase':
        reserve()  # No credentials or requests without a matching, independent reservation.
    ceiling = getpass.getpass('Owner EUR ceiling for this one request: ') if args[0] == 'quote' else None
    if ceiling is not None:
        need(money(ceiling) >= money(str(CAMPAIGN.prices[sku])))
    auth = getpass.getpass('QA login: '), getpass.getpass('QA password: ')
    need(all(auth) and ':' not in auth[0])
    api = Next(auth, account)
    if args == ['reconcile']:
        print(*reconcile(api, directory))
        return 1
    if args[0] == 'reserve-view':
        # A reviewed snapshot is not a reservation. The coordinator must supply
        # separate authority; no file is written and no order can be created.
        from ci.subscription_once import journal, locked
        from ci.subscription_plan import classify, now
        with locked(directory) as fd:
            view = api.read()
            done, requests, _ = journal(fd, view)
            states = classify(view, project(view), now(), requests)
            bindings = candidates(view)
            need(sku not in done and sku not in bindings and states[sku] == 'missing')
            print('Unverified existing candidates:', sorted(bindings))
            print('Private review only:', sku, view.digest())
        return 0

    def activation_budget():
        # Only after the one send and durable acceptance. No extra pre-send time.
        signal.alarm(390)

    if args[0] == 'purchase':
        states, result = approved_step(api, directory, sku, confirm=approve, reserve=reserve,
                                       accepted=activation_budget)
    else:
        states, result = run(api, project, directory, sku=sku,
                             ceiling=str(CAMPAIGN.prices[sku]) if args[0] == 'quote' else None,
                             display=lambda key, price, end: print(key, 'EUR', price, 'end', end))
    for key, value in states.items():
        print(key, value)
    print(result)
    return int(result not in ('inventory', 'quoted', 'active'))


if __name__ == '__main__':
    try:
        result = main(sys.argv[1:])
    except (Exception, KeyboardInterrupt):
        print('HOLD: incomplete verification. Preserve private journal; do not retry.')
        result = 1
    sys.exit(result)
