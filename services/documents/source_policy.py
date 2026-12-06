"""Access to the source PDFs used to generate new signing documents."""

from pathlib import PurePath
from urllib.parse import urlsplit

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


def is_delivered_document(doc):
    return bool(doc.sent_at or doc.signed_at or doc.status in ('sent', 'partially_signed', 'signed'))


def stored_document_pdf_path(doc):
    # Hybrid signing begins with the earlier wet-signed scan in both path fields.
    if (doc.document_source == 'hybrid' and doc.source_file_path == doc.signed_file_path
            and (doc.sent_at or doc.status in ('sent', 'partially_signed'))):
        return None
    if doc.signed_file_path:
        return doc.signed_file_path
    return None if is_delivered_document(doc) else doc.source_file_path


def issued_pdf_url(doc):
    """Retrieve the existing submission's PDF without regenerating or altering it."""
    from services.documents.docuseal_client import DocuSealClient
    from services.documents.exceptions import DocuSealAPIError

    submission_id = str(doc.docuseal_submission_id or '')
    if not is_delivered_document(doc) or not submission_id.isdecimal() or DocuSealClient.is_mock_mode():
        return None
    try:
        files = DocuSealClient.get_submission_documents(int(submission_id))
    except DocuSealAPIError as exc:
        if exc.status_code == 404:
            return None
        raise
    if isinstance(files, dict):
        files = [files] if 'url' in files else files.get('documents', list(files.values()))
    if not isinstance(files, list) or not files:
        return None

    if len(files) == 1:
        selected = files[0]
    else:
        # The same submission ID may back several documents in one transaction.
        def file_key(name):
            return PurePath(str(name or '').strip()).name.casefold().removesuffix('.pdf')

        selected = None
        for candidate in (doc.signed_original_filename, doc.template_name):
            key = file_key(candidate)
            if not key:
                continue
            matches = [entry for entry in files if isinstance(entry, dict)
                       and key in (file_key(entry.get('name')), file_key(entry.get('filename')))]
            if matches:
                selected = matches[0] if len(matches) == 1 else None
                break

    url = selected.get('url') if isinstance(selected, dict) else None
    if not isinstance(url, str):
        return None
    try:
        parsed = urlsplit(url)
        if parsed.scheme == 'https' and parsed.hostname and parsed.username is None and parsed.password is None:
            return url
    except ValueError:
        pass
    return None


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
