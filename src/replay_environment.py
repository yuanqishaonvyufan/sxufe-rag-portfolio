"""Distinguish frozen research inputs from an additive web-runtime dependency change.

Historical hashes remain untouched. Only the two environment manifest keys can
differ during an offline replay, and the pinned RAG libraries must still match.
Live request plans keep their own complete fingerprint checks.
"""

from importlib.metadata import version

RAG_VERSIONS = {
    "dashscope": "1.27.7", "pymilvus": "3.0.3", "pypdf": "6.21.4",
    "jieba": "0.42.1", "rank-bm25": "0.2.2",
}


def replay_inputs_match(current, historical):
    if current.keys() != historical.keys():
        return False
    changes = {name for name in current if current[name] != historical[name]}
    if not changes:
        return True
    if not changes <= {"pyproject.toml", "uv.lock"}:
        return False
    return all(version(name) == expected for name, expected in RAG_VERSIONS.items())
