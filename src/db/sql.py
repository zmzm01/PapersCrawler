"""SQL expressions shared across workflow stages and WebUI queries."""

# The latest manual decision is an override, not an additional signal.  Keep
# the SQL fragments shared by summary/report queries so all downstream stages
# apply the same effective category semantics.
LATEST_RELEVANCE_REVIEW_CTE = """
WITH latest_relevance_review AS (
    SELECT review.*
    FROM relevance_reviews AS review
    INNER JOIN (
        SELECT doi, MAX(id) AS latest_id
        FROM relevance_reviews
        GROUP BY doi
    ) AS latest
      ON latest.doi = review.doi
     AND latest.latest_id = review.id
)
"""
EFFECTIVE_RELEVANCE_CATEGORY_SQL = """
CASE
    WHEN latest_relevance_review.id IS NOT NULL
        THEN latest_relevance_review.decision
    ELSE p.llm_relevance_category
END
"""
E2_SCREEN_ELIGIBLE_SQL = """
coalesce(article_filter, 'keep') = 'keep' AND
relevance_screen_status = 'success'
AND (relevance_screen_category IN ('A', 'B', 'C')
     OR (relevance_screen_category = 'D'
         AND lower(relevance_screen_confidence) = 'low'))
"""
LAST_ACCEPTED_SQL = """
(SELECT review.action FROM article_reviews AS review
 WHERE review.doi = papers.doi
   AND review.action IN ('accepted', 'keep', 'restore', 'exclude')
 ORDER BY review.id DESC LIMIT 1) = 'accepted'
"""

ACCEPTED_RECHECK_SQL = f"""
    article_filter IS NULL AND publisher_page_fetched_status IN ('pending', 'failed')
    AND mineru_parse_status IN ('pending', 'failed') AND mineru_pdf_manual = 0
    AND ({LAST_ACCEPTED_SQL})
"""

# A DOI landing page or a submitted preprint is not a published PDF.
# Only request the extra publisher check after the relevance screen passes.
PUBLICATION_CHECK_SQL = f"""
(
    ({ACCEPTED_RECHECK_SQL}) OR (
        publisher_page_fetched_status IN ('pending', 'failed')
        AND article_filter IS NULL AND mineru_pdf_manual = 0
        AND publisher = 'aps' AND mineru_parse_status = 'pending' AND ({E2_SCREEN_ELIGIBLE_SQL})
        AND cr_metadata_fetched_status = 'success'
        AND trim(coalesce(abstract, '')) <> ''
        AND trim(coalesce(page_url, '')) <> ''
        AND trim(coalesce(pdf_url, '')) = ''
        AND trim(coalesce(mineru_parse_error, '')) = ''
        AND NOT EXISTS (
            SELECT 1 FROM paper_fulltext_locations AS loc
            WHERE loc.doi = papers.doi
              AND (loc.source = 'crossref' OR
                   (loc.openalex_oa_pdf = 1 AND loc.version IN
                       ('publishedVersion', 'acceptedVersion')))
        )
    )
) IS TRUE
"""
E2_FAILURE_SQL = """
(mineru_parse_status = 'failed'
 OR (mineru_parse_status = 'pending'
     AND trim(COALESCE(mineru_parse_error, '')) <> ''
     AND lower(mineru_parse_error) NOT LIKE '%not_yet_published%'
     AND lower(mineru_parse_error) NOT LIKE '%accepted paper%'
     AND lower(mineru_parse_error) NOT LIKE '%non_research%'
     AND lower(mineru_parse_error) NOT LIKE 'nonresearchpageerror:%'))
"""
# NULL allows legacy rows to surface during a live cooldown. An empty
# string suppresses that inference after explicit requeue or completion.
E2_DEFER_SQL = f"""
CASE WHEN mineru_parse_status = 'pending' AND mineru_pdf_manual = 0
     AND ({E2_SCREEN_ELIGIBLE_SQL})
     AND (trim(coalesce(mineru_parse_error, '')) = '' OR {E2_FAILURE_SQL})
THEN coalesce(mineru_defer_reason, CASE WHEN EXISTS (
    SELECT 1 FROM publisher_rate_limits AS limits
    WHERE limits.publisher = papers.publisher
      AND limits.retry_at > CAST(strftime('%s','now') AS INTEGER)
) THEN 'cooldown_hint' END) END
"""
E2_RECOVERY_SQL = (
    f"(coalesce(article_filter, 'keep') = 'keep' AND NOT ({PUBLICATION_CHECK_SQL}) "
    f"AND ({E2_FAILURE_SQL} OR ({E2_DEFER_SQL}) <> ''))"
)
