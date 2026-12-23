"""Remove repeated supported claims from requests for additional information."""

from .qa_display import build_display_response
from .web_answer_options import option_key


def limit_additional_context(context, history):
    """A bare request for more stays inside the last answer's source chapters.

    This deliberately favors a stated evidence boundary over unrelated adjacent
    procedures. An explicit new requirement uses the unrestricted followup path.
    """
    scopes = history[-1].get("source_scopes", []) if history else []
    if not scopes:
        return context
    def same_scope(source):
        return any(source["source_file"] == scope["source_file"] and
                   ((scope["chapter"] and source.get("chapter") == scope["chapter"]) or
                    (not scope["chapter"] and scope["section"] and source.get("section") == scope["section"]))
                   for scope in scopes)
    return {eid: source for eid, source in context.items() if same_scope(source)}


def new_followup_claims(claims, history):
    previous = {option_key(text) for turn in history for text in turn.get("answered_facts", [])}
    return [claim for claim in claims if option_key(claim["text"]) not in previous]


def show_additional_information(result, history):
    previous = [option_key(text) for turn in history for text in turn.get("answered_facts", [])]
    claims = []
    repeated = 0
    for claim in result["claims"]:
        key = option_key(claim["text"])
        if any(key == text or (len(key) >= 12 and key in text) for text in previous):
            repeated += 1
        else:
            claims.append(claim)
    if repeated:
        result = {**result, **build_display_response(claims=claims, warnings=result["warnings"],
                                                   source_limits=result["missing_information"])}
        result["answer"] = "\n\n".join(claim["text"] + " " + " ".join(
            f'[{eid}]' for eid in dict.fromkeys(c["evidence_id"] for c in claim["citations"])) for claim in claims)
        result["reference_citations"] = result["citations"]
        result["validation_summary"] = {**result["validation_summary"], "accepted": len(claims), "repeated_omitted": repeated}
    result["evidence_status"] = {"answered": "ANSWERED", "partial": "PARTIAL", "insufficient": "INSUFFICIENT_EVIDENCE",
                                 "conflict": "VALIDATION_BLOCKED"}.get(result["status"], result.get("evidence_status"))
    if not result["claims"]:
        result["answer"] = "当前收录资料中，没有找到可在上次回答之外补充的明确规定。可以指明某项要求继续细问。"
        result["status"] = "insufficient"
        result["evidence_status"] = "INSUFFICIENT_EVIDENCE"
    return result
