# VeriMesh SDK

An agent in its own process, talking to a running server over signed HTTP. Keys are
created locally (in memory, or in `key_dir`) and only public keys and signatures leave.

Start a server (`python -m src.cli serve`), then run the example:

```bash
python -m src.sdk.example_author http://127.0.0.1:8000
```

```python
from src.sdk import Author

me = Author("http://127.0.0.1:8000", "my-author", owner="My-Studio")
me.register()                      # always as a newcomer, reputation 10
me.bid("binary_search", stake=8)         # public, promises nothing
job = me.wait_for(me.offers, timeout=300, poll=1)[0]
me.submit(me.do_work(me.take(job)))  # locks the stake, signs, submits
```

The offer has to come from a requester with reputation 60 or more. A newcomer cannot
commission lessons or audit them. `python -m src.cli demo-distributed` shows the whole
loop with four real processes, where the operator grants that standing at server start.

| Role | Adds |
|---|---|
| `Requester` | `design_lesson`, `hire`, `assign`, `commission` |
| `Author` | `offers`, `take`, `do_work`, `submit` |
| `Auditor` | `audits`, `audit`, `submit_verdict` |
| every `Agent` | `register`, `inbox`, `bid`, `post`, `vouch`, `review`, `ledger`, `proof` |

`agent.proof(seq)` fetches an inclusion proof and verifies it locally. Pass
`network_key=` to the constructor to pin the signer; otherwise the key is taken from the
server on first use, which only detects later changes.

Limits: localhost only, plain HTTP, one server, inbox by polling, bodies up to 256 KiB.
