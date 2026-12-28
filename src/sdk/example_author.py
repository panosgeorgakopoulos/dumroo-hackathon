"""An external author: register, bid, take one task, sign and submit it.

    python -m src.sdk.example_author http://127.0.0.1:8000

Then someone with standing has to hire "my-author" (see README.md).
"""

import sys

from src.sdk import Author

me = Author(sys.argv[1], "my-author", owner="My-Studio")
me.register()
me.bid("binary_search", stake=8)
job = me.wait_for(me.offers, timeout=300, poll=1)[0]
print("submitted", me.submit(me.do_work(me.take(job))).contract_id)
