"""Extraction strategy selector: rules | llm | hybrid, with graceful fallback.

If the LLM is unavailable (no key, outage, rate limit) the document is still
processed with the rules extractor and the invoice is flagged `LLM_FALLBACK`, so an
external outage never turns into failed jobs."""

from __future__ import annotations

import logging

from ..config import get_settings
from .base import ExtractionResult
from .fields import FieldRequest
from .llm import LLMError, extract_llm, merge_hybrid
from .rules import extract_rules

log = logging.getLogger(__name__)


def extract_text(text: str, request: FieldRequest | None = None) -> ExtractionResult:
    mode = get_settings().extractor
    request = request or FieldRequest()
    rules = extract_rules(text, request)
    if mode == "rules":
        return rules
    try:
        llm = extract_llm(text, request.specs)
    except LLMError as exc:
        log.warning("LLM extraction failed, using rules result: %s", exc)
        rules.notes.append("LLM_FALLBACK")
        return rules
    if mode == "llm":
        return llm
    return merge_hybrid(rules, llm)
