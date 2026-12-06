# routes/transactions/download.py
"""
Document download and print routes.
"""

import logging
import re
from datetime import datetime

from flask import Response, abort, jsonify, request, url_for
from flask_login import login_required, current_user
from models import db, TransactionDocument
from services.documents.source_policy import UPLOAD_GUIDANCE, packet_sources, requires_brokerage_pdf, uses_template_source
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


# =============================================================================
# DOCUMENT DOWNLOAD
# =============================================================================

@transactions_bp.route('/<int:id>/documents/<int:doc_id>/pdf')
@login_required
@transactions_required
def view_document_pdf(id, doc_id):
    """Stream a stored PDF inline for PDF.js (avoids Supabase CORS in the browser)."""
    from services.supabase_storage import download_document

    transaction = _require_tx(id, CAP_VIEW)
    doc = TransactionDocument.query.filter_by(
        id=doc_id, transaction_id=transaction.id,
    ).first_or_404()

    path = doc.source_file_path or doc.signed_file_path
    if doc.status == 'signed' and doc.signed_file_path:
        path = doc.signed_file_path
    if not path:
        abort(404)

    try:
        pdf_bytes = download_document(path)
    except Exception:
        logger.exception(
            'view_document_pdf failed tx=%s doc=%s path=%s', id, doc_id, path,
        )
        abort(502)

    filename = _safe_inline_filename(doc.review_filename)
    return Response(
        pdf_bytes,
        mimetype='application/pdf',
        headers={
            'Content-Disposition': f'inline; filename="{filename}"',
            'Cache-Control': 'private, max-age=300',
        },
    )


@transactions_bp.route('/<int:id>/documents/<int:doc_id>/download')
@login_required
@transactions_required
def download_signed_document(id, doc_id):
    """
    Get the download URL for a signed document.
    
    Prefers locally stored copy in Supabase, falls back to DocuSeal API.
    """
    from services.docuseal_service import get_signed_document_urls, DOCUSEAL_MOCK_MODE
    from services.supabase_storage import get_transaction_document_url

    transaction = _require_tx(id, CAP_VIEW)

    doc = TransactionDocument.query.filter_by(id=doc_id, transaction_id=transaction.id).first_or_404()
    
    if doc.status != 'signed':
        return jsonify({
            'success': False,
            'error': 'Document has not been signed yet'
        }), 400
    
    try:
        # Prefer locally stored copy if available
        if doc.signed_file_path:
            signed_url = get_transaction_document_url(doc.signed_file_path, expires_in=3600)
            return jsonify({
                'success': True,
                'documents': [{
                    'name': f'{doc.template_name}_signed.pdf',
                    'url': signed_url
                }],
                'source': 'local',
                'file_size': doc.signed_file_size,
                'mock_mode': False
            })
        
        # Fall back to DocuSeal API
        documents = get_signed_document_urls(doc.docuseal_submission_id)
        
        return jsonify({
            'success': True,
            'documents': documents,
            'source': 'docuseal',
            'mock_mode': DOCUSEAL_MOCK_MODE
        })
        
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@transactions_bp.route('/<int:id>/documents/<int:doc_id>/view-signed')
@login_required
@transactions_required
def view_stored_signed_document(id, doc_id):
    """
    Get a signed URL for viewing the locally stored signed document.
    
    Returns a direct URL for embedding/viewing in browser.
    """
    from services.supabase_storage import get_transaction_document_url, format_file_size

    transaction = _require_tx(id, CAP_VIEW)

    doc = TransactionDocument.query.filter_by(id=doc_id, transaction_id=transaction.id).first_or_404()
    
    if not doc.signed_file_path:
        return jsonify({
            'success': False,
            'error': 'No local copy available. Use download endpoint to fetch from DocuSeal.'
        }), 404
    
    try:
        # Generate signed URL valid for 1 hour
        signed_url = get_transaction_document_url(doc.signed_file_path, expires_in=3600)
        
        return jsonify({
            'success': True,
            'url': signed_url,
            'filename': f'{doc.template_name}_signed.pdf',
            'file_size': doc.signed_file_size,
            'file_size_formatted': format_file_size(doc.signed_file_size) if doc.signed_file_size else None,
            'downloaded_at': doc.signed_file_downloaded_at.isoformat() if doc.signed_file_downloaded_at else None
        })
        
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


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
    from services.documents.types import Submitter

    transaction = _require_tx(id, CAP_VIEW)

    documents, external, static = packet_sources(transaction)
    uploads = external + static
    if any(requires_brokerage_pdf(DocumentLoader.get(doc.template_slug), current_user.organization)
           for doc in documents):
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
        unique_docuseal_roles = set()
        fields_by_docuseal_role = {}
        
        for doc in documents:
            definition = DocumentLoader.get(doc.template_slug)
            if not definition or not definition.docuseal_template_id:
                continue
            
            template_ids.append(definition.docuseal_template_id)
            
            # Collect unique roles
            for role_def in definition.roles:
                unique_docuseal_roles.add(role_def.docuseal_role)
            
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
        
        # Get valid roles and fields from merged template
        merged_submitters = merged_template.get('submitters', [])
        merged_fields = merged_template.get('fields', [])
        
        # Build set of valid role names from merged template
        valid_roles = {s.get('name') for s in merged_submitters}
        
        # Build mapping: submitter_uuid -> role name
        submitter_uuid_to_role = {s.get('uuid'): s.get('name') for s in merged_submitters}
        
        # Build set of valid field names per role from merged template
        valid_fields_by_role = {}
        for field in merged_fields:
            field_name = field.get('name')
            submitter_uuid = field.get('submitter_uuid')
            role_name = submitter_uuid_to_role.get(submitter_uuid)
            if role_name and field_name:
                if role_name not in valid_fields_by_role:
                    valid_fields_by_role[role_name] = set()
                valid_fields_by_role[role_name].add(field_name)
        
        # Step 3: Build submitters for preview (use placeholder emails for all roles)
        participants = transaction.participants.all()
        seller = next((p for p in participants if p.role == 'seller' and p.is_primary), None)
        co_seller = next((p for p in participants if p.role == 'co_seller'), None)
        listing_agent = next((p for p in participants if p.role == 'listing_agent'), None)
        
        agent_email = listing_agent.display_email if listing_agent else current_user.email
        agent_name = listing_agent.display_name if listing_agent else f"{current_user.first_name} {current_user.last_name}"
        
        # Normalize Agent/Broker - merged templates may consolidate roles
        # Check what roles actually exist in the merged template
        has_agent = 'Agent' in valid_roles
        has_broker = 'Broker' in valid_roles
        
        # Merge Broker fields into Agent if only Agent exists in merged template
        if 'Broker' in unique_docuseal_roles and has_agent and not has_broker:
            broker_fields = fields_by_docuseal_role.get('Broker', [])
            agent_fields = fields_by_docuseal_role.get('Agent', [])
            fields_by_docuseal_role['Agent'] = agent_fields + broker_fields
            unique_docuseal_roles.discard('Broker')
        elif 'Broker' in unique_docuseal_roles and not has_broker:
            # Broker doesn't exist in merged template, try Agent
            if has_agent:
                fields_by_docuseal_role['Agent'] = fields_by_docuseal_role.get('Broker', [])
                unique_docuseal_roles.add('Agent')
            unique_docuseal_roles.discard('Broker')
        
        # Filter fields to only those that exist in the merged template
        for role_name in list(fields_by_docuseal_role.keys()):
            valid_field_names = valid_fields_by_role.get(role_name, set())
            if valid_field_names:
                fields_by_docuseal_role[role_name] = [
                    f for f in fields_by_docuseal_role[role_name]
                    if f.get('name') in valid_field_names
                ]
        
        # Only use roles that exist in the merged template
        unique_docuseal_roles = unique_docuseal_roles & valid_roles
        
        submitters = []
        for docuseal_role in unique_docuseal_roles:
            if docuseal_role == 'Seller':
                email = seller.display_email if seller else f"seller-preview@preview.local"
                name = seller.display_name if seller else "Seller"
            elif docuseal_role == 'Seller 2':
                if not co_seller or not co_seller.display_email:
                    continue
                email = co_seller.display_email
                name = co_seller.display_name
            elif docuseal_role == 'Agent':
                email = agent_email
                name = agent_name
            else:
                continue
            
            submitters.append(Submitter(
                role=docuseal_role,
                email=email,
                name=name,
                fields=fields_by_docuseal_role.get(docuseal_role, [])
            ))
        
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
        
        # Handle dict vs list response
        if isinstance(pdf_documents, list):
            pdf_doc = pdf_documents[0]
        elif isinstance(pdf_documents, dict):
            if 'documents' in pdf_documents:
                doc_list = pdf_documents['documents']
                pdf_doc = doc_list[0] if doc_list else None
            else:
                pdf_doc = next(iter(pdf_documents.values()), None)
        else:
            pdf_doc = None
        
        if not pdf_doc or not pdf_doc.get('url'):
            return jsonify({
                'success': False,
                'error': 'Could not extract PDF URL from response.'
            }), 404
        
        if uploads:
            import requests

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
    
    if doc.signed_file_path or doc.source_file_path:
        return jsonify(success=True, url=url_for('transactions.view_document_pdf', id=id, doc_id=doc.id),
                       filename=doc.review_filename)

    # A delivered submission is an existing historical artifact. A saved preview is a draft.
    if not (doc.sent_at or doc.signed_at or doc.status in ('sent', 'partially_signed', 'signed')):
        from services.documents import DocumentLoader

        from services.client_portal_auth import is_origen_brokerage

        definition = DocumentLoader.get(doc.template_slug)
        if not uses_template_source(doc) or requires_brokerage_pdf(definition, current_user.organization):
            return jsonify(success=False, error=UPLOAD_GUIDANCE), 409
        if (doc.docuseal_submission_id and not is_origen_brokerage(current_user.organization)
                and (not definition or doc.docuseal_template_id != str(definition.docuseal_template_id))):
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
        
        # DocuSeal may return a list or a dict - handle both formats
        if isinstance(documents, list):
            pdf_doc = documents[0]
        elif isinstance(documents, dict):
            # If it's a dict, get the first value or look for specific keys
            if 'documents' in documents:
                # Nested format: {'documents': [...]}
                doc_list = documents['documents']
                pdf_doc = doc_list[0] if doc_list else None
            else:
                # Direct dict format - get first value
                pdf_doc = next(iter(documents.values()), None)
        else:
            pdf_doc = None
        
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
