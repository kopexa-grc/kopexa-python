# Kopexa Python SDK

[![CI](https://github.com/kopexa-grc/kopexa-python/actions/workflows/ci.yml/badge.svg)](https://github.com/kopexa-grc/kopexa-python/actions/workflows/ci.yml)

Calls the [Kopexa](https://kopexa.com) API from Python. It signs in as your app,
renews tokens, respects rate limits and repeats failed calls where that is safe.

Python 3.12 or newer. In development: the interface may still change, and the
package is not on PyPI yet.

## Quick start

```python
from kopexa import Kopexa

with Kopexa(app_id="482913057", installation_id="...", private_key=pem) as kopexa:
    for asset in kopexa.assets.list("spaces/123"):
        print(asset["displayName"])
```

Keep one client and share it between threads. A script can use an API token
instead: `Kopexa(token="kpx_...")`.

Records are dictionaries with the field names of the API. Type checkers know
them all (`kopexa._generated.types`), and a misspelled field raises an error
before anything is sent.

## Sending many records

```python
results = kopexa.assets.batch_upsert("spaces/123", records)  # any iterable
for result in results:
    if result["outcome"] == "REJECTED":
        print(result["record"], result["rejection"])
```

Records are sent in calls of 200 while you iterate, so nothing happens until you
do. Sending the same records again is safe.

## Changing a record

```python
kopexa.assets.update(asset["name"], {"serial": "C02X", "location": None})
```

What is in the dictionary changes, `None` clears, everything else stays.

## Registering an app by link

Your app can register itself: it creates a key pair and sends a person to a link.
They confirm in Kopexa and come back with the ID of the new app. The private key
never leaves your app.

```python
from kopexa import (
    AppKey,
    AppManifest,
    install_link,
    new_state,
    read_installation,
    read_registration,
)

# 1. Send the person to Kopexa. Keep key.private_pem encrypted, state in the session.
key, state = AppKey.generate(), new_state()
link = AppManifest(
    name="NetBox",
    permissions={"assets": "write"},
    key=key,
    redirect_url="https://netbox.example.com/kopexa/registered",
    setup_url="https://netbox.example.com/kopexa/installed",
).link(state)

# 2. They return to redirect_url. Now they install the app in their spaces.
app_id = read_registration(request.META["QUERY_STRING"], state=state)
redirect(install_link(app_id))

# 3. They return to setup_url. Check that the installation is yours, then store it.
installation_id = read_installation(request.META["QUERY_STRING"])
with Kopexa(app_id=app_id, installation_id=installation_id, private_key=key) as kopexa:
    spaces = list(kopexa.spaces.list())  # show these for confirmation
```

## Errors

Every error is a `KopexaError`:

| Error | Meaning |
|---|---|
| `ConfigurationError`, `InvalidInputError` | Wrong settings or arguments. Nothing was sent. |
| `ConnectionError` | Kopexa could not be reached. Nothing was changed. |
| `UncertainError` | A write was sent, but its answer got lost. Look before sending it again. |
| `AuthenticationError` | The login is refused; `clock_skew` tells if the clock is to blame. |
| `PermissionDeniedError`, `NotFoundError`, `ConflictError`, `InvalidRequestError` | Kopexa refuses the call; see `code`, `reason` and `field`. |
| `RateLimitError` | The limit is used up for longer than `max_wait`; see `retry_after`. |
| `ServerError` | Kopexa failed, also after trying again. |

Reads, updates, deletes and batches are repeated after a lost connection. Creating
a single record is not, because that could create it twice.

If a batch run fails, `error.confirmed` says how many records were answered.

## Settings

| Argument | Default | |
|---|---|---|
| `timeout` | `(10, 60)` | Seconds to connect and to wait for an answer |
| `max_wait` | `120` | Seconds one call may wait for limits and between attempts |
| `max_attempts` | `4` | How often a failing call is tried |
| `proxies`, `ca_bundle` | environment | As for `requests` |

The logger `kopexa` writes one line per request at level `DEBUG`, without secrets.

## Contributing and security

See [CONTRIBUTING.md](CONTRIBUTING.md) and [SECURITY.md](SECURITY.md).
Licensed under [Apache-2.0](LICENSE).
