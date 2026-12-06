"""Access to the source PDFs used to generate new signing documents."""

from sqlalchemy import and_, or_

from models import TransactionDocument


# These source PDFs have permanent brokerage details printed into their pages.
# Record the owning organization after reviewing the actual provider asset.
# An explicit None means the asset has been cleared for every brokerage.
TEMPLATE_SOURCE_OWNERS = dict.fromkeys((
    2468023, 2469165, 2489522, 2490157, 2508644,
    2530549, 2555051, 2661511, 2661669, 2668621,
), 'origen-realty')

UNSIGNED_DRAFT_STATUSES = ('pending', 'draft', 'filled', 'generated')

UPLOAD_GUIDANCE = (
    "Upload your brokerage’s licensed PDF in the transaction’s Documents section "
    "to preview, print, or send this form."
)


def requires_brokerage_pdf(definition, organization):
    if definition is None:
        return False
    template_id = definition.docuseal_template_id
    if not organization or template_id not in TEMPLATE_SOURCE_OWNERS:
        return True
    owner = TEMPLATE_SOURCE_OWNERS[template_id]
    return owner is not None and owner != organization.slug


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
        document.status in UNSIGNED_DRAFT_STATUSES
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


def packet_sources(transaction, organization):
    """Return printable sources and all unsigned template drafts that need a brokerage PDF."""
    from services.documents.loader import DocumentLoader

    templates, external, static, needs_upload = [], [], [], []
    drafts = transaction.documents.filter(
        TransactionDocument.status.in_(UNSIGNED_DRAFT_STATUSES),
        TransactionDocument.signed_at.is_(None),
        TransactionDocument.sent_at.is_(None),
        TransactionDocument.signed_file_path.is_(None),
    ).order_by(TransactionDocument.created_at, TransactionDocument.id)
    for doc in drafts:
        if uses_template_source(doc):
            if needs_brokerage_pdf(doc, organization):
                needs_upload.append(doc)
            if doc.status != 'pending' and DocumentLoader.get(doc.template_slug):
                templates.append(doc)
        elif doc.status == 'filled' and (doc.source_file_path or doc.document_source in ('external', 'static')):
            if doc.document_source in ('external', 'hybrid') or doc.field_placements:
                external.append(doc)
            else:
                static.append(doc)
    return templates, external, static, needs_upload
