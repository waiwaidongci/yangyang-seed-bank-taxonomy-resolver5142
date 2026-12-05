"""Register seed bank taxonomy resolver business actions."""
from . import taxonomy, accessions, loan_terms, name_resolution, loan_referrals, bookmarks


def configure(db):
    taxonomy.configure(db)
    accessions.configure(db)
    loan_terms.configure(db)
    loan_referrals.configure(db)
    bookmarks.configure(db)


ACTIONS = {
    "stage-taxonomy": taxonomy.stage,
    "activate-taxonomy": taxonomy.activate,
    "taxonomy-policy": taxonomy.read,
    "taxonomy-timeline": taxonomy.timeline,
    "taxonomy-diff": taxonomy.differing_keys,
    "submit-accession": accessions.ingest,
    "get-accession": accessions.read,
    "accession-revisions": accessions.history,
    "accession-quarantine": accessions.exclusions,
    "declare-loan-terms": loan_terms.publish,
    "loan-terms": loan_terms.read,
    "loan-term-history": loan_terms.history,
    "loan-coverage": loan_terms.inspect,
    "resolve-loan-name": name_resolution.search,
    "explain-accession": name_resolution.explain,
    "compare-taxonomy-days": name_resolution.compare,
    "issue-loan-referral": loan_referrals.issue,
    "loan-referral-status": loan_referrals.status,
    "revoke-loan-referral": loan_referrals.cancel,
    "loan-referral-history": loan_referrals.history,
    "stock-by-origin": loan_terms.loan_stock_by_origin,
    "preview-synonym": name_resolution.synonym_preview,
    "open-loan-bookmark": bookmarks.open,
    "turn-loan-bookmark-page": bookmarks.turn,
    "read-loan-bookmark-page": bookmarks.read,
    "loan-bookmark-status": bookmarks.status,
    # Search vocabulary aliases: identical behaviour under the recall wording.
    "create-search-bookmark": bookmarks.open,
    "turn-search-bookmark": bookmarks.turn,
    "read-search-bookmark-page": bookmarks.read,
    "search-bookmark-status": bookmarks.status,
    # Short vocabulary aliases.
    "open-bookmark": bookmarks.open,
    "next-bookmark-page": bookmarks.turn,
    "read-bookmark-page": bookmarks.read,
    "bookmark-status": bookmarks.status,
}
REPLAY_ACTIONS = ('stage-taxonomy', 'activate-taxonomy', 'submit-accession', 'declare-loan-terms',
                  'open-loan-bookmark', 'create-search-bookmark', 'open-bookmark')
