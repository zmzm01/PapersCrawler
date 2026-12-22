"""Record relevance screening, final decisions and manual reviews."""

from datetime import datetime

from .models import DataBaseDOINotExists, FetchStatus
from .sql import E2_SCREEN_ELIGIBLE_SQL, PUBLICATION_CHECK_SQL


class RelevanceMixin:
    """Record relevance screening, final decisions and manual reviews."""

    def update_relevance_screen(
            self, doi, category, subfields, confidence, notes, status,
            status_date, model_id=None):
        """Persist the title/abstract relevance screening result.

        Parameters
        ----------
        doi : str
            Paper DOI.
        category : str
            Screening category A/B/C/D.
        subfields : str
            JSON encoded matched subfield keys.
        confidence : str
            LLM confidence (high/medium/low).
        notes : str
            Chinese evidence note returned by the LLM.
        status : str
            FetchStatus value.
        status_date : str
            Timestamp of the screening operation.
        model_id : str, optional
            Exact configured model identifier that produced the result.
        """
        if not self.paper_doi_exists(doi):
            raise DataBaseDOINotExists(f"DOI {doi} not found in DB")
        self.conn.execute(
            """UPDATE papers SET relevance_screen_category = ?,
                relevance_screen_subfields = ?, relevance_screen_confidence = ?,
                relevance_screen_reason = ?, relevance_screen_status = ?,
                relevance_screen_date = ?, relevance_screen_model = ?,
                relevance_screen_error = NULL
                WHERE doi = ?""",
            (category, subfields, confidence, notes, status, status_date,
             model_id, doi),
        )
        self.conn.commit()

    def update_relevance_screen_error(self, doi, error, status, status_date):
        """Record a screening error without changing the final judgement."""
        if not self.paper_doi_exists(doi):
            raise DataBaseDOINotExists(f"DOI {doi} not found in DB")
        self.conn.execute(
            """UPDATE papers SET relevance_screen_error = ?,
                relevance_screen_status = ?, relevance_screen_date = ?
                WHERE doi = ?""",
            (error, status, status_date, doi),
        )
        self.conn.commit()

    def get_relevance_screen_candidates(self, limit=0, pending_only=True,
                                        final_pending_only=False,
                                        require_pdf_url=True):
        """Return only papers eligible for full-text download.

        The queue is deliberately limited to screen A/B/C and low-confidence
        D. Medium/high-confidence D is a terminal rejection and never enters
        the publisher download path.
        """
        conditions = [E2_SCREEN_ELIGIBLE_SQL]
        if pending_only:
            conditions.append("mineru_parse_status = 'pending'")
            conditions.append(f"NOT ({PUBLICATION_CHECK_SQL})")
        if require_pdf_url:
            conditions.append(
                "((pdf_url IS NOT NULL AND pdf_url != '') "
                "OR publisher = 'optica')"
            )
        if final_pending_only:
            conditions.append("llm_relevance_status = 'pending'")
        query = "SELECT * FROM papers WHERE " + " AND ".join(conditions)
        query += """ ORDER BY COALESCE(relevance_screen_is_backfill, 0),
            CASE relevance_screen_category
              WHEN 'A' THEN 0 WHEN 'B' THEN 1 WHEN 'C' THEN 2 ELSE 3 END,
            created_date DESC"""
        if limit:
            query += " LIMIT ?"
            return self.conn.execute(query, (limit,)).fetchall()
        return self.conn.execute(query).fetchall()

    def get_relevance_review_queue(
            self, status_filter="pending", category_filter="all",
            confidence_filter="all", disagreement_only=False,
            search_text="", sort_by="priority", limit=100, offset=0):
        """Return the full-text relevance papers for manual review.

        Parameters
        ----------
        status_filter : str
            ``pending``, ``reviewed`` or ``all``.
        category_filter : str
            Final LLM category, ``all`` or one of A/B/C/D.
        confidence_filter : str
            LLM confidence, ``all`` or high/medium/low.
        disagreement_only : bool
            Restrict results to papers whose screen and final categories differ.
        search_text : str
            Case-insensitive substring matched against DOI and title.
        sort_by : str
            ``priority`` keeps the review-priority order; ``summary`` sorts
            by LLM summary time, newest first, with unsummarized papers last.
        limit : int
            Maximum number of rows.
        offset : int
            Number of rows to skip.

        Returns
        -------
        list[sqlite3.Row]
            Papers with the latest manual review, if any, attached.
        """
        allowed_status = {"pending", "reviewed", "all"}
        allowed_categories = {"all", "A", "B", "C", "D"}
        allowed_confidence = {"all", "high", "medium", "low"}
        allowed_sort = {"priority", "summary"}
        if status_filter not in allowed_status:
            status_filter = "pending"
        if category_filter not in allowed_categories:
            category_filter = "all"
        if confidence_filter not in allowed_confidence:
            confidence_filter = "all"
        if sort_by not in allowed_sort:
            sort_by = "priority"

        conditions = [
            "p.llm_relevance_status = 'success'",
            "p.llm_relevance_basis = 'fulltext'",
        ]
        params = []
        if status_filter == "pending":
            conditions.append("latest_review.id IS NULL")
        elif status_filter == "reviewed":
            conditions.append("latest_review.id IS NOT NULL")
        if category_filter != "all":
            conditions.append("p.llm_relevance_category = ?")
            params.append(category_filter)
        if confidence_filter != "all":
            conditions.append("p.llm_relevance_confidence = ?")
            params.append(confidence_filter)
        if disagreement_only:
            conditions.append(
                "p.relevance_screen_category IS NOT NULL "
                "AND p.relevance_screen_category != p.llm_relevance_category"
            )
        if search_text.strip():
            conditions.append("(LOWER(p.doi) LIKE ? OR LOWER(p.title) LIKE ?)")
            search_pattern = f"%{search_text.strip().lower()}%"
            params.extend([search_pattern, search_pattern])

        where_clause = " AND ".join(conditions)
        query = f"""
            WITH latest_review AS (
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
            SELECT p.id, p.doi, p.title, p.abstract, p.journal, p.publisher,
                   p.page_url, p.pdf_url, p.mineru_output_dir,
                   p.relevance_screen_category,
                   p.relevance_screen_confidence,
                   p.relevance_screen_reason,
                   p.relevance_screen_model,
                   p.llm_relevance_category,
                   p.llm_relevance_subfields,
                   p.llm_relevance_confidence,
                   p.llm_relevance_reason,
                   p.llm_relevance_basis,
                   p.llm_relevance_model,
                   p.llm_relevance_review_model,
                   p.llm_relevance_pre_review_category,
                   p.llm_relevance_date,
                   latest_review.id AS review_id,
                   latest_review.decision AS review_decision,
                   latest_review.notes AS review_notes,
                   latest_review.reviewer AS review_reviewer,
                   latest_review.created_date AS review_date,
                   p.llm_summary_date,
                   CASE
                     WHEN latest_review.id IS NULL THEN 0
                     ELSE 1
                   END AS is_reviewed,
                   CASE
                     WHEN p.relevance_screen_category = 'C'
                          AND p.llm_relevance_pre_review_category IN ('A', 'B')
                       THEN 0
                     WHEN p.llm_relevance_category = 'B'
                          AND p.llm_relevance_confidence = 'medium'
                       THEN 1
                     WHEN p.relevance_screen_category != p.llm_relevance_category
                       THEN 2
                     WHEN p.llm_relevance_category = 'A'
                          AND p.llm_relevance_confidence = 'medium'
                       THEN 3
                     ELSE 4
                   END AS review_priority
            FROM papers AS p
            LEFT JOIN latest_review
              ON latest_review.doi = p.doi
            WHERE {where_clause}
            ORDER BY
                CASE WHEN ? = 'summary'
                     THEN CASE WHEN p.llm_summary_date IS NULL
                                    OR p.llm_summary_date = ''
                               THEN 1 ELSE 0 END
                     ELSE 0 END ASC,
                CASE WHEN ? = 'summary'
                     THEN p.llm_summary_date END DESC,
                CASE WHEN ? = 'summary' THEN is_reviewed END ASC,
                CASE WHEN ? = 'summary' THEN review_priority END ASC,
                CASE WHEN ? = 'summary' THEN p.id END DESC,
                is_reviewed ASC, review_priority ASC,
                p.llm_relevance_date DESC, p.id DESC
            LIMIT ? OFFSET ?
        """
        params.extend([
            sort_by, sort_by, sort_by, sort_by, sort_by,
            max(1, min(int(limit), 200)), max(0, int(offset)),
        ])
        return self.conn.execute(query, tuple(params)).fetchall()

    def count_relevance_review_queue(
            self, status_filter="pending", category_filter="all",
            confidence_filter="all", disagreement_only=False,
            search_text=""):
        """Count papers matching the manual relevance review filters."""
        # Reuse the same filter semantics without loading the queue rows.
        allowed_status = {"pending", "reviewed", "all"}
        allowed_categories = {"all", "A", "B", "C", "D"}
        allowed_confidence = {"all", "high", "medium", "low"}
        if status_filter not in allowed_status:
            status_filter = "pending"
        if category_filter not in allowed_categories:
            category_filter = "all"
        if confidence_filter not in allowed_confidence:
            confidence_filter = "all"
        conditions = [
            "p.llm_relevance_status = 'success'",
            "p.llm_relevance_basis = 'fulltext'",
        ]
        params = []
        if status_filter == "pending":
            conditions.append("r.latest_id IS NULL")
        elif status_filter == "reviewed":
            conditions.append("r.latest_id IS NOT NULL")
        if category_filter != "all":
            conditions.append("p.llm_relevance_category = ?")
            params.append(category_filter)
        if confidence_filter != "all":
            conditions.append("p.llm_relevance_confidence = ?")
            params.append(confidence_filter)
        if disagreement_only:
            conditions.append(
                "p.relevance_screen_category IS NOT NULL "
                "AND p.relevance_screen_category != p.llm_relevance_category"
            )
        if search_text.strip():
            conditions.append("(LOWER(p.doi) LIKE ? OR LOWER(p.title) LIKE ?)")
            search_pattern = f"%{search_text.strip().lower()}%"
            params.extend([search_pattern, search_pattern])
        where_clause = " AND ".join(conditions)
        query = f"""
            WITH latest_review AS (
                SELECT doi, MAX(id) AS latest_id
                FROM relevance_reviews
                GROUP BY doi
            )
            SELECT COUNT(*)
            FROM papers AS p
            LEFT JOIN latest_review AS r ON r.doi = p.doi
            WHERE {where_clause}
        """
        return self.conn.execute(query, tuple(params)).fetchone()[0]

    def save_relevance_review(
            self, doi, decision, notes="", reviewer=""):
        """Append a manual relevance review and return its database id.

        Parameters
        ----------
        doi : str
            DOI of an existing paper.
        decision : str
            One of A/B/C/D/uncertain.
        notes : str
            Human evidence and reasoning.
        reviewer : str
            Optional reviewer name or initials.

        Returns
        -------
        int
            Newly created review id.
        """
        normalized_doi = (doi or "").strip().lower()
        normalized_decision = (decision or "").strip().lower()
        if normalized_decision not in {"a", "b", "c", "d", "uncertain"}:
            raise ValueError("decision must be A, B, C, D or uncertain")
        if not self.paper_doi_exists(normalized_doi):
            raise DataBaseDOINotExists(f"DOI {doi} not found in DB")
        paper = self.conn.execute(
            """SELECT llm_relevance_status, llm_relevance_basis,
                      llm_relevance_category, llm_relevance_confidence,
                      relevance_screen_model, llm_relevance_model,
                      llm_relevance_review_model
               FROM papers WHERE LOWER(doi) = LOWER(?)""",
            (normalized_doi,),
        ).fetchone()
        if (
            paper["llm_relevance_status"] != FetchStatus.SUCCESS.value
            or paper["llm_relevance_basis"] != "fulltext"
        ):
            raise ValueError(
                "manual review requires a successful full-text relevance result"
            )
        stored_decision = (
            normalized_decision
            if normalized_decision == "uncertain"
            else normalized_decision.upper()
        )
        timestamp = str(datetime.now())
        cursor = self.conn.execute(
            """INSERT INTO relevance_reviews
               (doi, decision, notes, reviewer, source_final_category,
                source_final_confidence, source_screen_model,
                source_final_model, source_review_model, created_date)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (normalized_doi, stored_decision,
             (notes or "").strip(), (reviewer or "").strip(),
             paper["llm_relevance_category"],
             paper["llm_relevance_confidence"],
             paper["relevance_screen_model"], paper["llm_relevance_model"],
             paper["llm_relevance_review_model"], timestamp),
        )
        self.conn.commit()
        return cursor.lastrowid

    def get_relevance_review_detail(self, doi):
        """Return one full-text review item by DOI using an indexed lookup.

        Parameters
        ----------
        doi : str
            Paper DOI, matched case-insensitively.

        Returns
        -------
        sqlite3.Row or None
            Paper and latest review metadata.
        """
        return self.conn.execute(
            """SELECT p.id, p.doi, p.title, p.abstract, p.journal,
                      p.publisher, p.page_url, p.pdf_url,
                      p.mineru_output_dir, p.relevance_screen_category,
                      p.relevance_screen_confidence,
                      p.relevance_screen_reason, p.relevance_screen_model,
                      p.llm_relevance_category, p.llm_relevance_subfields,
                      p.llm_relevance_confidence, p.llm_relevance_reason,
                      p.llm_relevance_basis, p.llm_relevance_model,
                      p.llm_relevance_review_model,
                      p.llm_relevance_pre_review_category,
                      p.llm_relevance_date, p.llm_summary_date,
                      review.id AS review_id,
                      review.decision AS review_decision,
                      review.notes AS review_notes,
                      review.reviewer AS review_reviewer,
                      review.created_date AS review_date,
                      0 AS is_screen_audit,
                      NULL AS audit_cohort
               FROM papers AS p
               LEFT JOIN relevance_reviews AS review
                 ON review.id = (
                    SELECT MAX(candidate.id)
                    FROM relevance_reviews AS candidate
                    WHERE candidate.doi = p.doi
                 )
               WHERE LOWER(p.doi) = LOWER(?)
                 AND p.llm_relevance_status = 'success'
                 AND p.llm_relevance_basis = 'fulltext'
               LIMIT 1""",
            ((doi or "").strip(),),
        ).fetchone()

    def get_random_relevance_review_doi(self, pending_only=True):
        """Return a random DOI from the full-text manual-review queue.

        Parameters
        ----------
        pending_only : bool, optional
            Restrict selection to papers without a manual review.

        Returns
        -------
        str or None
            Selected DOI, or ``None`` when the queue is empty.
        """
        review_condition = "AND review.latest_id IS NULL" if pending_only else ""
        row = self.conn.execute(
            f"""WITH latest_review AS (
                    SELECT doi, MAX(id) AS latest_id
                    FROM relevance_reviews GROUP BY doi
                )
                SELECT p.doi
                FROM papers AS p
                LEFT JOIN latest_review AS review ON review.doi = p.doi
                WHERE p.llm_relevance_status = 'success'
                  AND p.llm_relevance_basis = 'fulltext'
                  {review_condition}
                ORDER BY RANDOM()
                LIMIT 1"""
        ).fetchone()
        return row["doi"] if row else None

    def update_llm_relevance(
            self, doi, category, subfields, confidence, notes, status,
            status_date, basis=None, model_id=None, review_model_id=None,
            pre_review_category=None):
        """Persist the final LLM relevance decision and model provenance.

        Parameters
        ----------
        doi : str
            Paper DOI.
        category : str
            Final A/B/C/D category.
        subfields : str
            JSON encoded matched subfield keys.
        confidence : str
            Model-reported confidence.
        notes : str
            Evidence note returned by the final decision model.
        status : str
            FetchStatus value.
        status_date : str
            Processing timestamp.
        basis : str, optional
            Evidence basis such as ``fulltext``.
        model_id : str, optional
            Primary model used for full-text adjudication.
        review_model_id : str, optional
            Independent model used for a configured transition review.
        pre_review_category : str, optional
            Primary model category before transition review.
        """
        if not self.paper_doi_exists(doi):
            raise DataBaseDOINotExists(
                f"DOI {doi} not found in DB, cannot update LLM relevance."
            )
        self.conn.execute(
            """
            UPDATE papers
            SET llm_relevance_category = ?,
                llm_relevance_subfields = ?,
                llm_relevance_confidence = ?,
                llm_relevance_reason = ?,
                llm_relevance_basis = ?,
                llm_relevance_model = ?,
                llm_relevance_review_model = ?,
                llm_relevance_pre_review_category = ?,
                llm_relevance_status = ?,
                llm_relevance_date = ?
            WHERE doi = ?
            """,
            (category, subfields, confidence, notes, basis, model_id,
             review_model_id, pre_review_category, status, status_date, doi),
        )
        self.conn.commit()

    def update_llm_relevance_error(self, doi, error, status, status_date):
        """
        Phase E 错误处理: 记录 LLM 相关性判断失败信息。

        Args:
            doi:         论文 DOI
            error:       错误描述字符串
            status:      FetchStatus.FAILED.value
            status_date: 处理日期时间字符串
        """
        if not self.paper_doi_exists(doi):
            raise DataBaseDOINotExists(
                f"DOI {doi} not found in DB, cannot update LLM relevance error."
            )
        self.conn.execute(
            """
            UPDATE papers
            SET llm_relevance_error = ?,
                llm_relevance_status = ?,
                llm_relevance_date = ?
            WHERE doi = ?
            """,
            (error, status, status_date, doi),
        )
        self.conn.commit()
