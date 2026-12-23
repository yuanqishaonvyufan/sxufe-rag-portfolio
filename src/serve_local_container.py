"""Run the loopback-published container and check dependencies without model calls."""

import argparse
import os
import sqlite3
from contextlib import closing
from pathlib import Path
from urllib.request import ProxyHandler, build_opener

def check_health():
    opener = build_opener(ProxyHandler({}))
    for name, url in (
        ("web", "http://127.0.0.1:8000/api/health"),
        ("milvus", os.environ["SXUFE_MILVUS_HEALTH_URL"]),
    ):
        try:
            with opener.open(url, timeout=2) as response:
                if response.status != 200:
                    raise ValueError("unexpected status")
        except (ValueError, OSError):
            raise SystemExit(f"{name} unavailable") from None
    from .postgres_store import configured_dsn, PostgresConversationStore
    if dsn := configured_dsn():
        try:
            PostgresConversationStore(dsn).health()
        except RuntimeError:
            raise SystemExit("conversation storage unavailable") from None
        return
    path = Path(os.environ["SXUFE_WEB_DATA"], "conversations.sqlite3")
    try:
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=1)) as db:
            db.execute("SELECT 1 FROM sessions LIMIT 1").fetchone()
    except sqlite3.Error:
        raise SystemExit("conversation storage unavailable") from None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    if parser.parse_args().check:
        check_health()
        return
    import uvicorn

    from .web import ROOT, create_app
    from .web_corpus import active_web_corpus
    from .web_rag import load_api_key

    load_api_key(ROOT)
    app = create_app(corpus=active_web_corpus(ROOT), production=True, follow_active=True)
    app.state.store.recover_interrupted()
    uvicorn.run(app, host="0.0.0.0", port=8000, workers=1, proxy_headers=False,
                  access_log=False, timeout_graceful_shutdown=480)


if __name__ == "__main__":
    main()
