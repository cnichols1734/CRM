# routes/transactions/download.py
"""
Document download and print routes.
"""

import logging
import re
from datetime import datetime
from itertools import chain

import requests

from flask import Response, abort, jsonify, request, url_for
from flask_login import login_required, current_user
from models import db, TransactionDocument
from services.documents.source_policy import (
    UPLOAD_GUIDANCE, is_delivered_document, issued_pdf_url, packet_sources, requires_brokerage_pdf,
    stored_document_pdf_path, uses_template_source,
)
from services.transaction_auth import CAP_VIEW, get_transaction_for_user
from . import transactions_bp
from .decorators import transactions_required

logger = logging.getLogger(__name__)


def _require_tx(transaction_id, capability=CAP_VIEW):
    tx, decision = get_transaction_for_user(transaction_id, capability=capability)
    if not tx:
        abort(403 if decision.reason != 'not_found' else 404)
    return tx


def _safe_inline_filename(name: str) -> str:
    safe = (name or 'document.pdf').strip()
    safe = safe.replace('"', '').replace("'", '')
    safe = safe.replace('\n', '').replace('\r', '')
    safe = re.sub(r'[/\\]', '_', safe)
    if not safe.lower().endswith('.pdf'):
        safe = f'{safe}.pdf'
    return safe or 'document.pdf'


def _archived_pdf_link(doc):
    from services.supabase_storage import get_transaction_document_url

    if doc.signed_file_path and stored_document_pdf_path(doc):
        try:
            return get_transaction_document_url(doc.signed_file_path, expires_in=3600)
        except Exception:
            logger.exception('Could not retrieve archived PDF for document %s', doc.id)
    return None


def _issued_pdf_link(doc):
    """Read the existing signing copy without creating a submission."""
    message = 'The signing copy of this document is unavailable.'
    try:
        url = issued_pdf_url(doc)
    except Exception:
        logger.exception('Could not retrieve signing copy for document %s', doc.id)
        return None, (jsonify(success=False, error=message), 502)
    if not url:
        return None, (jsonify(success=False, error=message), 404)
    return url, None


# =============================================================================
# DOCUMENT DOWNLOAD
# =============================================================================

@transactions_bp.route('/<int:id>/documents/<int:doc_id>/pdf')
@login_required
@transactions_required
def view_document_pdf(id, doc_id):
    """Serve the current PDF to the same-origin PDF.js viewer."""
    from services.supabase_storage import download_document

    transaction = _require_tx(id, CAP_VIEW)
    doc = TransactionDocument.query.filter_by(
        id=doc_id, transaction_id=transaction.id,
    ).first_or_404()

    provider_response = None
    pdf_bytes = None
    path = stored_document_pdf_path(doc)
    if path:
        try:
            pdf_bytes = download_document(path)
        except Exception:
            logger.exception('Could not read stored PDF for document %s', doc.id)
    if not pdf_bytes and is_delivered_document(doc):
        url, error = _issued_pdf_link(doc)
        if error:
            return error
        try:
            provider_response = requests.get(url, timeout=(5, 30), stream=True)
            provider_response.raise_for_status()
            chunks = provider_response.iter_content(chunk_size=64 * 1024)
            first = next(chunks, b'')
            if b'%PDF-' not in first[:1024]:
                provider_response.close()
                return jsonify(success=False, error='The signing copy of this document is unavailable.'), 502
            pdf_bytes = chain([first], chunks)
        except requests.RequestException:
            if provider_response is not None:
                provider_response.close()
            logger.exception('Could not download signing copy for document %s', doc.id)
            return jsonify(success=False, error='The signing copy of this document is unavailable.'), 502
    elif not pdf_bytes:
        if path:
            return jsonify(success=False, error='The stored PDF is unavailable.'), 502
        abort(404)

    filename = _safe_inline_filename(doc.review_filename)
    response = Response(
        pdf_bytes,
        mimetype='application/pdf',
        headers={
            'Content-Disposition': f'inline; filename="{filename}"',
            'Cache-Control': 'private, no-cache',
        },
    )
    if provider_response is not None:
        response.call_on_close(provider_response.close)
    return response


@transactions_bp.route('/<int:id>/documents/<int:doc_id>/download')
@login_required
@transactions_required
def download_signed_document(id, doc_id):
    """
    Get the download URL for a signed document.
    
    Prefers locally stored copy in Supabase, falls back to DocuSeal API.
    """
    transaction = _require_tx(id, CAP_VIEW)

    doc = TransactionDocument.query.filter_by(id=doc_id, transaction_id=transaction.id).first_or_404()
    
    if doc.status != 'signed':
        return jsonify({
            'success': False,
            'error': 'Document has not been signed yet'
        }), 400
    
    signed_url = _archived_pdf_link(doc)
    if signed_url:
        return jsonify({
            'success': True,
            'documents': [{'name': f'{doc.template_name}_signed.pdf', 'url': signed_url}],
            'source': 'local',
            'file_size': doc.signed_file_size,
            'mock_mode': False,
        })
    url, error = _issued_pdf_link(doc)
    if error:
        return error
    return jsonify({
        'success': True,
        'documents': [{'name': doc.review_filename, 'url': url}],
        'source': 'docuseal',
        'mock_mode': False,
    })


@transactions_bp.route('/<int:id>/documents/<int:doc_id>/view-signed')
@login_required
@transactions_required
def view_stored_signed_document(id, doc_id):
    """Return a link to the archived or provider copy of a signed document."""
    from services.supabase_storage import format_file_size

    transaction = _require_tx(id, CAP_VIEW)
    doc = TransactionDocument.query.filter_by(id=doc_id, transaction_id=transaction.id).first_or_404()

    signed_url = _archived_pdf_link(doc)
    if signed_url:
        return jsonify({
            'success': True,
            'url': signed_url,
            'filename': f'{doc.template_name}_signed.pdf',
            'file_size': doc.signed_file_size,
            'file_size_formatted': format_file_size(doc.signed_file_size) if doc.signed_file_size else None,
            'downloaded_at': doc.signed_file_downloaded_at.isoformat() if doc.signed_file_downloaded_at else None,
        })
    if not is_delivered_document(doc):
        return jsonify(success=False, error='No signed copy is available.'), 404
    url, error = _issued_pdf_link(doc)
    if error:
        return error
    return jsonify(success=True, url=url, filename=doc.review_filename)


@transactions_bp.route('/<int:id>/documents/<int:doc_id>/view-static')
@login_required
@transactions_required
def view_static_document(id, doc_id):
    """
    Get a signed URL for viewing a static document (uploaded PDF, no signing).
    
    Returns a direct URL for embedding/viewing in browser.
    """
    from services.supabase_storage import get_transaction_document_url, format_file_size

    transaction = _require_tx(id, CAP_VIEW)

    doc = TransactionDocument.query.filter_by(id=doc_id, transaction_id=transaction.id).first_or_404()
    
    if not doc.source_file_path:
        return jsonify({
            'success': False,
            'error': 'No document file available.'
        }), 404
    
    try:
        # Generate signed URL valid for 1 hour
        signed_url = get_transaction_document_url(doc.source_file_path, expires_in=3600)
        
        return jsonify({
            'success': True,
            'url': signed_url,
            'filename': f'{doc.template_name}.pdf'
        })
        
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


# =============================================================================
# PRINT PDF
# =============================================================================

@transactions_bp.route('/<int:id>/documents/print-all-pdf')
@login_required
@transactions_required
def get_all_documents_print_pdf(id):
    """
    Get a SINGLE combined PDF URL for ALL filled documents in a transaction.
    
    This merges all templates into one, creates a preview submission,
    and returns the combined PDF URL for printing.
    """
    from services.documents import (
        DocumentLoader, FieldResolver, RoleBuilder, DocuSealClient
    )

    transaction = _require_tx(id, CAP_VIEW)

    documents, external, static, needs_upload = packet_sources(transaction, current_user.organization)
    uploads = external + static
    if any(doc.status != 'pending' for doc in needs_upload):
        return jsonify(success=False, error=UPLOAD_GUIDANCE), 409
    if any(not doc.source_file_path for doc in uploads):
        return jsonify(success=False, error='Upload the missing PDF in Documents before printing this packet.'), 409

    if uploads and request.args.get('download') != '1':
        if not documents and len(uploads) == 1:
            pdf_url = url_for('transactions.view_document_pdf', id=id, doc_id=uploads[0].id)
        else:
            pdf_url = url_for('transactions.get_all_documents_print_pdf', id=id, download=1)
        return jsonify(success=True, url=pdf_url, document_count=len(documents) + len(uploads),
                       filename=f'{transaction.street_address}_Documents.pdf', page_count='combined')

    if not documents and uploads:
        return _print_uploads(uploads)

    if not documents:
        return jsonify(success=False, error='No filled documents found to print.'), 404

    if DocuSealClient.is_mock_mode():
        return jsonify(success=False, error='PDF printing is unavailable in test mode.'), 400

    try:
        # Step 1: Collect all template IDs and resolve fields for each document
        template_ids = []
        role_completion = {}
        fields_by_docuseal_role = {}
        
        for doc in documents:
            definition = DocumentLoader.get(doc.template_slug)
            if not definition or not definition.docuseal_template_id:
                continue
            
            template_ids.append(definition.docuseal_template_id)
            
            # Collect unique roles
            for role_def in definition.roles:
                role_completion[role_def.docuseal_role] = False
            
            # Build context for field resolution
            context = {
                'user': current_user,
                'transaction': transaction,
                'form': doc.field_data or {},
                'organization': current_user.organization
            }
            
            # Resolve fields
            resolved_fields = FieldResolver.resolve(definition, context)
            
            # Group fields by docuseal_role
            for field in resolved_fields:
                if field.is_manual or field.value is None:
                    continue
                
                role_def = definition.get_role(field.role_key)
                if role_def:
                    docuseal_role = role_def.docuseal_role
                    if docuseal_role not in fields_by_docuseal_role:
                        fields_by_docuseal_role[docuseal_role] = []
                    
                    docuseal_field = {'name': field.docuseal_field, 'default_value': str(field.value)}
                    fields_by_docuseal_role[docuseal_role].append(docuseal_field)
        
        if not template_ids:
            return jsonify({
                'success': False,
                'error': 'No valid templates found for the documents.'
            }), 404
        
        # Step 2: Merge templates into one combined template
        merged_template = DocuSealClient.merge_templates(
            template_ids=template_ids,
            name=f"Print Package - {transaction.street_address} - TX{transaction.id}",
            roles=None,  # Let DocuSeal preserve original roles
            external_id=f"tx-{transaction.id}-print-{datetime.utcnow().strftime('%Y%m%d%H%M%S')}"
        )
        
        merged_template_id = merged_template.get('id')
        
        submitters, _ = RoleBuilder.build_for_packet(
            merged_template, fields_by_docuseal_role, role_completion,
            transaction.participants.all(), current_user, for_send=False,
        )

        if not submitters:
            return jsonify({
                'success': False,
                'error': 'No valid submitters could be created.'
            }), 400
        
        # Step 4: Create preview submission (no email sent)
        result = DocuSealClient.create_submission(
            merged_template_id,
            submitters,
            send_email=False
        )
        
        submission_id = result.get('id')
        
        if not submission_id:
            return jsonify({
                'success': False,
                'error': 'Failed to create combined document submission.'
            }), 500
        
        # Step 5: Get the combined PDF (merge=True merges all docs into single PDF)
        pdf_documents = DocuSealClient.get_submission_documents(submission_id, merge=True)
        
        if not pdf_documents:
            return jsonify({
                'success': False,
                'error': 'No PDF generated from combined documents.'
            }), 404
        
        pdf_doc = DocuSealClient.first_pdf_document(pdf_documents)

        if not pdf_doc or not pdf_doc.get('url'):
            return jsonify({
                'success': False,
                'error': 'Could not extract PDF URL from response.'
            }), 404
        
        if uploads:
            # The signing provider only renders its own templates. Add the brokerage's
            # uploaded originals to the printable copy without sending them to DocuSeal.
            generated = requests.get(pdf_doc['url'], timeout=30)
            generated.raise_for_status()
            return _print_uploads(uploads, generated.content)

        return jsonify({
            'success': True,
            'url': pdf_doc.get('url'),
            'filename': f'{transaction.street_address.replace(" ", "_")}_All_Documents.pdf',
            'document_count': len(documents) + len(uploads),
            'page_count': 'combined'
        })
        
    except Exception as e:
        print(f"Error creating combined print PDF: {e}")
        import traceback
        traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


def _print_uploads(uploads, generated=None):
    import fitz
    from services.supabase_storage import download_document

    try:
        with fitz.open() as merged:
            if generated is not None:
                with fitz.open(stream=generated, filetype='pdf') as source:
                    merged.insert_pdf(source)
            for doc in uploads:
                with fitz.open(stream=download_document(doc.source_file_path), filetype='pdf') as source:
                    merged.insert_pdf(source)
            return Response(merged.tobytes(), mimetype='application/pdf', headers={'Cache-Control': 'private, no-store'})
    except Exception:
        logger.exception('Could not print uploaded documents')
        abort(502)


@transactions_bp.route('/<int:id>/documents/<int:doc_id>/print-pdf')
@login_required
@transactions_required
def get_document_print_pdf(id, doc_id):
    """
    Get the PDF URL for a filled document for printing.
    
    This fetches the PDF from DocuSeal using the submission ID.
    The PDF includes all the filled field values.
    
    Works for documents in 'filled', 'generated', or 'sent' status.
    """
    from services.documents.docuseal_client import DocuSealClient

    transaction = _require_tx(id, CAP_VIEW)

    doc = TransactionDocument.query.filter_by(id=doc_id, transaction_id=transaction.id).first_or_404()
    
    if stored_document_pdf_path(doc):
        return jsonify(success=True, url=url_for('transactions.view_document_pdf', id=id, doc_id=doc.id),
                       filename=doc.review_filename)
    if is_delivered_document(doc):
        url, error = _issued_pdf_link(doc)
        if error:
            return error
        return jsonify(success=True, url=url, filename=doc.review_filename, document_count=1)

    from services.documents import DocumentLoader
    from services.client_portal_auth import is_origen_brokerage

    definition = DocumentLoader.get(doc.template_slug)
    if not uses_template_source(doc) or requires_brokerage_pdf(definition, current_user.organization):
        return jsonify(success=False, error=UPLOAD_GUIDANCE), 409
    if doc.docuseal_submission_id:
        verified_source = definition and doc.docuseal_template_id == str(definition.docuseal_template_id)
        if doc.status != 'generated' or (not verified_source and not is_origen_brokerage(current_user.organization)):
            return jsonify(success=False, error='Open a new preview to print this form.'), 409

    # Check if document has been filled
    if doc.status == 'pending':
        return jsonify({
            'success': False,
            'error': 'Document has not been filled yet. Please fill the form first.'
        }), 400
    
    # Need submission ID to fetch PDF
    if not doc.docuseal_submission_id:
        return jsonify({
            'success': False,
            'error': 'No DocuSeal submission found. Please preview the document first.'
        }), 400
    
    try:
        # Check if in mock mode
        if DocuSealClient.is_mock_mode():
            return jsonify({
                'success': False,
                'error': 'PDF printing not available in test mode. Deploy to production to test.'
            }), 400
        
        # Get documents from DocuSeal submission
        submission_id = doc.docuseal_submission_id
        documents = DocuSealClient.get_submission_documents(int(submission_id))
        
        if not documents:
            return jsonify({
                'success': False,
                'error': 'No PDF documents found in submission.'
            }), 404
        
        pdf_doc = DocuSealClient.first_pdf_document(documents)

        if not pdf_doc:
            return jsonify({
                'success': False,
                'error': 'Could not extract PDF document from response.'
            }), 404
        
        # Handle different response formats for url/name
        pdf_url = pdf_doc.get('url') if isinstance(pdf_doc, dict) else None
        pdf_name = pdf_doc.get('name', f'{doc.template_name}.pdf') if isinstance(pdf_doc, dict) else f'{doc.template_name}.pdf'
        
        if not pdf_url:
            return jsonify({
                'success': False,
                'error': f'No URL found in PDF document. Response: {pdf_doc}'
            }), 404
        
        return jsonify({
            'success': True,
            'url': pdf_url,
            'filename': pdf_name,
            'document_count': len(documents) if isinstance(documents, list) else 1
        })
        
    except Exception as e:
        print(f"Error getting print PDF for doc {doc_id}: {e}")
        return jsonify({'success': False, 'error': str(e)}), 500
