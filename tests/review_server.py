"""Disposable review server on target_test, for browser checks. target_app is never touched.

Do not run `make test` while it is up: both use target_test.

    docker compose run --rm -p 127.0.0.1:8001:8000 -e MR_ORIGIN=http://localhost:8001 \
      -e MR_APPROVER_TOKEN=<any throwaway value of 40+ characters> \
      --entrypoint python app tests/review_server.py --reset
"""

from pathlib import Path
import sys

sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(Path(__file__).resolve().parent)]

import uvicorn

from app.config import Settings
from app.controller import Controller
from app.db import Database
from app.store import Store
from app.web import create_app

if __name__ == "__main__":
    settings = Settings()
    store = Store(Database(settings))
    if "--reset" in sys.argv:
        from conftest import test_store

        test_store.__wrapped__(store)
    controller = Controller(store, "target_test")
    controller.recover()
    uvicorn.run(create_app(settings, controller=controller), host="0.0.0.0", port=8000, log_level="warning")
