"""Access to the source PDFs used to generate new signing documents."""

from sqlalchemy import and_, or_

from models import TransactionDocument
from services.client_portal_auth import is_origen_brokerage


# These provider assets have brokerage details printed into their pages.
# A filename or a transaction's form slug does not identify an uploaded PDF.
ORIGEN_TEMPLATE_IDS = frozenset({
    2468023, 2469165, 2489522, 2490157, 2508644,
    2530549, 2555051, 2661511, 2661669, 2668621,
})

UPLOAD_GUIDANCE = (
    "Upload your brokerage’s licensed PDF in the transaction’s Documents section "
    "to preview, print, or send this form."
)


def requires_brokerage_pdf(definition, organization):
    return (
        definition is not None
        and definition.docuseal_template_id in ORIGEN_TEMPLATE_IDS
        and not is_origen_brokerage(organization)
    )


def uses_template_source(document):
    return (
        document.document_source in (None, 'template')
        and not document.is_placeholder
        and not document.source_file_path
        and not document.signed_file_path
    )


def needs_brokerage_pdf(document, organization):
    from services.documents.loader import DocumentLoader

    return (
        document.status in ('pending', 'draft', 'filled', 'generated')
        and not document.sent_at and not document.signed_at
        and uses_template_source(document)
        and requires_brokerage_pdf(DocumentLoader.get(document.template_slug), organization)
    )


def unsigned_template_filter():
    """Match template drafts, including rows created before document_source existed."""
    doc = TransactionDocument
    return and_(
        or_(doc.document_source == 'template', doc.document_source.is_(None)),
        doc.is_placeholder.is_not(True),
        doc.source_file_path.is_(None),
        doc.signed_file_path.is_(None),
        doc.signed_at.is_(None),
        doc.sent_at.is_(None),
    )


def packet_sources(transaction):
    """Resolve each ready document once, using its stored source before its form slug."""
    from services.documents.loader import DocumentLoader

    templates, external, static = [], [], []
    drafts = transaction.documents.filter(
        TransactionDocument.status.in_(('filled', 'draft', 'generated')),
        TransactionDocument.signed_at.is_(None),
        TransactionDocument.sent_at.is_(None),
        TransactionDocument.signed_file_path.is_(None),
    ).order_by(TransactionDocument.created_at, TransactionDocument.id)
    for doc in drafts:
        if uses_template_source(doc):
            if DocumentLoader.get(doc.template_slug):
                templates.append(doc)
        elif doc.status == 'filled' and (doc.source_file_path or doc.document_source in ('external', 'static')):
            if doc.document_source in ('external', 'hybrid') or doc.field_placements:
                external.append(doc)
            else:
                static.append(doc)
    return templates, external, static
