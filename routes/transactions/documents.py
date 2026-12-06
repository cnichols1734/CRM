# routes/transactions/documents.py
"""
Document form and filling routes.
"""

from flask import request, jsonify, render_template, redirect, url_for, flash, abort
from flask_login import login_required, current_user
from models import db, Transaction, TransactionDocument, DocumentSignature
from services import audit_service
from services.document_extractor import visible_field_data
from services.transaction_auth import CAP_EDIT, CAP_VIEW, can_edit_transaction, get_transaction_for_user
from services.documents.source_policy import (
    UPLOAD_GUIDANCE, is_delivered_document, needs_brokerage_pdf, requires_brokerage_pdf, unsigned_template_filter,
    uses_template_source,
)
from services.documents.field_resolver import listing_form_values
from . import transactions_bp
from .decorators import transactions_required, document_generation_required
from .helpers import build_prefill_data, initialize_template_draft


def _require_tx(transaction_id, capability=CAP_EDIT):
    """Load + authorize a transaction; abort 403/404 on failure."""
    tx, decision = get_transaction_for_user(transaction_id, capability=capability)
    if not tx:
        abort(403 if decision.reason != 'not_found' else 404)
    return tx


EDITABLE_DOCUMENT_STATUSES = ('pending', 'draft', 'filled', 'generated')


def _editable_template_query(transaction):
    return transaction.documents.filter(
        TransactionDocument.status.in_(EDITABLE_DOCUMENT_STATUSES),
        unsigned_template_filter(),
    )


def _draft_is_editable(doc):
    return (doc.status in EDITABLE_DOCUMENT_STATUSES
            and not (doc.sent_at or doc.signed_at or doc.signed_file_path))


def _updated_draft_fields(doc, submitted):
    existing = doc.field_data or {}
    if doc.template_slug != 'listing-agreement':
        # Preserve the replacement semantics of other full-form editors.
        existing = {key: value for key, value in existing.items() if str(key).startswith('_')}
    changes = visible_field_data(submitted)
    if doc.template_slug == 'listing-agreement':
        # Older integrations can have stored the printed-field names.
        if 'broker_license_number' in existing and 'broker_license' in changes:
            changes.setdefault('broker_license_number', changes['broker_license'])
        if ('broker_printed_name' in existing and 'broker_name' in changes
                and ('broker_name' not in existing or existing['broker_name'] == existing['broker_printed_name'])):
            changes.setdefault('broker_printed_name', changes['broker_name'])
    return {**existing, **changes}


def _is_docuseal_signed(doc):
    """True when the document reached a terminal e-signature state we must not destroy."""
    return doc.status == 'signed' and doc.document_source not in ('completed', 'placeholder')


def _discard_stored_files(paths):
    """Best-effort storage cleanup. A stranded object must never block the DB write."""
    from services.supabase_storage import delete_transaction_document as delete_storage

    for path in {p for p in paths if p}:
        try:
            delete_storage(path)
        except Exception:
            pass


def _discard_split_children(doc):
    """
    Delete the documents that were split out of `doc` and return their storage paths.

    A child is only a view onto pages of its parent's upload, so it cannot outlive
    that upload. Slots the child filled reappear as unfilled expected documents.
    """
    children = TransactionDocument.query.filter_by(parent_document_id=doc.id).all()
    paths = []
    for child in children:
        paths.extend([child.signed_file_path, child.source_file_path])
        db.session.delete(child)
    return paths


# =============================================================================
# DOCUMENT MANAGEMENT
# =============================================================================

@transactions_bp.route('/<int:id>/documents', methods=['POST'])
@login_required
@transactions_required
def add_document(id):
    """Add a document to a transaction."""
    transaction = _require_tx(id, CAP_EDIT)

    try:
        template_slug = request.form.get('template_slug')
        template_name = request.form.get('template_name')
        reason = request.form.get('reason', 'Manually added')
        
        if not template_slug or not template_name:
            return jsonify({'success': False, 'error': 'Document type is required'}), 400
        
        # Check if document already exists
        existing = TransactionDocument.query.filter_by(
            transaction_id=transaction.id,
            template_slug=template_slug
        ).first()
        
        if existing:
            # Check if it's an empty placeholder that can be converted to a template document
            if existing.is_placeholder and existing.status == 'pending' and existing.document_source == 'placeholder':
                # Convert the placeholder to a template-based document
                existing.document_source = 'template'
                existing.is_placeholder = False  # No longer a placeholder since we're generating from template
                existing.included_reason = reason if reason != 'Manually added' else existing.included_reason
                
                initialize_template_draft(existing, transaction, current_user)

                # Log audit event
                audit_service.log_event(
                    event_type='document_placeholder_converted',
                    transaction_id=transaction.id,
                    document_id=existing.id,
                    description=f"Placeholder converted to template document: {existing.template_name}",
                    event_data={
                        'document_slug': template_slug,
                        'conversion_type': 'template'
                    },
                    source='app',
                    actor_id=current_user.id
                )
                
                db.session.commit()
                
                return jsonify({
                    'success': True,
                    'placeholder_updated': True,
                    'message': f'The {template_name} placeholder has been updated. You can now fill out the document.',
                    'document': {
                        'id': existing.id,
                        'name': existing.template_name,
                        'status': existing.status
                    }
                })
            else:
                # Document exists and is not an empty placeholder
                return jsonify({'success': False, 'error': 'This document already exists in the package'}), 400
        
        doc = TransactionDocument(
            organization_id=current_user.organization_id,
            transaction_id=transaction.id,
            template_slug=template_slug,
            template_name=template_name,
            included_reason=reason,
            status='pending'
        )
        initialize_template_draft(doc, transaction, current_user)
        db.session.add(doc)
        db.session.flush()  # Get doc ID

        # Log audit event
        audit_service.log_document_added(doc, reason)

        db.session.commit()

        return jsonify({
            'success': True,
            'document': {
                'id': doc.id,
                'name': doc.template_name,
                'status': doc.status
            }
        })

    except Exception as e:
        db.session.rollback()
        return jsonify({'success': False, 'error': str(e)}), 500


@transactions_bp.route('/<int:id>/documents/add-placeholder', methods=['POST'])
@login_required
@transactions_required
def add_custom_placeholder(id):
    """Add a custom placeholder document to a transaction.

    Used in the placeholder_upload_only workflow to let agents add extra
    documents beyond what the questionnaire generated.  Uses a 'custom-<uuid>'
    slug so it falls outside the document_rules set and survives re-sync.
    """
    import uuid

    transaction = _require_tx(id, CAP_EDIT)

    document_name = (request.form.get('document_name') or '').strip()
    if not document_name:
        data = request.get_json(silent=True) or {}
        document_name = data.get('document_name', '').strip()

    if not document_name:
        return jsonify({'success': False, 'error': 'Document name is required'}), 400

    try:
        custom_slug = f"custom-{uuid.uuid4().hex[:12]}"

        doc = TransactionDocument(
            organization_id=current_user.organization_id,
            transaction_id=transaction.id,
            template_slug=custom_slug,
            template_name=document_name,
            included_reason='Manually added',
            status='pending',
            is_placeholder=True,
            document_source='placeholder'
        )
        db.session.add(doc)
        db.session.flush()

        audit_service.log_document_added(doc, 'Manually added placeholder')

        db.session.commit()

        return jsonify({
            'success': True,
            'document': {
                'id': doc.id,
                'name': doc.template_name,
                'status': doc.status,
                'source': doc.document_source
            }
        })

    except Exception as e:
        db.session.rollback()
        return jsonify({'success': False, 'error': str(e)}), 500


@transactions_bp.route('/<int:id>/documents/<int:doc_id>', methods=['DELETE'])
@login_required
@transactions_required
def remove_document(id, doc_id):
    """Remove a document from a transaction."""
    transaction = _require_tx(id, CAP_EDIT)

    doc = TransactionDocument.query.filter_by(id=doc_id, transaction_id=transaction.id).first_or_404()

    if _is_docuseal_signed(doc):
        return jsonify({
            'success': False,
            'error': 'This document was signed via DocuSeal and cannot be deleted.'
        }), 400

    try:
        # Log audit event before deletion
        audit_service.log_document_removed(transaction.id, doc.id, doc.template_name)

        orphaned_paths = _discard_split_children(doc)
        orphaned_paths.extend([doc.signed_file_path, doc.source_file_path])

        db.session.delete(doc)
        db.session.commit()

        _discard_stored_files(orphaned_paths)
        return jsonify({'success': True})
    except Exception as e:
        db.session.rollback()
        return jsonify({'success': False, 'error': str(e)}), 500


@transactions_bp.route('/<int:id>/documents/<int:doc_id>/form')
@login_required
@transactions_required
def document_form(id, doc_id):
    """Display the form for filling out a document."""
    from services.documents import (
        DocumentLoader, DocumentType, FieldResolver, RoleBuilder, DocuSealClient
    )
    
    transaction = _require_tx(id, CAP_VIEW)

    doc = TransactionDocument.query.filter_by(id=doc_id, transaction_id=transaction.id).first_or_404()
    
    if not _draft_is_editable(doc):
        if doc.signed_file_path or is_delivered_document(doc):
            return redirect(url_for('transactions.view_document_pdf', id=id, doc_id=doc.id))
        return redirect(url_for('transactions.view_transaction', id=id))

    if not uses_template_source(doc):
        if doc.source_file_path:
            return redirect(url_for('transactions.view_document_pdf', id=id, doc_id=doc.id))
        flash(UPLOAD_GUIDANCE, 'info')
        return redirect(url_for('transactions.view_transaction', id=id, _anchor='listing-documents'))

    # Get document definition from new system
    definition = DocumentLoader.get(doc.template_slug)
    
    # Check if this is a preview-only document (like IABS)
    if definition and definition.is_pdf_preview:
        # Build context for field resolution
        context = {
            'user': current_user,
            'transaction': transaction,
            'form': doc.field_data or {},
            'organization': current_user.organization
        }
        
        # Resolve fields from definition
        resolved_fields = FieldResolver.resolve(definition, context)
        
        display_fields = {field.field_key: field.value for field in resolved_fields if field.value is not None}
        display_fields.update(doc.field_data or {})

        preview_info = {
            'embed_src': None,
            'mock_mode': DocuSealClient.is_mock_mode(),
            'error': None
        }
        
        if requires_brokerage_pdf(definition, current_user.organization):
            preview_info.update(error=UPLOAD_GUIDANCE, mock_mode=False, upload_required=True)
        elif not preview_info['mock_mode']:
            try:
                # Build submitters using new system
                submitters = RoleBuilder.build_for_preview(
                    definition, resolved_fields, context
                )
                
                # Create preview submission
                preview_result = DocuSealClient.create_preview_submission(
                    definition.docuseal_template_id,
                    submitters
                )
                
                if preview_result and preview_result.get('slug'):
                    preview_info['embed_src'] = f"https://docuseal.com/s/{preview_result['slug']}"
                    if doc.template_slug != 'iabs' and doc.status != 'pending' and preview_result.get('id'):
                        pdfs = DocuSealClient.get_submission_documents(preview_result['id'])
                        preview_info['print_url'] = DocuSealClient.first_pdf_document(pdfs).get('url')
            except Exception as e:
                preview_info['error'] = str(e)
        
        # Build config object for template compatibility
        config = type('Config', (), {
            'name': definition.name,
            'color': definition.display.color,
            'icon': definition.display.icon
        })()
        
        # Use appropriate preview template based on document type
        # IABS needs agent/supervisor info display, others just need simple preview
        if doc.template_slug == 'iabs':
            template_name = 'transactions/iabs_preview.html'
        else:
            template_name = 'transactions/simple_preview.html'
        
        return render_template(
            template_name,
            transaction=transaction,
            document=doc,
            document_config=config,
            preview_info=preview_info,
            display_fields=display_fields,
            can_edit=can_edit_transaction(transaction).allowed
        )
    
    # Get participants for the form
    participants = transaction.participants.all()
    
    # Prefill data from transaction and intake
    prefill_data = build_prefill_data(transaction, participants)
    
    # Merge with any existing field data
    if doc.field_data:
        fields = listing_form_values(doc.field_data) if doc.template_slug == 'listing-agreement' else doc.field_data
        prefill_data.update(fields)
    
    # Use form template from definition if available
    if definition and definition.is_form_driven and definition.form:
        template_name = f"transactions/{definition.form.template}"
        return render_template(
            template_name,
            transaction=transaction,
            document=doc,
            participants=participants,
            prefill_data=prefill_data
        )
    
    # Fallback to hardcoded templates for documents not yet in new system
    if doc.template_slug == 'listing-agreement':
        return render_template(
            'transactions/listing_agreement_form.html',
            transaction=transaction,
            document=doc,
            participants=participants,
            prefill_data=prefill_data
        )
    
    if doc.template_slug == 'hoa-addendum':
        return render_template(
            'transactions/hoa_addendum_form.html',
            transaction=transaction,
            document=doc,
            participants=participants,
            prefill_data=prefill_data
        )
    
    if doc.template_slug == 'flood-hazard':
        return render_template(
            'transactions/flood_hazard_form.html',
            transaction=transaction,
            document=doc,
            participants=participants,
            prefill_data=prefill_data
        )
    
    if doc.template_slug == 'seller-net-proceeds':
        return render_template(
            'transactions/seller_net_proceeds_form.html',
            transaction=transaction,
            document=doc,
            participants=participants,
            prefill_data=prefill_data
        )
    
    # Default generic form
    return render_template(
        'transactions/document_form.html',
        transaction=transaction,
        document=doc,
        participants=participants,
        prefill_data=prefill_data
    )


@transactions_bp.route('/<int:id>/documents/<int:doc_id>/form', methods=['POST'])
@login_required
@transactions_required
def save_document_form(id, doc_id):
    """Save the document form data."""
    transaction = _require_tx(id, CAP_EDIT)

    doc = (TransactionDocument.query.filter_by(id=doc_id, transaction_id=transaction.id)
           .with_for_update().first_or_404())
    
    if not _draft_is_editable(doc):
        return jsonify({'success': False, 'error': 'This document is no longer a draft.'}), 409

    try:
        # Get form data
        if request.is_json:
            field_data = request.get_json().get('field_data', {})
        else:
            # Convert form data to dict
            field_data = {}
            for key in request.form:
                if key.startswith('field_'):
                    field_data[key[6:]] = request.form.get(key)
        
        # Track changed fields for audit
        previous_fields = doc.field_data or {}
        old_fields = set(visible_field_data(previous_fields))
        new_fields = set(field_data.keys())
        changed_fields = list(new_fields - old_fields) if old_fields != new_fields else list(new_fields)

        from services.documents import DocumentLoader
        definition = DocumentLoader.get(doc.template_slug)
        if uses_template_source(doc) and definition and definition.is_pdf_preview:
            if doc.status == 'pending':
                initialize_template_draft(doc, transaction, current_user)
            doc.field_data = {**(doc.field_data or {}), **visible_field_data(field_data)}
        else:
            doc.field_data = _updated_draft_fields(doc, field_data)
        if doc.docuseal_submission_id and uses_template_source(doc) and doc.field_data != previous_fields:
            doc.docuseal_submission_id = None
        doc.status = 'filled'

        # Log audit event
        audit_service.log_document_filled(doc, changed_fields)

        try:
            from services.seller_workflow import sync_offer_version_from_document
            sync_offer_version_from_document(doc.id)
        except Exception:
            pass

        db.session.commit()

        if request.is_json:
            return jsonify({'success': True, 'status': doc.status})
        else:
            # Check if this is "Save & Continue" (redirect to preview) or just "Save Draft"
            action = request.form.get('submit_action', 'save')

            if action == 'continue':
                # Redirect to document preview
                return redirect(url_for('transactions.document_preview', id=id, doc_id=doc_id))
            else:
                flash('Document form saved successfully!', 'success')
                return redirect(url_for('transactions.view_transaction', id=id))
            
    except Exception as e:
        db.session.rollback()
        if request.is_json:
            return jsonify({'success': False, 'error': str(e)}), 500
        else:
            flash(f'Error saving form: {str(e)}', 'error')
            return redirect(url_for('transactions.document_form', id=id, doc_id=doc_id))


# =============================================================================
# FILL ALL DOCUMENTS
# =============================================================================

@transactions_bp.route('/<int:id>/documents/fill-all')
@login_required
@transactions_required
def fill_all_documents(id):
    """
    Show a combined form experience for filling multiple documents at once.
    Includes documents with specialized form UIs and preview-only documents.
    Form UI documents are shown first, followed by preview-only documents as PDF embeds.
    """
    from services.documents import (
        DocumentLoader, DocumentType, FieldResolver, RoleBuilder, DocuSealClient
    )
    
    transaction = _require_tx(id, CAP_VIEW)

    # Get all loaded document definitions
    all_definitions = DocumentLoader.get_sorted()
    form_driven_slugs = [d.slug for d in all_definitions if d.is_form_driven]
    preview_slugs = [d.slug for d in all_definitions if d.is_pdf_preview]
    
    # Get all documents for this transaction that have specialized forms
    documents = _editable_template_query(transaction).filter(
        TransactionDocument.template_slug.in_(form_driven_slugs)
    ).order_by(TransactionDocument.created_at).all()
    # Always show listing agreement first in the fill-all UI
    documents = sorted(documents, key=lambda d: (0 if d.template_slug == 'listing-agreement' else 1, d.created_at))
    
    # Get preview-only documents (like IABS)
    preview_documents = _editable_template_query(transaction).filter(
        TransactionDocument.template_slug.in_(preview_slugs)
    ).order_by(TransactionDocument.created_at).all()
    
    # Get static documents (uploaded PDFs, no signing required)
    static_documents = transaction.documents.filter(
        TransactionDocument.document_source == 'static',
        TransactionDocument.status == 'filled'
    ).order_by(TransactionDocument.created_at).all()
    
    # Get external documents (uploaded PDFs with signature fields)
    external_documents = transaction.documents.filter(
        TransactionDocument.document_source == 'external',
        TransactionDocument.status == 'filled'
    ).order_by(TransactionDocument.created_at).all()
    
    if not documents and not preview_documents and not static_documents and not external_documents:
        flash('No documents available to fill. Use individual document fill for other documents.', 'info')
        return redirect(url_for('transactions.view_transaction', id=id))
    
    # Get participants for prefill
    participants = transaction.participants.all()
    
    # Build prefill data (shared across all documents)
    prefill_data = build_prefill_data(transaction, participants)
    
    # Keep each listing draft's saved terms local to its own form.
    listing_prefills = {
        doc.id: {**prefill_data, **listing_form_values(visible_field_data(doc.field_data))}
        for doc in documents if doc.template_slug == 'listing-agreement'
    }

    # Merge in any existing field data from all documents
    for doc in documents:
        if doc.field_data:
            # Prefix document-specific fields with doc slug to avoid collisions
            for key, value in visible_field_data(doc.field_data).items():
                # Store both prefixed (for doc-specific) and unprefixed (for shared fields)
                prefill_data[f"{doc.template_slug}_{key}"] = value
                # Also store unprefixed for shared fields
                if key not in prefill_data:
                    prefill_data[key] = value
    
    # Build doc_configs from new system for template compatibility
    doc_configs = {}
    for doc in documents:
        definition = DocumentLoader.get(doc.template_slug)
        if definition:
            # Create a compatible config object
            doc_configs[doc.template_slug] = type('Config', (), {
                'slug': definition.slug,
                'name': definition.name,
                'partial_template': f"transactions/partials/{definition.form.partial}" if definition.form else None,
                'color': definition.display.color,
                'icon': definition.display.icon,
                'sort_order': definition.display.sort_order,
                'section_color_var': definition.display.color,
                'badge_classes': f"bg-opacity-10 text-opacity-90",
                'gradient_class': f"from-opacity-50 to-opacity-60"
            })()
    
    # Create preview submissions for preview-only documents using new system
    preview_data = []
    for doc in preview_documents:
        definition = DocumentLoader.get(doc.template_slug)
        if not definition:
            continue
        
        # Build context for field resolution
        context = {
            'user': current_user,
            'transaction': transaction,
            'form': doc.field_data or {},
            'organization': current_user.organization
        }
        
        # Resolve fields from definition
        resolved_fields = FieldResolver.resolve(definition, context)
        
        # Build compatible config object
        config = type('Config', (), {
            'name': definition.name,
            'color': definition.display.color,
            'icon': definition.display.icon
        })()
        
        preview_info = {
            'doc': doc,
            'config': config,
            'embed_src': None,
            'mock_mode': DocuSealClient.is_mock_mode(),
            'error': None
        }
        
        if requires_brokerage_pdf(definition, current_user.organization):
            preview_info.update(error=UPLOAD_GUIDANCE, mock_mode=False, upload_required=True)
        elif not preview_info['mock_mode']:
            try:
                # Build submitters using new system
                submitters = RoleBuilder.build_for_preview(
                    definition, resolved_fields, context
                )
                
                # Create preview submission
                preview_result = DocuSealClient.create_preview_submission(
                    definition.docuseal_template_id,
                    submitters
                )
                
                if preview_result and preview_result.get('slug'):
                    preview_info['embed_src'] = f"https://docuseal.com/s/{preview_result['slug']}"
            except Exception as e:
                preview_info['error'] = str(e)
        
        preview_data.append(preview_info)
    
    return render_template(
        'transactions/fill_all_documents.html',
        transaction=transaction,
        documents=documents,
        participants=participants,
        prefill_data=prefill_data,
        listing_prefills=listing_prefills,
        can_edit=can_edit_transaction(transaction).allowed,
        doc_configs=doc_configs,  # Pass configs for dynamic template rendering
        preview_data=preview_data,  # Preview-only documents with embed URLs
        has_preview_docs=len(preview_data) > 0,
        static_documents=static_documents,  # Static PDFs (uploaded, no signing)
        has_static_docs=len(static_documents) > 0,
        external_documents=external_documents,  # External PDFs with signature fields
        has_external_docs=len(external_documents) > 0
    )


@transactions_bp.route('/<int:id>/documents/fill-all', methods=['POST'])
@login_required
@transactions_required
def save_all_documents(id):
    """
    Save form data for multiple documents at once.
    Form fields are prefixed with doc slug to separate document-specific data.
    """
    from services.documents import DocumentLoader
    
    transaction = _require_tx(id, CAP_EDIT)

    # Get form-driven document slugs from new system
    all_definitions = DocumentLoader.get_sorted()
    form_driven_slugs = [d.slug for d in all_definitions if d.is_form_driven]
    
    # Get documents with specialized forms
    documents = _editable_template_query(transaction).filter(
        TransactionDocument.template_slug.in_(form_driven_slugs)
    ).order_by(TransactionDocument.id).with_for_update().all()
    
    try:
        for doc in documents:
            # Extract fields for this document
            field_data = {}
            doc_prefix = f"doc_{doc.id}_field_"
            
            for key in request.form:
                if key.startswith(doc_prefix):
                    # Remove the doc-specific prefix and 'field_' prefix
                    field_name = key[len(doc_prefix):]
                    field_data[field_name] = request.form.get(key)
            
            # Only update if we have data for this doc
            if field_data:
                updated = _updated_draft_fields(doc, field_data)
                if updated != (doc.field_data or {}):
                    doc.docuseal_submission_id = None
                doc.field_data = updated
                doc.status = 'filled'
        
        # Confirm only the pending previews the agent actually saw on this page.
        preview_ids = request.form.getlist('pending_preview_id', type=int)
        saved_previews = 0
        if preview_ids:
            pending = _editable_template_query(transaction).filter(
                TransactionDocument.id.in_(preview_ids),
                TransactionDocument.status == 'pending',
            ).order_by(TransactionDocument.id).with_for_update()
            for doc in pending:
                definition = DocumentLoader.get(doc.template_slug)
                if (definition and definition.is_pdf_preview
                        and not requires_brokerage_pdf(definition, current_user.organization)):
                    initialize_template_draft(doc, transaction, current_user)
                    saved_previews += 1

        db.session.commit()
        
        # Check if this is "Save All & Continue" (redirect to preview) or just "Save All Drafts"
        action = request.form.get('submit_action', 'save')
        
        if action == 'continue':
            # Redirect directly to preview page with actual PDFs and send button
            return redirect(url_for('transactions.preview_all_documents', id=id))
        else:
            # Just saving drafts - go back to fill form
            flash(f'Successfully saved {len(documents) + saved_previews} document(s) as drafts.', 'success')
            return redirect(url_for('transactions.fill_all_documents', id=id))
        
    except Exception as e:
        db.session.rollback()
        flash(f'Error saving documents: {str(e)}', 'error')
        return redirect(url_for('transactions.fill_all_documents', id=id))


# =============================================================================
# UPLOAD SCANNED SIGNED DOCUMENT
# =============================================================================

@transactions_bp.route('/<int:id>/documents/<int:doc_id>/upload-scan', methods=['POST'])
@login_required
@transactions_required
def upload_scanned_document(id, doc_id):
    """
    Upload a scanned signed document for physical signature workflow.
    
    Accepts a PDF file upload when an agent has printed, gotten physical
    signatures, and scanned the signed document.
    """
    from datetime import datetime
    from services.intake_service import post_upload_processing
    from services.supabase_storage import upload_scanned_document as upload_scan
    
    transaction = _require_tx(id, CAP_EDIT)

    doc = TransactionDocument.query.filter_by(id=doc_id, transaction_id=transaction.id).first_or_404()
    
    # Document must be filled/generated to upload a scan
    if doc.status not in ['filled', 'generated']:
        return jsonify({
            'success': False,
            'error': f'Cannot upload scan for document in "{doc.status}" status. Document must be filled first.'
        }), 400
    
    # Check if file was uploaded
    if 'file' not in request.files:
        return jsonify({'success': False, 'error': 'No file uploaded'}), 400
    
    file = request.files['file']
    
    if file.filename == '':
        return jsonify({'success': False, 'error': 'No file selected'}), 400
    
    # Validate file type (PDF only for legal documents)
    allowed_extensions = {'pdf'}
    file_ext = file.filename.rsplit('.', 1)[1].lower() if '.' in file.filename else ''
    
    if file_ext not in allowed_extensions:
        return jsonify({
            'success': False,
            'error': 'Only PDF files are allowed for scanned documents'
        }), 400
    
    # Read file data
    file_data = file.read()
    file_size = len(file_data)
    
    # Validate file size (max 25MB for scanned documents)
    max_size = 25 * 1024 * 1024  # 25 MB
    if file_size > max_size:
        return jsonify({
            'success': False,
            'error': 'File too large. Maximum size is 25MB.'
        }), 400
    
    try:
        # Upload to Supabase
        result = upload_scan(
            transaction_id=transaction.id,
            doc_id=doc.id,
            file_data=file_data,
            original_filename=file.filename,
            content_type='application/pdf'
        )
        
        # Update document record
        doc.signed_file_path = result['path']
        doc.signed_file_size = result['size']
        doc.signed_original_filename = file.filename
        doc.signed_at = datetime.utcnow()
        doc.status = 'signed'
        doc.signing_method = 'physical'
        doc.extraction_status = 'pending'
        doc.extraction_error = None
        doc.field_data = None
        
        # Log audit event
        audit_service.log_document_signed_physical(
            document=doc,
            file_size=file_size,
            original_filename=file.filename,
            actor_id=current_user.id
        )
        
        db.session.commit()
        post_upload_processing(doc)
        
        return jsonify({
            'success': True,
            'message': 'Scanned document uploaded successfully',
            'document': {
                'id': doc.id,
                'status': doc.status,
                'signing_method': doc.signing_method,
                'signed_at': doc.signed_at.isoformat() if doc.signed_at else None,
                'file_size': file_size
            }
        })
        
    except Exception as e:
        db.session.rollback()
        return jsonify({'success': False, 'error': str(e)}), 500


# =============================================================================
# UPLOAD STATIC DOCUMENT TO PLACEHOLDER (NO SIGNING)
# =============================================================================

@transactions_bp.route('/<int:id>/documents/<int:doc_id>/upload-static', methods=['POST'])
@login_required
@transactions_required
def upload_static_document(id, doc_id):
    """
    Upload a static PDF to a placeholder document (no signing required).
    
    This is used when an agent has a pre-filled document that just needs
    to be included in the final package without any signatures.
    """
    from datetime import datetime
    from services.intake_service import post_upload_processing
    from services.supabase_storage import upload_external_document as upload_static
    
    transaction = _require_tx(id, CAP_EDIT)

    doc = TransactionDocument.query.filter_by(id=doc_id, transaction_id=transaction.id).first_or_404()
    
    replacing_stock = needs_brokerage_pdf(doc, current_user.organization)
    may_upload_static = doc.is_placeholder or replacing_stock or doc.document_source == 'static'
    if not _draft_is_editable(doc) or not may_upload_static:
        return jsonify(success=False, error='Choose an open document slot for this PDF.'), 400
    
    # Check if file was uploaded
    if 'file' not in request.files:
        return jsonify({'success': False, 'error': 'No file uploaded'}), 400
    
    file = request.files['file']
    
    if file.filename == '':
        return jsonify({'success': False, 'error': 'No file selected'}), 400
    
    # Validate file type (PDF only)
    allowed_extensions = {'pdf'}
    file_ext = file.filename.rsplit('.', 1)[1].lower() if '.' in file.filename else ''
    
    if file_ext not in allowed_extensions:
        return jsonify({
            'success': False,
            'error': 'Only PDF files are allowed'
        }), 400
    
    # Read file data
    file_data = file.read()
    file_size = len(file_data)
    
    # Validate file size (max 25MB)
    max_size = 25 * 1024 * 1024
    if file_size > max_size:
        return jsonify({
            'success': False,
            'error': 'File too large. Maximum size is 25MB.'
        }), 400
    
    try:
        # Upload to Supabase
        result = upload_static(
            transaction_id=transaction.id,
            file_data=file_data,
            original_filename=file.filename,
            content_type='application/pdf'
        )
        
        # Update document record
        if replacing_stock:
            doc.docuseal_template_id = None
            doc.docuseal_submission_id = None
        doc.source_file_path = result['path']
        doc.signed_original_filename = file.filename
        doc.document_source = 'static'
        doc.status = 'filled'
        doc.updated_at = datetime.utcnow()
        doc.extraction_status = 'pending'
        doc.extraction_error = None
        doc.field_data = None
        
        # Log audit event
        audit_service.log_event(
            event_type='document_uploaded_static',
            transaction_id=transaction.id,
            document_id=doc.id,
            description=f"Static document uploaded to placeholder: {doc.template_name}",
            event_data={
                'document_name': doc.template_name,
                'original_filename': file.filename,
                'file_size': file_size,
                'storage_path': result['path']
            },
            source='app',
            actor_id=current_user.id
        )
        
        db.session.commit()
        post_upload_processing(doc)
        
        return jsonify({
            'success': True,
            'message': 'Document uploaded successfully',
            'document': {
                'id': doc.id,
                'name': doc.template_name,
                'status': doc.status,
                'source': doc.document_source
            }
        })
        
    except Exception as e:
        db.session.rollback()
        return jsonify({'success': False, 'error': str(e)}), 500


# =============================================================================
# FULFILL PLACEHOLDER (upload completed/signed document to an existing placeholder)
# =============================================================================

@transactions_bp.route('/<int:id>/documents/<int:doc_id>/fulfill', methods=['POST'])
@login_required
@transactions_required
def fulfill_placeholder_document(id, doc_id):
    """
    Upload a completed/signed PDF to fulfill an existing placeholder document.

    Used in the placeholder_upload_only workflow where agents create and sign
    documents externally (e.g. in ZipForms) then upload the finished PDF here.
    Sets status='signed', document_source='completed' so the document counts
    as terminal/complete in progress tracking.

    This path already knows the template slug and transaction stage. Post-upload
    processing runs the same extraction + Bob review as the main upload button,
    so listing-slot uploads (listing agreement, seller disclosure, etc.) are
    reviewed as listing paperwork, not as buyer-offer packages.
    """
    from datetime import datetime
    from services.supabase_storage import upload_external_document as upload_storage
    from services.intake_service import post_upload_processing

    transaction = _require_tx(id, CAP_EDIT)

    doc = TransactionDocument.query.get_or_404(doc_id)

    if doc.transaction_id != transaction.id:
        return jsonify({'success': False, 'error': 'Document not found'}), 404

    # Allow upload for any doc that hasn't reached a terminal DocuSeal-signed
    # state. This covers: pending placeholders (initial upload), completed docs
    # (replace), and legacy template/external/hybrid docs in any pre-signed
    # state that are now part of a placeholder-mode transaction.
    if _is_docuseal_signed(doc):
        return jsonify({
            'success': False,
            'error': 'This document was signed via DocuSeal and cannot be replaced through upload.'
        }), 400

    if 'file' not in request.files:
        return jsonify({'success': False, 'error': 'No file uploaded'}), 400

    file = request.files['file']

    if file.filename == '':
        return jsonify({'success': False, 'error': 'No file selected'}), 400

    allowed_extensions = {'pdf'}
    file_ext = file.filename.rsplit('.', 1)[1].lower() if '.' in file.filename else ''

    if file_ext not in allowed_extensions:
        return jsonify({
            'success': False,
            'error': 'Only PDF files are allowed'
        }), 400

    file_data = file.read()
    file_size = len(file_data)

    max_size = 25 * 1024 * 1024
    if file_size > max_size:
        return jsonify({
            'success': False,
            'error': 'File too large. Maximum size is 25MB.'
        }), 400

    try:
        result = upload_storage(
            transaction_id=transaction.id,
            file_data=file_data,
            original_filename=file.filename,
            content_type='application/pdf'
        )

        is_replace = doc.status == 'signed' and doc.signed_file_path
        stale_paths = []
        old_path = doc.signed_file_path if is_replace else None

        if is_replace:
            # Pages split out of the previous upload no longer describe this
            # document, and the old packet the split ran against is dead weight.
            stale_paths.extend(_discard_split_children(doc))
            stale_paths.append(doc.source_file_path)
            doc.source_file_path = None
            doc.page_start = None
            doc.page_end = None
            doc.split_source = None

        doc.signed_file_path = result['path']
        doc.signed_file_size = file_size
        doc.signed_original_filename = file.filename
        doc.signed_at = datetime.utcnow()
        doc.status = 'signed'
        doc.document_source = 'completed'
        doc.is_placeholder = False
        doc.updated_at = datetime.utcnow()

        doc.extraction_status = 'pending'
        doc.extraction_error = None
        doc.field_data = None

        event_data = {
            'document_name': doc.template_name,
            'document_slug': doc.template_slug,
            'original_filename': file.filename,
            'file_size': file_size,
            'storage_path': result['path']
        }
        if is_replace and old_path:
            event_data['replaced_file_path'] = old_path

        event_desc = f"Document replaced: {doc.template_name}" if is_replace else f"Placeholder fulfilled with uploaded document: {doc.template_name}"
        audit_service.log_event(
            event_type='document_placeholder_fulfilled',
            transaction_id=transaction.id,
            document_id=doc.id,
            description=event_desc,
            event_data=event_data,
            source='app',
            actor_id=current_user.id
        )

        db.session.commit()

        if is_replace:
            _discard_stored_files(stale_paths + [old_path])

        response_payload = {
            'success': True,
            'message': 'Document uploaded successfully',
            'document': {
                'id': doc.id,
                'name': doc.template_name,
                'template_slug': doc.template_slug,
                'status': doc.status,
                'source': doc.document_source,
                'signed_file_path': doc.signed_file_path,
                'extraction_status': doc.extraction_status
            }
        }

        post_upload_processing(doc)

        return jsonify(response_payload)

    except Exception as e:
        db.session.rollback()
        return jsonify({'success': False, 'error': str(e)}), 500


# =============================================================================
# UPLOAD FOR SIGNATURE (PLACEHOLDER TO EXTERNAL)
# =============================================================================

@transactions_bp.route('/<int:id>/documents/<int:doc_id>/upload-for-signature', methods=['POST'])
@login_required
@transactions_required
@document_generation_required
def upload_placeholder_for_signature(id, doc_id):
    """
    Upload a PDF to a placeholder document and prepare it for e-signature.
    
    This converts the placeholder to an external document and redirects
    to the field editor for signature placement.
    """
    from datetime import datetime
    from services.intake_service import post_upload_processing
    from services.supabase_storage import upload_external_document as upload_external
    
    transaction = _require_tx(id, CAP_EDIT)

    doc = TransactionDocument.query.filter_by(id=doc_id, transaction_id=transaction.id).first_or_404()
    
    replacing_stock = needs_brokerage_pdf(doc, current_user.organization)
    if not _draft_is_editable(doc) or not (doc.is_placeholder or replacing_stock):
        return jsonify(success=False, error='Choose an open document slot for this PDF.'), 400
    
    # Check if file was uploaded
    if 'file' not in request.files:
        return jsonify({'success': False, 'error': 'No file uploaded'}), 400
    
    file = request.files['file']
    
    if file.filename == '':
        return jsonify({'success': False, 'error': 'No file selected'}), 400
    
    # Validate file type (PDF only)
    allowed_extensions = {'pdf'}
    file_ext = file.filename.rsplit('.', 1)[1].lower() if '.' in file.filename else ''
    
    if file_ext not in allowed_extensions:
        return jsonify({
            'success': False,
            'error': 'Only PDF files are allowed'
        }), 400
    
    # Read file data
    file_data = file.read()
    file_size = len(file_data)
    
    # Validate file size (max 25MB)
    max_size = 25 * 1024 * 1024
    if file_size > max_size:
        return jsonify({
            'success': False,
            'error': 'File too large. Maximum size is 25MB.'
        }), 400
    
    try:
        # Upload to Supabase
        result = upload_external(
            transaction_id=transaction.id,
            file_data=file_data,
            original_filename=file.filename,
            content_type='application/pdf'
        )
        
        # Update document record - convert placeholder to external
        if replacing_stock:
            doc.docuseal_template_id = None
            doc.docuseal_submission_id = None
        doc.source_file_path = result['path']
        doc.signed_original_filename = file.filename
        doc.document_source = 'external'
        doc.status = 'pending'  # Will become 'filled' after fields are placed
        doc.field_placements = []  # Initialize empty field placements
        doc.updated_at = datetime.utcnow()
        doc.extraction_status = 'pending'
        doc.extraction_error = None
        doc.field_data = None
        
        # Log audit event
        audit_service.log_event(
            event_type='document_uploaded_external',
            transaction_id=transaction.id,
            document_id=doc.id,
            description=f"Placeholder converted to external document for signature: {doc.template_name}",
            event_data={
                'document_name': doc.template_name,
                'original_filename': file.filename,
                'file_size': file_size,
                'storage_path': result['path'],
                'was_placeholder': bool(doc.is_placeholder)
            },
            source='app',
            actor_id=current_user.id
        )
        
        db.session.commit()
        post_upload_processing(doc)
        
        return jsonify({
            'success': True,
            'message': 'Document uploaded successfully',
            'document': {
                'id': doc.id,
                'name': doc.template_name,
                'status': doc.status,
                'source': doc.document_source
            },
            'redirect_url': url_for('transactions.document_field_editor', id=transaction.id, doc_id=doc.id)
        })
        
    except Exception as e:
        db.session.rollback()
        return jsonify({'success': False, 'error': str(e)}), 500


# =============================================================================
# UPLOAD EXTERNAL DOCUMENT (AD-HOC SIGNING)
# =============================================================================

@transactions_bp.route('/<int:id>/documents/upload-external', methods=['POST'])
@login_required
@transactions_required
def upload_external_document(id):
    """
    Upload an external document for ad-hoc signing.
    
    This is used when an agent receives a document from another party
    (e.g., buyer's agent) that needs signatures from our client.
    
    Creates a new TransactionDocument with document_source='external'.
    The agent will then use the field editor to place signature fields.
    """
    from datetime import datetime
    from services.intake_service import post_upload_processing
    from services.supabase_storage import upload_external_document as upload_external
    
    transaction = _require_tx(id, CAP_EDIT)

    # Check if file was uploaded
    if 'file' not in request.files:
        return jsonify({'success': False, 'error': 'No file uploaded'}), 400
    
    file = request.files['file']
    
    if file.filename == '':
        return jsonify({'success': False, 'error': 'No file selected'}), 400
    
    # Get document name from form
    document_name = request.form.get('document_name', '').strip()
    if not document_name:
        # Use filename without extension as default name
        document_name = file.filename.rsplit('.', 1)[0] if '.' in file.filename else file.filename
    
    # Validate file type (PDF only)
    allowed_extensions = {'pdf'}
    file_ext = file.filename.rsplit('.', 1)[1].lower() if '.' in file.filename else ''
    
    if file_ext not in allowed_extensions:
        return jsonify({
            'success': False,
            'error': 'Only PDF files are allowed'
        }), 400
    
    # Read file data
    file_data = file.read()
    file_size = len(file_data)
    
    # Validate file size (max 25MB)
    max_size = 25 * 1024 * 1024
    if file_size > max_size:
        return jsonify({
            'success': False,
            'error': 'File too large. Maximum size is 25MB.'
        }), 400
    
    try:
        # Upload to Supabase
        result = upload_external(
            transaction_id=transaction.id,
            file_data=file_data,
            original_filename=file.filename,
            content_type='application/pdf'
        )
        
        # Create TransactionDocument record
        doc = TransactionDocument(
            organization_id=current_user.organization_id,
            transaction_id=transaction.id,
            template_slug='external',  # Special slug for external docs
            template_name=document_name,
            status='pending',  # Will become 'ready' after fields are placed
            document_source='external',
            source_file_path=result['path'],
            signed_original_filename=file.filename,
            field_placements=[],  # Will be populated in field editor
            extraction_status='pending',
        )
        
        db.session.add(doc)
        db.session.commit()
        
        # Log audit event
        audit_service.log_event(
            event_type='document_uploaded_external',
            transaction_id=transaction.id,
            document_id=doc.id,
            description=f"External document uploaded: {document_name}",
            event_data={
                'document_name': document_name,
                'original_filename': file.filename,
                'file_size': file_size,
                'storage_path': result['path']
            },
            source='app',
            actor_id=current_user.id
        )
        db.session.commit()
        post_upload_processing(doc)
        
        return jsonify({
            'success': True,
            'message': 'External document uploaded successfully',
            'document': {
                'id': doc.id,
                'name': doc.template_name,
                'status': doc.status,
                'source': doc.document_source
            },
            'redirect_url': url_for('transactions.document_field_editor', id=transaction.id, doc_id=doc.id)
        })
        
    except Exception as e:
        db.session.rollback()
        return jsonify({'success': False, 'error': str(e)}), 500


# =============================================================================
# UPLOAD COMPLETED DOCUMENT (NO SIGNING REQUIRED)
# =============================================================================

@transactions_bp.route('/<int:id>/documents/upload-completed', methods=['POST'])
@login_required
@transactions_required
def upload_completed_document(id):
    """
    Upload one or more completed PDFs that don't require signatures.

    Accepts ``files`` (multi) or legacy ``file`` (single). Used for surveys,
    disclosures, addenda, or any document to include as-is.

    Optional form fields (backward compatible):
    ``scope``, ``offer_id``, ``create_new_offer``, ``template_slug``.
    When several files are uploaded with ``create_new_offer``, the first file
    opens the offer and the rest attach to it. Prefer leaving ``template_slug``
    blank so BOB identifies each PDF.
    """
    from services.intake_service import post_upload_processing
    from services.supabase_storage import upload_external_document as upload_storage
    from services.document_classification_confirm import build_routing_context_payload
    from services.scoped_document_intake import (
        ScopedIntakeError,
        VALID_SCOPES,
        attach_document_to_scope,
        is_canonical_slug,
    )

    transaction = _require_tx(id, CAP_EDIT)

    files = request.files.getlist('files') or request.files.getlist('file')
    files = [f for f in files if f and f.filename]
    if not files:
        return jsonify({'success': False, 'error': 'No file uploaded'}), 400
    if len(files) > 20:
        return jsonify({
            'success': False,
            'error': 'Upload up to 20 PDFs at a time.',
        }), 400

    form_document_name = request.form.get('document_name', '').strip()
    scope = (request.form.get('scope') or '').strip().lower() or None
    template_slug = (request.form.get('template_slug') or 'completed').strip().lower()
    if template_slug and not is_canonical_slug(template_slug):
        return jsonify({
            'success': False,
            'error': 'Unsupported document type.',
            'code': 'invalid_slug',
        }), 400
    offer_id_raw = request.form.get('offer_id')
    offer_id = None
    if offer_id_raw not in (None, '', '0'):
        try:
            offer_id = int(offer_id_raw)
        except (TypeError, ValueError):
            return jsonify({
                'success': False,
                'error': 'Invalid offer.',
                'code': 'invalid_offer',
            }), 400
    create_new_offer = str(
        request.form.get('create_new_offer') or ''
    ).strip().lower() in ('1', 'true', 'yes', 'on')

    if scope and scope not in VALID_SCOPES:
        return jsonify({
            'success': False,
            'error': 'Invalid document scope.',
            'code': 'invalid_scope',
        }), 400

    max_size = 25 * 1024 * 1024
    uploaded = []
    last_scope_result = None

    try:
        for index, file in enumerate(files):
            file_ext = (
                file.filename.rsplit('.', 1)[1].lower()
                if '.' in file.filename
                else ''
            )
            if file_ext != 'pdf':
                db.session.rollback()
                return jsonify({
                    'success': False,
                    'error': f'{file.filename}: only PDF files are allowed',
                }), 400

            file_data = file.read()
            file_size = len(file_data)
            if file_size > max_size:
                db.session.rollback()
                return jsonify({
                    'success': False,
                    'error': f'{file.filename}: file too large. Maximum size is 25MB.',
                }), 400

            # Multi-file: name each from its filename so HOA/MUD don't share one label.
            if form_document_name and len(files) == 1:
                document_name = form_document_name
            else:
                document_name = (
                    file.filename.rsplit('.', 1)[0]
                    if '.' in file.filename
                    else file.filename
                )

            result = upload_storage(
                transaction_id=transaction.id,
                file_data=file_data,
                original_filename=file.filename,
                content_type='application/pdf',
            )

            # Multi-upload with a specific type still lets BOB retag via identity.
            per_file_slug = template_slug or 'completed'
            if len(files) > 1 and per_file_slug not in ('', 'completed'):
                # Same explicit type on every file is almost always wrong for a
                # mixed listing pack — default to identify-each.
                per_file_slug = 'completed'

            doc = TransactionDocument(
                organization_id=current_user.organization_id,
                transaction_id=transaction.id,
                template_slug=per_file_slug or 'completed',
                template_name=document_name,
                status='signed',
                document_source='completed',
                signed_file_path=result['path'],
                signed_file_size=file_size,
                signed_original_filename=file.filename,
                field_placements=[],
                extraction_status='pending',
                sent_by_id=current_user.id,
            )
            db.session.add(doc)
            db.session.flush()

            scope_result = None
            if scope:
                try:
                    # First file may create the offer; later files attach to it.
                    scope_result = attach_document_to_scope(
                        transaction=transaction,
                        document=doc,
                        actor_id=current_user.id,
                        scope=scope,
                        offer_id=offer_id,
                        create_new_offer=create_new_offer and index == 0 and offer_id is None,
                        template_slug=per_file_slug,
                        template_name=document_name,
                    )
                    if scope_result and scope_result.get('offer_id'):
                        offer_id = scope_result['offer_id']
                    last_scope_result = scope_result
                except ScopedIntakeError as exc:
                    db.session.rollback()
                    return jsonify({
                        'success': False,
                        'error': str(exc),
                        'code': exc.code,
                    }), 400

            audit_service.log_event(
                event_type='document_uploaded_completed',
                transaction_id=transaction.id,
                document_id=doc.id,
                description=f"Completed document uploaded: {document_name}",
                event_data={
                    'document_name': document_name,
                    'original_filename': file.filename,
                    'file_size': file_size,
                    'storage_path': result['path'],
                    'scope': scope,
                    'offer_id': (scope_result or {}).get('offer_id'),
                    'batch_index': index,
                    'batch_count': len(files),
                },
                source='app',
                actor_id=current_user.id,
            )
            uploaded.append(doc)

        db.session.commit()
        for doc in uploaded:
            post_upload_processing(doc)

        first = uploaded[0]
        resolved_offer_id = (last_scope_result or {}).get('offer_id') or offer_id
        resolved_scope = (last_scope_result or {}).get('scope') or scope
        if resolved_scope == 'offer' and resolved_offer_id:
            from services.offer_package_review import offer_package_review_url
            review_url = offer_package_review_url(transaction.id, int(resolved_offer_id))
            offer_review_url = review_url
        else:
            review_url = url_for(
                'transactions.document_review_workspace',
                id=transaction.id,
                doc_id=first.id,
            )
            offer_review_url = None
        count = len(uploaded)
        return jsonify({
            'success': True,
            'message': (
                'Document uploaded successfully'
                if count == 1
                else f'{count} documents uploaded successfully'
            ),
            'document': {
                'id': first.id,
                'name': first.template_name,
                'status': first.status,
                'source': first.document_source,
                'template_slug': first.template_slug,
            },
            'document_id': first.id,
            'document_ids': [d.id for d in uploaded],
            'uploaded_count': count,
            'review_url': review_url,
            'status_url': review_url,
            'offer_review_url': offer_review_url,
            'scope': resolved_scope,
            'offer_id': resolved_offer_id,
            'routing_context': build_routing_context_payload(transaction),
        })

    except Exception:
        db.session.rollback()
        return jsonify({
            'success': False,
            'error': 'Could not upload document. Try again or contact support.',
        }), 500


@transactions_bp.route('/<int:id>/documents/<int:doc_id>/editor')
@login_required
@transactions_required
def document_field_editor(id, doc_id):
    """
    Visual field editor for placing signature fields on a document.
    
    Used for external documents and hybrid wet+esign flows.
    """
    transaction = _require_tx(id, CAP_EDIT)

    doc = TransactionDocument.query.filter_by(id=doc_id, transaction_id=transaction.id).first_or_404()
    
    # Get participants for the signer dropdown
    participants = transaction.participants.all()
    
    # Get the PDF URL for display
    pdf_url = None
    if doc.source_file_path:
        from services.supabase_storage import get_transaction_document_url
        pdf_url = get_transaction_document_url(doc.source_file_path, expires_in=3600)
    elif doc.signed_file_path:
        # For hybrid flow - editing a wet-signed doc
        from services.supabase_storage import get_transaction_document_url
        pdf_url = get_transaction_document_url(doc.signed_file_path, expires_in=3600)
    
    return render_template(
        'transactions/document_field_editor.html',
        transaction=transaction,
        document=doc,
        participants=participants,
        pdf_url=pdf_url,
        field_placements=doc.field_placements or []
    )


@transactions_bp.route('/<int:id>/documents/<int:doc_id>/field-placements', methods=['POST'])
@login_required
@transactions_required
def save_field_placements(id, doc_id):
    """
    Save field placements for a document.
    
    Called from the visual field editor when the user saves their work.
    """
    transaction = _require_tx(id, CAP_EDIT)

    doc = TransactionDocument.query.filter_by(id=doc_id, transaction_id=transaction.id).first_or_404()
    
    try:
        data = request.get_json()
        field_placements = data.get('field_placements', [])
        page_dimensions = data.get('page_dimensions', {})
        render_scale = data.get('render_scale', 1.5)
        
        # Store field placements along with page dimensions and scale
        # These are needed to convert pixel coords to normalized coords for DocuSeal
        doc.field_placements = {
            'fields': field_placements,
            'page_dimensions': page_dimensions,
            'render_scale': render_scale
        }
        
        # Update status if fields are placed
        if field_placements and doc.status == 'pending':
            doc.status = 'filled'  # Ready for signature
        
        db.session.commit()
        
        return jsonify({
            'success': True,
            'message': 'Field placements saved',
            'field_count': len(field_placements)
        })
        
    except Exception as e:
        db.session.rollback()
        return jsonify({'success': False, 'error': str(e)}), 500


@transactions_bp.route('/<int:id>/documents/<int:doc_id>/send-adhoc', methods=['POST'])
@login_required
@transactions_required
@document_generation_required
def send_adhoc_document(id, doc_id):
    """
    Send an external/hybrid document for signature via DocuSeal.
    
    Uses the /submissions/pdf endpoint to send an arbitrary PDF with
    custom field placements.
    """
    from datetime import datetime
    from services.supabase_storage import get_document_as_base64
    from services.documents.docuseal_client import DocuSealClient
    from services.documents.types import Submitter
    
    transaction = _require_tx(id, CAP_EDIT)

    doc = TransactionDocument.query.filter_by(id=doc_id, transaction_id=transaction.id).first_or_404()
    
    # Extract field placements data
    # Handle both old format (list) and new format (dict with fields, page_dimensions, render_scale)
    placements_data = doc.field_placements or {}
    if isinstance(placements_data, list):
        # Old format: direct list of fields
        field_placements = placements_data
        page_dimensions = {}
        render_scale = 1.5
    else:
        # New format: dict with metadata
        field_placements = placements_data.get('fields', [])
        page_dimensions = placements_data.get('page_dimensions', {})
        render_scale = placements_data.get('render_scale', 1.5)
    
    # Must have field placements
    if not field_placements or len(field_placements) == 0:
        return jsonify({
            'success': False,
            'error': 'No signature fields placed. Please add at least one field.'
        }), 400
    
    # Check for actionable fields
    actionable_types = ['signature', 'initials', 'date', 'auto_date']
    has_actionable = any(f.get('type') in actionable_types for f in field_placements)
    
    if not has_actionable:
        return jsonify({
            'success': False,
            'error': 'Please add at least one signature, initials, or date field.'
        }), 400
    
    try:
        # Get PDF content as base64
        pdf_path = doc.source_file_path or doc.signed_file_path
        if not pdf_path:
            return jsonify({'success': False, 'error': 'PDF file not found'}), 404
        
        pdf_base64 = get_document_as_base64(pdf_path)
        
        # Group field placements by role
        roles_in_doc = set(f.get('role') for f in field_placements)
        
        # Get participants for those roles
        participants = {p.role: p for p in transaction.participants.all()}
        
        # Build submitters list
        submitters = []
        missing_emails = []
        for role in roles_in_doc:
            if role in participants:
                p = participants[role]
                # Use display_email to get email from linked contact/user or direct field
                email = p.display_email
                if not email:
                    missing_emails.append(f"{p.display_name} ({role.replace('_', ' ').title()})")
                    continue
                submitters.append(Submitter(
                    role=role.replace('_', ' ').title(),  # Convert to display format
                    email=email,
                    name=p.display_name,
                    fields=[]  # Fields are specified in documents array for ad-hoc submissions
                ))
        
        if missing_emails:
            return jsonify({
                'success': False,
                'error': f"Missing email address for: {', '.join(missing_emails)}. Please add email addresses to these participants before sending."
            }), 400
        
        if not submitters:
            return jsonify({
                'success': False,
                'error': 'No valid signers found for the placed fields.'
            }), 400
        
        # Build fields for DocuSeal API
        # DocuSeal expects normalized coordinates (0.0 to 1.0) as fractions of page size
        fields = []
        for placement in field_placements:
            field_name = f"{placement.get('type')}_{placement.get('role')}_{placement.get('id')}"
            
            # Map our field types to DocuSeal types
            docuseal_type = placement.get('type')
            if docuseal_type == 'auto_date':
                docuseal_type = 'date'
            elif docuseal_type == 'full_name':
                docuseal_type = 'text'
            elif docuseal_type == 'email':
                docuseal_type = 'text'
            
            # Get page dimensions for normalization
            page_num = placement.get('page', 1)
            page_key = str(page_num)  # JSON keys are strings
            page_dims = page_dimensions.get(page_key, {})
            
            # Convert from rendered pixels to normalized coordinates (0.0 to 1.0)
            # Our coordinates are in rendered pixels (at render_scale)
            # Native PDF dimensions are stored in page_dimensions
            if page_dims:
                # Native PDF page dimensions (at scale 1.0)
                page_width = page_dims.get('width', 612)  # Default letter width in points
                page_height = page_dims.get('height', 792)  # Default letter height in points
                
                # Our rendered coordinates are at render_scale, convert to native scale first
                native_x = placement.get('x', 0) / render_scale
                native_y = placement.get('y', 0) / render_scale
                native_w = placement.get('w', 100) / render_scale
                native_h = placement.get('h', 30) / render_scale
                
                # Now normalize to 0.0-1.0 fractions
                norm_x = native_x / page_width
                norm_y = native_y / page_height
                norm_w = native_w / page_width
                norm_h = native_h / page_height
            else:
                # Fallback: assume standard letter size (612x792 points) at scale 1.5
                page_width = 612
                page_height = 792
                native_x = placement.get('x', 0) / render_scale
                native_y = placement.get('y', 0) / render_scale
                native_w = placement.get('w', 100) / render_scale
                native_h = placement.get('h', 30) / render_scale
                norm_x = native_x / page_width
                norm_y = native_y / page_height
                norm_w = native_w / page_width
                norm_h = native_h / page_height
            
            fields.append({
                'name': field_name,
                'type': docuseal_type,
                'role': placement.get('role', '').replace('_', ' ').title(),
                'required': placement.get('required', True),
                'areas': [{
                    'x': round(norm_x, 4),
                    'y': round(norm_y, 4),
                    'w': round(norm_w, 4),
                    'h': round(norm_h, 4),
                    'page': page_num
                }]
            })
        
        # Create submission via DocuSeal
        result = DocuSealClient.create_submission_from_pdf(
            pdf_base64=pdf_base64,
            document_name=doc.template_name,
            fields=fields,
            submitters=submitters,
            send_email=True
        )
        
        # Update document record
        doc.docuseal_submission_id = str(result.get('id'))
        doc.status = 'sent'
        doc.sent_at = datetime.utcnow()
        doc.sent_by_id = current_user.id
        
        # Create signature records for tracking
        # Match submitters we sent with the response to get slugs
        submitter_results = result.get('submitters', [])
        for i, submitter in enumerate(submitters):
            # Get the corresponding result (by index or by matching role)
            sub_result = submitter_results[i] if i < len(submitter_results) else {}
            
            sig = DocumentSignature(
                organization_id=current_user.organization_id,
                document_id=doc.id,
                signer_email=submitter.email,  # Use our submitter data, not DocuSeal response
                signer_name=submitter.name,
                signer_role=submitter.role,
                status='sent',
                sent_at=datetime.utcnow(),
                docuseal_submitter_slug=sub_result.get('slug')
            )
            
            # Try to link to participant
            for p in transaction.participants.all():
                p_email = p.display_email
                if p_email and p_email.lower() == submitter.email.lower():
                    sig.participant_id = p.id
                    break
            
            db.session.add(sig)
        
        # Log audit event
        audit_service.log_event(
            event_type='document_sent_adhoc',
            transaction_id=transaction.id,
            document_id=doc.id,
            description=f"Ad-hoc document sent for signature: {doc.template_name}",
            event_data={
                'document_source': doc.document_source,
                'submission_id': result.get('id'),
                'signers': [s.email for s in submitters],
                'field_count': len(fields)
            },
            source='app',
            actor_id=current_user.id
        )
        
        db.session.commit()
        
        return jsonify({
            'success': True,
            'message': 'Document sent for signature',
            'submission_id': result.get('id')
        })
        
    except Exception as e:
        db.session.rollback()
        import traceback
        traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


@transactions_bp.route('/<int:id>/documents/<int:doc_id>/convert-hybrid', methods=['POST'])
@login_required
@transactions_required
def convert_to_hybrid(id, doc_id):
    """
    Convert a wet-signed document to hybrid mode for additional e-signatures.
    
    This allows a document that was printed, wet-signed by one party, and scanned
    to be sent for e-signature to remaining parties.
    """
    transaction = _require_tx(id, CAP_EDIT)

    doc = TransactionDocument.query.filter_by(id=doc_id, transaction_id=transaction.id).first_or_404()
    
    # Document must be wet-signed with a stored file
    if doc.signing_method != 'physical':
        return jsonify({
            'success': False,
            'error': 'Only wet-signed documents can be converted for additional e-signatures.'
        }), 400
    
    if not doc.signed_file_path:
        return jsonify({
            'success': False,
            'error': 'No scanned document found. Please upload the wet-signed scan first.'
        }), 400
    
    try:
        # Convert to hybrid mode
        doc.document_source = 'hybrid'
        # Use the signed file as the source for the field editor
        doc.source_file_path = doc.signed_file_path
        # Reset field placements for the new signers
        doc.field_placements = None
        # Keep status as signed but will change to sent when e-signatures are requested
        
        # Log audit event
        audit_service.log_event(
            event_type='document_converted_hybrid',
            transaction_id=transaction.id,
            document_id=doc.id,
            description=f"Wet-signed document converted for additional e-signatures: {doc.template_name}",
            event_data={
                'original_signing_method': doc.signing_method,
                'source_file_path': doc.source_file_path
            },
            source='app',
            actor_id=current_user.id
        )
        
        db.session.commit()
        
        return jsonify({
            'success': True,
            'message': 'Document converted to hybrid mode',
            'redirect_url': url_for('transactions.document_field_editor', id=transaction.id, doc_id=doc.id)
        })
        
    except Exception as e:
        db.session.rollback()
        return jsonify({'success': False, 'error': str(e)}), 500
