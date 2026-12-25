"""Bounded market work on the existing Mart Job, without a second schedule."""
import os
from time import monotonic


def run():
    from .market_screening import run_daily
    from .runtime import run_queued_analysis
    started = monotonic()
    screening = run_daily() if os.getenv("SCREENING_DATE", "").strip() else None
    stock_detail_pub = {"status": "disabled"}
    if os.getenv("MART_STOCK_DETAIL_PUB_ENABLED", "true").lower() == "true" and os.getenv("SCREENING_DATE", "").strip():
        try:
            from .stock_detail_pub import run_stock_detail_publications
            stock_detail_pub = run_stock_detail_publications()
        except Exception as error:
            stock_detail_pub = {"status": "unavailable", "error_code": type(error).__name__[:64]}
    ai_insight_v2 = {"status": "disabled"}
    # On-demand AI Assistant replaces scheduled batch LLM generation by default (2026-12-25).
    if os.getenv("MART_AI_INSIGHT_V2_ENABLED", "false").lower() == "true" and os.getenv("SCREENING_DATE", "").strip():
        prev_as_of = os.environ.get("INSIGHT_V2_AS_OF_DATE")
        try:
            if not (prev_as_of or "").strip():
                os.environ["INSIGHT_V2_AS_OF_DATE"] = os.environ["SCREENING_DATE"].strip()
            from .ai_insight_batch import run_ai_insight_v2_batch
            ai_insight_v2 = run_ai_insight_v2_batch()
        except Exception as error:
            ai_insight_v2 = {"status": "unavailable", "error_code": type(error).__name__[:64]}
        finally:
            if prev_as_of is None:
                os.environ.pop("INSIGHT_V2_AS_OF_DATE", None)
            else:
                os.environ["INSIGHT_V2_AS_OF_DATE"] = prev_as_of
    analyses = []
    # Do not hold a controller or create one Cloud Run execution per stock.
    for _ in range(8):
        if monotonic() - started >= 900:
            break
        result = run_queued_analysis()
        if not result.get("claimed"):
            if result.get("status") != "idle":
                raise RuntimeError("analysis queue returned an unclaimed non-idle state")
            break
        analyses.append(result)
        if result.get("status") != "succeeded":
            # Keep the durable retry/failed state visible and stop this bounded drain.
            break
    incomplete = any(item.get("status") != "succeeded" for item in analyses)
    tokens = int(ai_insight_v2.get("total_tokens", 0)) if isinstance(ai_insight_v2, dict) else 0
    return {"component": "intelligence-mart", "operation": "market-cycle",
            "status": "partial" if incomplete else "succeeded", "screening": screening,
            "stock_detail_pub": stock_detail_pub, "ai_insight_v2": ai_insight_v2,
            "analyses": analyses, "queue_drain_bounded": True, "llm_api_tokens": tokens}
