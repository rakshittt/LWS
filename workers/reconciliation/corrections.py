from lws.db import connect
from lws.billing.corrections import process_next
import os

if __name__ == "__main__":
    with connect(os.environ["LWS_FINANCE_DATABASE_URL"]) as db:
        while process_next(db):
            pass
