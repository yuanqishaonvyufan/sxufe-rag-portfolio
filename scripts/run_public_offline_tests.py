"""Execute only the public unit-test subset; deny all socket connections."""
import os
import unittest
from unittest.mock import patch

def main():
    env = {
        "DASHSCOPE_API_KEY": "", "SXUFE_ALLOW_LIVE_MILVUS": "0",
        "SXUFE_POSTGRES_DSN_FILE": "", "SXUFE_POSTGRES_DSN": "",
        "SXUFE_POSTGRES_NAMESPACE": "offline",
        "LANGSMITH_TRACING": "false", "LANGCHAIN_TRACING_V2": "false",
    }
    with patch.dict(os.environ, env), patch(
        "socket.socket.connect", side_effect=AssertionError("offline tests prohibit networking")
    ), patch(
        "socket.socket.connect_ex", side_effect=AssertionError("offline tests prohibit networking")
    ):
        suite = unittest.TestLoader().discover("tests")
        result = unittest.TextTestRunner(verbosity=1).run(suite)
    raise SystemExit(0 if result.wasSuccessful() else 1)

if __name__ == "__main__":
    main()
