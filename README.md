# CloudSigma Python SDK

Use `cloudsigma` to manage servers, drives, networks and subscriptions through
[CloudSigma API 2.0](https://docs.cloudsigma.com/en/latest/). This guide covers
**SDK 3.1.3**. The API version in URLs stays `2.0`.

[What's new](https://github.com/cloudsigma/pycloudsigma/blob/master/CHANGELOG.md) ·
[Moving from 2.x](https://github.com/cloudsigma/pycloudsigma/blob/master/MIGRATION-3.md) ·
[Operation and method index](https://github.com/cloudsigma/pycloudsigma/blob/master/api_contract/operations.csv)

## SDK 3.1.3

This is a fresh packaging release of the 3.1.2 SDK source, with the same SDK
functionality and dependencies. It targets **CPython 3.10–3.14**. See the
[qualification steps](https://github.com/cloudsigma/pycloudsigma/blob/master/docs/packaging.md)
and [synthetic field checks](https://github.com/cloudsigma/pycloudsigma/blob/master/docs/field-contracts.md).
The 3.1.0 runtime additions remain: for state changes, issue the write once and use the
[readiness helper](https://github.com/cloudsigma/pycloudsigma/blob/master/docs/readiness.md)
with explicit GET predicates. Try the
[typed offline examples](https://github.com/cloudsigma/pycloudsigma/blob/master/examples/readiness_offline.py)
with a locally built wheel. Those 3.1.0 runtime additions are **not** in the v3.0.0 artifacts.
The [PyPI 3.1.3 files](https://pypi.org/project/cloudsigma/3.1.3/#files) match the wheel and source archive
on the [signed GitHub release](https://github.com/cloudsigma/pycloudsigma/releases/tag/v3.1.3).

## Install

Install the pinned release from PyPI in a fresh virtual environment with
CPython **3.10–3.14**. This example uses Python 3.12:

```sh
python3.12 -m venv .venv
. .venv/bin/activate
python -m pip install 'cloudsigma==3.1.3'
python -m pip check
python -c 'import cloudsigma; print(cloudsigma.__version__)'  # 3.1.3
```

To install the same wheel directly from GitHub, replace the `pip install` line
above with this command. pip checks the wheel against the included SHA-256 hash.

```sh
python -m pip install 'https://github.com/cloudsigma/pycloudsigma/releases/download/v3.1.3/cloudsigma-3.1.3-py3-none-any.whl#sha256=b3f5039bc357024d6a72d0a1f28b63e6a67573920cbb95eda517a768f3cedd44'
```

If upgrading from 2.x, review the [breaking changes](https://github.com/cloudsigma/pycloudsigma/blob/master/MIGRATION-3.md)
first, especially transport defaults and the removal of legacy routers.
For users of the historical PyPI 2.0.0 distribution, note that it is a legacy
2.x package, not SDK 3.1.3; do not use it as a v3 install or rollback path.

For a manual install, download the wheel or source archive and compare its
SHA-256 with the [release notes](https://github.com/cloudsigma/pycloudsigma/releases/tag/v3.1.3) before installing.
Use `python -m pip install ./cloudsigma-3.1.3-py3-none-any.whl` for the wheel or
`python -m pip install ./cloudsigma-3.1.3.tar.gz` to build from source.
See the [PyPI release history](https://pypi.org/project/cloudsigma/#history) for older versions.

To roll back from 3.1.3, use the verified 3.1.2 wheel from the
[3.1.2 GitHub release](https://github.com/cloudsigma/pycloudsigma/releases/tag/v3.1.2).
Verify its SHA-256, then install it in a fresh environment:

```sh
echo '8f4eb85b77a6a32ed68bc9e2c6afd1703a8c9037624f3643e63edffd792e60bf  cloudsigma-3.1.2-py3-none-any.whl' | sha256sum --check -
python3.12 -m venv .venv-3.1.2
. .venv-3.1.2/bin/activate
python -m pip install ./cloudsigma-3.1.2-py3-none-any.whl
python -m pip check
python -c 'import cloudsigma; print(cloudsigma.__version__)'  # 3.1.2
```

The older 3.0.0 release supports CPython 3.10–3.12 only; do not use that
wheel on 3.13 or 3.14.

An unpinned install may select a different version. For a source build, see
[packaging](https://github.com/cloudsigma/pycloudsigma/blob/master/docs/packaging.md).

## Read one page of servers

Choose a trusted HTTPS endpoint for your location (for example `zrh` for
Zürich or `fra` for Frankfurt). The example prompts for credentials and
makes a read request. It prints a count, not account or server details.

```python
from getpass import getpass
from cloudsigma.resource import Server

servers = Server(api_endpoint="https://zrh.cloudsigma.com/api/2.0/",
                 login_method="basic", username=input("Account email: "),
                 password=getpass(), timeout=(5, 15))
page = servers.list_raw(query_params={"limit": 10, "offset": 0})
print(len(page["objects"]))
```

For repeated use, `Server()` reads defaults from `~/.cloudsigma.conf` or the
file named by `CLOUDSIGMA_CONFIG` **before import**. Create a private file
(mode `0600` on POSIX) before filling in these placeholders. Never commit it.
`ws_endpoint` is for WebSocket clients only.

```ini
api_endpoint = https://zrh.cloudsigma.com/api/2.0/
ws_endpoint = wss://direct.zrh.cloudsigma.com/websocket
username = <account-email>
password = <password>
```

`list()` and `list_detail()` return objects; their `_raw` variants keep the
whole decoded envelope. All four request one page and default to `limit=0`
(all results). For bounded traversal, reuse `servers` above:

```python
for page in servers.iter_pages(limit=25, max_pages=10):
    print(len(page["objects"]))
```

Use `iter_items()` for individual objects. Reaching the page cap with more
results raises `ApiClientError`, not a successful partial result. See
[filters, pagination, OPTIONS, service login checks and empty responses](https://github.com/cloudsigma/pycloudsigma/blob/master/docs/client.md).

## Before making changes

**Creating resources, uploading images, retaining snapshots and buying
subscriptions can incur charges.** Verify account, location, authorization
and pricing first. Record resource and operation IDs privately. A 202 means
accepted, not complete. Poll with a deadline and check for failure. If a
write times out, inspect state before deciding whether to submit it again.

- [Transport and authentication](https://github.com/cloudsigma/pycloudsigma/blob/master/docs/transport.md): one attempt by default. Opt into retries for ordinary GET reads only with `retry_attempts=3, retry_time_budget=30` (three total attempts, seconds). No automatic write recovery. Digest challenges can resend requests.
- [Create payloads](https://github.com/cloudsigma/pycloudsigma/blob/master/docs/resource-contracts.md): choose `create_definition()` for bare scheduler, snapshot, remote snapshot and modern router definitions. Legacy `create()` wraps objects.
- [Quotes and purchases](https://github.com/cloudsigma/pycloudsigma/blob/master/docs/price-envelopes.md): `SubscriptionCalculator.calculate_raw()` quotes; `Subscriptions.create_raw()` **purchases**. Both preserve totals and line items.

To test only the server definition, use a
[stopped server with no drives or NICs](https://github.com/cloudsigma/pycloudsigma/blob/master/docs/live-acceptance.md#testing-a-stopped-server-definition).
It still requires a one-use VNC password.

For a bootable test VM, use `Drive.create()` for a disk and `Server.create()` for a
server. Wait for the drive to become available. Attach its UUID in `drives`
with boot order and device channel, configure `nics` deliberately (public
DHCP can expose the VM), then review the full definition before `update()`.
Use a bootable image, not a blank disk, before `start()`. See the
[server definitions](https://docs.cloudsigma.com/en/latest/servers.html).

**Clean up even after partial failure.** Match IDs to resources you created.
Stop the server and confirm it is stopped, delete the test server without
recursive deletion, then remove disposable snapshots and detached drives by
UUID. Verify absence and review remaining IPs, VLANs and subscriptions
separately. Stopping a VM is not deletion or cancellation.

## Transfer drive images

- [Direct upload](https://github.com/cloudsigma/pycloudsigma/blob/master/docs/drive-upload.md): `DriveUpload.upload()` streams a raw image into a new drive. Check for a created drive after errors; no automatic retry or resume.
- [Chunk recovery and cancellation](https://github.com/cloudsigma/pycloudsigma/blob/master/docs/upload.md): `resumable_upload.Upload` probes after uncertain sends. The separate legacy `upload_client.CSUploader` uses chunk links.
- [Direct download](https://github.com/cloudsigma/pycloudsigma/blob/master/src/cloudsigma/drive_download.py): `DriveDownload.download()` needs a binary writer, `max_bytes` and `timeout`. Redirects are off by default. Protect partial output and discard it on failure; there is no range resume.

Inspect the legacy upload CLI without making an upload:

```sh
python -m cloudsigma.upload_client --help
```

For an authorized transfer, supply `-a` with the trusted HTTPS API base URL,
`-u` with your username, then the raw image path. Omit `-p` for a hidden
password prompt. The optional second positional argument is an initialized
drive UUID for resume; keep the image and chunk size unchanged. **Omitting
the UUID creates a drive.** Keep paths, progress logs and IDs private.

## Virtual routers

Use `cloudsigma.virtual_router.VirtualRouter` for **`/virtual_routers/`**.
Version 3 removes the legacy `/virtualrouters/` family and standalone
`/tunnels/` bindings. There are no aliases or automatic fallbacks. See the
[migration guide](https://github.com/cloudsigma/pycloudsigma/blob/master/MIGRATION-3.md#replacing-legacy-routers)
before porting existing integrations. Listing routers does not prove service availability.

| Task | Guide |
| --- | --- |
| Packages, resource profiles, capabilities, start/stop, subscription binding, HA status and reconciliation, revision-safe full saves | [Lifecycle](https://github.com/cloudsigma/pycloudsigma/blob/master/docs/virtual-router-lifecycle.md) |
| Read, add, edit or remove IPsec tunnels; check capabilities and status | [VPN](https://github.com/cloudsigma/pycloudsigma/blob/master/docs/virtual-router-vpn.md) |
| Configuration backups and restore, policy catalogue and six edits, NAT address forwarding, OpenVPN users, routing status, application catalogue and domain reports | [Scoped actions](https://github.com/cloudsigma/pycloudsigma/blob/master/docs/virtual-router-actions.md) |
| Reporting settings, summary, cursor-based events, CSV/NDJSON exports and private OpenVPN profile download | [Reports and downloads](https://github.com/cloudsigma/pycloudsigma/blob/master/docs/virtual-router-exports.md) |

## Guest metadata and examples

Inside a configured guest, [server context](https://docs.cloudsigma.com/en/latest/server_context.html)
uses `/dev/ttyS1`, not API credentials. Ask the administrator for appropriate
serial access (often the `dialout` group on Linux). Do not print the context.

```python
from cloudsigma.metadata import GetServerMetadata

context = GetServerMetadata().get()
public_key = context.get("meta", {}).get("ssh_public_key")
```

Verify the key and its source independently before granting access. The
[historical samples](https://github.com/cloudsigma/pycloudsigma/tree/master/samples)
include SSH key installation, WebSocket monitoring, snapshot creation and
purging. Review them before use: some print sensitive data, change access,
poll indefinitely or delete data. They are not the offline test suite.

## Verification

[Build and test an installed wheel](https://github.com/cloudsigma/pycloudsigma/blob/master/docs/packaging.md)
without provider credentials. The [API map](https://github.com/cloudsigma/pycloudsigma/blob/master/api_contract/README.md)
links documented operations to SDK methods, including inherited methods.
Offline tests check request and response behavior, not live availability or
permissions. The required [PR gate](https://github.com/cloudsigma/pycloudsigma/blob/master/docs/next-pr-gate.md)
pairs a synthetic run of the candidate SDK with independent read-only NEXT
checks from trusted `master` code. [Post-merge acceptance](https://github.com/cloudsigma/pycloudsigma/blob/master/docs/live-acceptance.md)
is separate and can create billable resources.
