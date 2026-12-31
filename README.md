# Kopexa Python SDK

[![CI](https://github.com/kopexa-grc/kopexa-python/actions/workflows/ci.yml/badge.svg)](https://github.com/kopexa-grc/kopexa-python/actions/workflows/ci.yml)

**[Documentation](https://developers.kopexa.com/guides/sdks/python/)**

Calls the [Kopexa](https://kopexa.com) API from Python. It signs in as your app,
renews tokens, respects rate limits and repeats failed calls where that is safe.

## Install

```bash
pip install kopexa
```

CPython and PyPy 3.12 or newer. Before version 1.0 the interface may still change.

## Example

```python
from kopexa import Kopexa

with Kopexa(app_id="482913057", installation_id="...", private_key=pem) as kopexa:
    for result in kopexa.assets.batch_upsert("spaces/123", records):
        if result["outcome"] == "UPSERT_OUTCOME_REJECTED":
            print(result["record"], result["rejection"])
```

`records` can be of any length. They are sent while you iterate, 200 at a time, and
sending the same ones again is safe.

## Webhooks

```python
from kopexa import Webhooks

webhooks = Webhooks(app_id="482913057")

event = webhooks.verify(request.body, request.headers)
print(event.type, event.resource)
```

`verify` checks the signature and the age of the message and loads Kopexa's public keys for
you. It raises `WebhookRefusedError` if the message isn't from Kopexa or not for your app, and
`WebhookUnavailableError` if the keys can't be loaded.

## Learn more

- [Quickstart](https://developers.kopexa.com/guides/quickstart/)
- [Create an app](https://developers.kopexa.com/apps/create/)
- [Register an app with a link](https://developers.kopexa.com/apps/register-with-a-link/)
- [Verify webhooks](https://developers.kopexa.com/apps/verify-webhooks/)
- [Errors and limits](https://developers.kopexa.com/guides/errors/)
- [API reference](https://developers.kopexa.com/reference/)

## Contributing and security

See [CONTRIBUTING.md](https://github.com/kopexa-grc/kopexa-python/blob/main/CONTRIBUTING.md)
and [SECURITY.md](https://github.com/kopexa-grc/kopexa-python/blob/main/SECURITY.md).
Licensed under [Apache-2.0](https://github.com/kopexa-grc/kopexa-python/blob/main/LICENSE).
