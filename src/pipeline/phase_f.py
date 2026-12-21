"""
Phase F: LLM paper summarization.
"""

import json
import logging
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from datetime import datetime

from config import CFG, DATA_DIR, load_keywords
from common import (
    LLMCircuitBreaker,
    LLMServiceUnavailableError,
    format_error_for_record,
)
from db.database import FetchStatus
from processors.llm_summarize_deepseek import (
    DeepSeekPaperSummarizer, FormulaFixer, LLMContextLengthExceed,
)
from processors.paper_relevance import LLMAPICallError, LLMResponseParseError
from processors.prompt_explainer import render_summary_input
from processors.summary_schema import (
    SUMMARY_SCHEMA_VERSION,
    normalize_summary,
    summary_quality_issues,
    transform_summary_texts,
)

logger = logging.getLogger(__name__)


def _fix_summary_with_formula_fixer(
    summary: dict,
    doi: str,
    llm_config: dict,
    force: bool,
    circuit_breaker: LLMCircuitBreaker,
    max_repair_rounds: int = 1,
) -> tuple[str, int]:
    """Fix formula formatting in one normalized summary.

    Parameters
    ----------
    summary : dict
        Normalized structured summary.
    doi : str
        Paper DOI used in progress logs.
    llm_config : dict
        Dedicated FormulaFixer LLM configuration.
    force : bool
        Whether to send every non-empty text node to the fixer.
    circuit_breaker : LLMCircuitBreaker
        Circuit breaker shared by FormulaFixer workers.
    max_repair_rounds : int
        Maximum KaTeX-validation repair rounds for each text node.

    Returns
    -------
    tuple[str, int]
        JSON-encoded fixed summary and the number of changed text nodes.
    """
    fixer = FormulaFixer(
        llm_api_config=llm_config,
        force=force,
        max_repair_rounds=max_repair_rounds,
    )
    fixed_count = 0

    def fix_text(text, field_name):
        """Repair one summary text field and count changed values."""
        nonlocal fixed_count
        fixed = fixer.fix_text(
            text,
            field_name=field_name,
            circuit_breaker=circuit_breaker,
        )
        if fixed != text:
            fixed_count += 1
        return fixed

    logger.debug("FormulaFixer: [%s] 检查结构化总结字段", doi)
    fixed_summary = transform_summary_texts(summary, fix_text)
    return json.dumps(fixed_summary, ensure_ascii=False), fixed_count


def _summary_input(db, paper):
    """Read one article on the database thread when a worker is available."""
    text = ""
    if paper["mineru_output_dir"]:
        path = DATA_DIR / paper["mineru_output_dir"] / "full.md"
        try:
            text = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            pass
        except (OSError, UnicodeError):
            logger.warning("Cannot read fulltext file: %s", path)
    if not text.strip():
        text = db.get_summary_fulltext(paper["doi"])
    if not text.strip():
        return None
    return render_summary_input(paper["title"] or "", text)


def phase_f_llm_summary(db):
    """Generate structured summaries for relevant papers via DeepSeek API.

    Parameters
    ----------
    db : DatabaseClient
    """
    logger.info("--- Phase F: LLM summary ---")
    if CFG.SKIP_PHASE_F:
        logger.info("Phase F: SKIP_PHASE_F=True, skipping")
        return

    domain_config = load_keywords()
    if domain_config.get("scope_definition"):
        papers = db.get_pending_summary_papers(
            limit=CFG.MAX_PAPERS_PER_PHASE,
            lightweight=True,
            adjacent_since=CFG.REPORT_ADJACENT_OBSERVATION_SINCE,
        )
    else:
        # Keep the legacy fallback for installations without a scope file.
        papers = db.get_pendings("llm_summary_status", lightweight=True)
        if CFG.MAX_PAPERS_PER_PHASE:
            papers = papers[:CFG.MAX_PAPERS_PER_PHASE]
    if not papers:
        logger.info("Phase F: no pending papers")
        return

    summarizer = DeepSeekPaperSummarizer(llm_api_config=CFG.LLM_API_CONFIG_DICT_SUMM)
    formula_enabled = not CFG.SKIP_FORMULA_FIX

    max_workers = min(len(papers), CFG.LLM_CONCURRENT_MAX)
    formula_workers = 0
    logger.info(f"Phase F: {max_workers} concurrent workers")
    formula_executor = None
    formula_futures = {}
    formula_circuit_breaker = None
    if formula_enabled:
        formula_workers = min(len(papers), CFG.FORMULA_FIX_CONCURRENT_MAX)
        formula_executor = ThreadPoolExecutor(max_workers=formula_workers)
        formula_circuit_breaker = LLMCircuitBreaker(
            CFG.LLM_CIRCUIT_BREAKER_THRESHOLD,
        )
        logger.info(
            "Phase F FormulaFixer: %s concurrent workers, model=%s",
            formula_workers,
            CFG.LLM_API_CONFIG_DICT_FORMULA.get("model"),
        )
    success_count = 0
    circuit_breaker = LLMCircuitBreaker(CFG.LLM_CIRCUIT_BREAKER_THRESHOLD)

    try:
        with ThreadPoolExecutor(max_workers=max_workers) as executor:
            pending = iter(papers)
            futures = {}
            exhausted = False
            # Bound both queues even when formula repair lags behind summaries.
            capacity = max_workers + formula_workers
            while True:
                while (not exhausted and not circuit_breaker.is_open
                       and len(futures) < max_workers
                       and len(futures) + len(formula_futures) < capacity):
                    paper = next(pending, None)
                    if paper is None:
                        exhausted = True
                        break
                    doi = paper["doi"]
                    article_text = _summary_input(db, paper)
                    if not article_text:
                        logger.info("No MinerU text, skipping summary: %s", doi)
                        db.update_llm_summary_error(
                            doi, "No MinerU fulltext available",
                            FetchStatus.SKIPPED.value, str(datetime.now()),
                        )
                        continue
                    future = executor.submit(
                        summarizer.call_deepseek_api, article_text, CFG.SUMMARIES_PROMPT,
                        circuit_breaker,
                    )
                    futures[future] = doi
                    del article_text

                if not futures and not formula_futures:
                    break
                done, _ = wait(
                    [*futures, *formula_futures], return_when=FIRST_COMPLETED,
                )
                future = done.pop()
                if future in formula_futures:
                    doi, timestamp = formula_futures.pop(future)
                    try:
                        result_str, fixed_count = future.result()
                        if fixed_count:
                            logger.info(
                                "FormulaFixer: [%s] %s 个文本节点已修复",
                                doi,
                                fixed_count,
                            )
                        db.update_llm_summary(
                            doi, result_str, FetchStatus.SUCCESS.value, timestamp,
                        )
                        success_count += 1
                    except Exception as e:
                        logger.exception("FormulaFixer summary error [%s]", doi)
                        db.update_llm_summary_error(
                            doi, format_error_for_record(e), FetchStatus.FAILED.value, timestamp,
                        )
                    continue

                doi = futures.pop(future)
                timestamp = str(datetime.now())
                try:
                    result_str = future.result()
                    decoded_result = json.loads(result_str)
                    if not isinstance(decoded_result, dict):
                        raise LLMResponseParseError(
                            "LLM summary must be a JSON object"
                        )
                    if decoded_result.get("schema_version") != SUMMARY_SCHEMA_VERSION:
                        raise LLMResponseParseError(
                            f"Phase F requires summary schema v{SUMMARY_SCHEMA_VERSION}. "
                            "Check the active summary prompt.",
                        )
                    parsed = normalize_summary(decoded_result)
                    quality_issues = summary_quality_issues(parsed)
                    if quality_issues:
                        raise LLMResponseParseError(
                            "Summary content validation failed: "
                            + "; ".join(quality_issues),
                        )
                    if formula_executor is not None:
                        formula_future = formula_executor.submit(
                            _fix_summary_with_formula_fixer,
                            parsed,
                            doi,
                            CFG.LLM_API_CONFIG_DICT_FORMULA,
                            CFG.FORCE_FORMULA_FIX,
                            formula_circuit_breaker,
                            CFG.FORMULA_FIX_MAX_REPAIR_ROUNDS,
                        )
                        formula_futures[formula_future] = (doi, timestamp)
                    else:
                        db.update_llm_summary(
                            doi, json.dumps(parsed, ensure_ascii=False),
                            FetchStatus.SUCCESS.value, timestamp,
                        )
                        success_count += 1

                except (LLMAPICallError, LLMResponseParseError) as e:
                    if isinstance(e, LLMServiceUnavailableError) and circuit_breaker.is_open:
                        logger.warning("LLM circuit open; retaining pending summary: %s", doi)
                        continue
                    logger.warning(f"LLM summary API error [{doi}]: {e}")
                    db.update_llm_summary_error(
                        doi, format_error_for_record(e), FetchStatus.FAILED.value, timestamp,
                    )

                except LLMContextLengthExceed as e:
                    logger.warning(f"LLM context length exceeded [{doi}]: {e}")
                    db.update_llm_summary_error(
                        doi, format_error_for_record(e), FetchStatus.FAILED.value, timestamp,
                    )

                except json.JSONDecodeError as e:
                    logger.warning(f"LLM non-JSON response [{doi}]: {e}")
                    db.update_llm_summary_error(
                        doi, format_error_for_record(e), FetchStatus.FAILED.value, timestamp,
                    )

                except Exception as e:
                    logger.exception("LLM summary error [%s]", doi)
                    db.update_llm_summary_error(
                        doi, format_error_for_record(e), FetchStatus.FAILED.value, timestamp,
                    )

    finally:
        if formula_executor is not None:
            formula_executor.shutdown(wait=True)

    if circuit_breaker.is_open:
        logger.warning("Phase F circuit breaker opened; remaining papers will retry next run")
    logger.info(f"Phase F done: {success_count} summarized")
