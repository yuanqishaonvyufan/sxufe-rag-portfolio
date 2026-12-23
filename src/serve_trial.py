"""Start the guarded trial on a separate loopback port."""

import os

import uvicorn

from .web import ROOT, create_app
from .web_trial import TrialAccess
from .web_corpus import active_web_corpus

RUNTIME = ROOT / "outputs/task06_remote"
PORT = 8016


def main():
    trial = TrialAccess(RUNTIME, os.environ.get("SXUFE_TRIAL_PASSWORD", ""))
    app = create_app(data_dir=RUNTIME, trial=trial, corpus=active_web_corpus(ROOT))
    trial.recover()
    uvicorn.run(app, host="127.0.0.1", port=PORT, proxy_headers=False, workers=1,
                log_level="warning", access_log=False)


if __name__ == "__main__":
    main()
