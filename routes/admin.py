from flask import Blueprint, render_template, request, jsonify, flash, redirect, url_for
from flask_login import login_required, current_user
from models import db, AgentResource, PersonalResource
from functools import wraps
from services.tenant_service import org_query, platform_admin_required
from services.docuseal_service import (
    DOCUMENT_FORMS, 
    MAPPINGS_DIR,
    parse_form_fields, 
    get_existing_mappings, 
    save_field_mappings,
    has_yaml_mapping,
    get_yaml_template_id,
    get_full_yaml_mapping,
    get_template,
    get_template_fields,
    get_template_submitters
)

admin_bp = Blueprint('admin', __name__)

def admin_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if not current_user.is_authenticated or current_user.role != 'admin':
            flash('You must be an admin to access this page.', 'error')
            return redirect(url_for('main.contacts'))
        return f(*args, **kwargs)
    return decorated_function

@admin_bp.route('/admin/groups')
@login_required
def manage_groups():
    """Temporary redirect — groups are now per-user under /groups."""
    return redirect(url_for('groups.customize'), code=301)


@admin_bp.route('/admin/groups/add', methods=['POST'])
@admin_bp.route('/admin/groups/reorder', methods=['POST'])
@admin_bp.route('/admin/groups/<int:group_id>', methods=['PUT', 'DELETE'])
@login_required
def legacy_group_mutations(group_id=None):
    """Legacy admin group APIs retired in favor of /groups."""
    return jsonify({
        'success': False,
        'error': 'Group management moved to Customize Groups. Use /groups instead.',
    }), 410


# =============================================================================
# DOCUMENT MAPPING ROUTES
# =============================================================================

@admin_bp.route('/admin/document-mapping')
@login_required
@platform_admin_required
def document_mapping_list():
    """Landing page showing all available document forms to map."""
    documents = []
    for slug, info in DOCUMENT_FORMS.items():
        # Check if this document has a YAML mapping file
        is_mapped = has_yaml_mapping(slug)
        template_id = get_yaml_template_id(slug) if is_mapped else info.get('template_id')
        
        documents.append({
            'slug': slug,
            'name': info['name'],
            'description': info.get('description', ''),
            'template_id': template_id,
            'is_mapped': is_mapped
        })
    return render_template('admin/document_mapping_list.html', documents=documents)


@admin_bp.route('/admin/document-mapping/<slug>')
@login_required
@platform_admin_required
def document_mapping_edit(slug):
    """Mapping UI for a specific document form."""
    if slug not in DOCUMENT_FORMS:
        flash('Document type not found.', 'error')
        return redirect(url_for('admin.document_mapping_list'))
    
    doc_info = DOCUMENT_FORMS[slug]
    
    # Parse form fields from HTML template
    crm_fields = parse_form_fields(slug)
    
    # Check if YAML exists and get template ID
    yaml_exists = has_yaml_mapping(slug)
    existing_yaml = get_full_yaml_mapping(slug) if yaml_exists else None
    template_id = existing_yaml.get('template_id') if existing_yaml else doc_info.get('template_id')
    
    # If we have a YAML with template ID, fetch DocuSeal fields
    docuseal_fields = []
    docuseal_submitters = []
    if yaml_exists and template_id:
        try:
            template_data = get_template(template_id)
            submitters = template_data.get('submitters', [])
            submitter_map = {s['uuid']: s['name'] for s in submitters}
            docuseal_submitters = [s['name'] for s in submitters]
            
            for field in template_data.get('fields', []):
                docuseal_fields.append({
                    'name': field.get('name', ''),
                    'type': field.get('type', 'text'),
                    'role': submitter_map.get(field.get('submitter_uuid', ''), 'Unknown')
                })
        except Exception as e:
            # If we can't fetch from API, continue without docuseal fields
            pass
    
    return render_template(
        'admin/document_mapping.html',
        doc_info=doc_info,
        slug=slug,
        crm_fields=crm_fields,
        docuseal_fields=docuseal_fields,
        docuseal_submitters=docuseal_submitters,
        template_id=template_id,
        yaml_exists=yaml_exists,
        existing_yaml=existing_yaml
    )


@admin_bp.route('/admin/document-mapping/<slug>/save', methods=['POST'])
@login_required
@platform_admin_required
def document_mapping_save(slug):
    """Save field mappings to YAML file."""
    if slug not in DOCUMENT_FORMS:
        return jsonify({'success': False, 'error': 'Document type not found'}), 404
    
    data = request.get_json()
    mappings = data.get('mappings', [])
    
    if not mappings:
        return jsonify({'success': False, 'error': 'No mappings provided'}), 400
    
    success = save_field_mappings(slug, mappings)
    
    if success:
        return jsonify({'success': True, 'message': 'Mappings saved successfully'})
    else:
        return jsonify({'success': False, 'error': 'Failed to save mappings'}), 500


@admin_bp.route('/admin/document-mapping/fetch-template', methods=['POST'])
@login_required
@platform_admin_required
def fetch_docuseal_template():
    """Fetch template fields from DocuSeal API."""
    data = request.get_json()
    template_id = data.get('template_id')
    
    if not template_id:
        return jsonify({'success': False, 'error': 'Template ID is required'}), 400
    
    try:
        template_id = int(template_id)
    except (ValueError, TypeError):
        return jsonify({'success': False, 'error': 'Template ID must be a number'}), 400
    
    try:
        # Fetch template from DocuSeal API
        template_data = get_template(template_id)
        
        # Get fields and submitters
        fields = template_data.get('fields', [])
        submitters = template_data.get('submitters', [])
        
        # Build submitter UUID to name map
        submitter_map = {s['uuid']: s['name'] for s in submitters}
        
        # Organize fields by submitter role
        fields_by_role = {}
        for field in fields:
            submitter_uuid = field.get('submitter_uuid', '')
            role_name = submitter_map.get(submitter_uuid, 'Unknown')
            
            if role_name not in fields_by_role:
                fields_by_role[role_name] = []
            
            fields_by_role[role_name].append({
                'name': field.get('name', ''),
                'type': field.get('type', 'text'),
                'required': field.get('required', False),
                'uuid': field.get('uuid', '')
            })
        
        return jsonify({
            'success': True,
            'template_id': template_id,
            'template_name': template_data.get('name', ''),
            'submitters': [s['name'] for s in submitters],
            'fields_by_role': fields_by_role,
            'all_fields': [{
                'name': f.get('name', ''),
                'type': f.get('type', 'text'),
                'required': f.get('required', False),
                'role': submitter_map.get(f.get('submitter_uuid', ''), 'Unknown')
            } for f in fields]
        })
        
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@admin_bp.route('/admin/document-mapping/<slug>/save-full', methods=['POST'])
@login_required
@platform_admin_required
def document_mapping_save_full(slug):
    """Save complete mapping data to YAML file (supports all mapping types)."""
    if slug not in DOCUMENT_FORMS:
        return jsonify({'success': False, 'error': 'Document type not found'}), 404
    
    data = request.get_json()
    
    try:
        from services.docuseal_service import save_full_mapping
        success = save_full_mapping(slug, data)
        
        if success:
            return jsonify({'success': True, 'message': 'Mappings saved successfully'})
        else:
            return jsonify({'success': False, 'error': 'Failed to save mappings'}), 500
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


# =============================================================================
# DOCUMENT MAPPER V2 - New YAML-based system
# =============================================================================

@admin_bp.route('/admin/document-mapper-v2')
@login_required
@platform_admin_required
def document_mapper_v2_list():
    """Landing page for Document Mapper v2 - shows all available documents."""
    from services.documents import DocumentLoader
    
    documents = []
    for slug, info in DOCUMENT_FORMS.items():
        # Check if new-style YAML exists in documents/ folder
        definition = DocumentLoader.get(slug)
        has_new_yaml = definition is not None
        
        # Get template ID from new or old system
        template_id = None
        if has_new_yaml:
            template_id = definition.docuseal_template_id
        elif has_yaml_mapping(slug):
            template_id = get_yaml_template_id(slug)
        else:
            template_id = info.get('template_id')
        
        documents.append({
            'slug': slug,
            'name': info['name'],
            'description': info.get('description', ''),
            'template_id': template_id,
            'has_new_yaml': has_new_yaml,
            'has_old_yaml': has_yaml_mapping(slug)
        })
    
    return render_template('admin/document_mapper_v2_list.html', documents=documents)


@admin_bp.route('/admin/document-mapper-v2/<slug>')
@login_required
@platform_admin_required
def document_mapper_v2_edit(slug):
    """Document Mapper v2 UI for a specific document."""
    if slug not in DOCUMENT_FORMS:
        flash('Document type not found.', 'error')
        return redirect(url_for('admin.document_mapper_v2_list'))
    
    doc_info = DOCUMENT_FORMS[slug]
    
    # Parse HTML form fields
    html_fields = parse_form_fields(slug)
    
    # Get existing new-style YAML if it exists
    from services.documents import DocumentLoader
    existing_definition = DocumentLoader.get(slug)
    
    # Get template ID
    template_id = None
    if existing_definition:
        template_id = existing_definition.docuseal_template_id
    elif has_yaml_mapping(slug):
        template_id = get_yaml_template_id(slug)
    else:
        template_id = doc_info.get('template_id')
    
    # Fetch DocuSeal fields if we have a template ID
    docuseal_data = {'fields': [], 'submitters': [], 'fields_by_role': {}}
    if template_id:
        try:
            template_data = get_template(template_id)
            submitters = template_data.get('submitters', [])
            submitter_map = {s['uuid']: s['name'] for s in submitters}
            
            fields_by_role = {}
            all_fields = []
            for field in template_data.get('fields', []):
                role_name = submitter_map.get(field.get('submitter_uuid', ''), 'Unknown')
                field_data = {
                    'name': field.get('name', ''),
                    'type': field.get('type', 'text'),
                    'required': field.get('required', False),
                    'role': role_name
                }
                all_fields.append(field_data)
                
                if role_name not in fields_by_role:
                    fields_by_role[role_name] = []
                fields_by_role[role_name].append(field_data)
            
            docuseal_data = {
                'template_name': template_data.get('name', ''),
                'fields': all_fields,
                'submitters': [s['name'] for s in submitters],
                'fields_by_role': fields_by_role
            }
        except Exception as e:
            flash(f'Could not fetch DocuSeal template: {str(e)}', 'warning')
    
    # Get available transforms
    from services.documents.transforms import TRANSFORMS
    available_transforms = list(TRANSFORMS.keys())
    
    return render_template(
        'admin/document_mapper_v2.html',
        doc_info=doc_info,
        slug=slug,
        html_fields=html_fields,
        docuseal_data=docuseal_data,
        template_id=template_id,
        existing_definition=existing_definition,
        available_transforms=available_transforms
    )


@admin_bp.route('/api/mapper/auto-map', methods=['POST'])
@login_required
@platform_admin_required
def api_mapper_auto_map():
    """Run auto-mapping algorithm between HTML and DocuSeal fields."""
    data = request.get_json()
    html_fields = data.get('html_fields', [])
    docuseal_fields = data.get('docuseal_fields', [])
    
    try:
        from services.documents.auto_mapper import AutoMapper
        mappings = AutoMapper.auto_map(html_fields, docuseal_fields)
        return jsonify({'success': True, 'mappings': mappings})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@admin_bp.route('/api/mapper/generate-yaml', methods=['POST'])
@login_required
@platform_admin_required
def api_mapper_generate_yaml():
    """Generate YAML from mapping configuration."""
    data = request.get_json()
    
    try:
        from services.documents.yaml_generator import YamlGenerator
        yaml_content = YamlGenerator.generate(data)
        
        # Validate against schema
        from services.documents.loader import DocumentLoader
        errors = DocumentLoader.validate_yaml_content(yaml_content)
        
        return jsonify({
            'success': True,
            'yaml': yaml_content,
            'valid': len(errors) == 0,
            'errors': errors
        })
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@admin_bp.route('/api/mapper/save', methods=['POST'])
@login_required
@platform_admin_required
def api_mapper_save():
    """Save generated YAML to documents/ folder."""
    data = request.get_json()
    slug = data.get('slug')
    yaml_content = data.get('yaml_content')
    
    if not slug or not yaml_content:
        return jsonify({'success': False, 'error': 'Missing slug or yaml_content'}), 400
    
    try:
        from pathlib import Path
        documents_dir = Path(__file__).parent.parent / 'documents'
        yaml_path = documents_dir / f'{slug}.yml'
        
        # Write YAML file
        with open(yaml_path, 'w', encoding='utf-8') as f:
            f.write(yaml_content)
        
        # Reload document definitions
        from services.documents import DocumentLoader
        DocumentLoader.reload()
        
        return jsonify({'success': True, 'message': f'Saved to documents/{slug}.yml'})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


# =============================================================================
# AGENT RESOURCES MANAGEMENT
# =============================================================================

@admin_bp.route('/admin/resources')
@login_required
@admin_required
def manage_resources():
    """Admin page for managing agent resources (external links)."""
    resources = org_query(AgentResource).order_by(AgentResource.sort_order, AgentResource.label).all()
    return render_template('admin/resources.html', resources=resources)


def normalize_url(url):
    """Add https:// prefix if missing."""
    url = url.strip()
    if not url:
        return url
    if not url.startswith('http://') and not url.startswith('https://'):
        url = 'https://' + url
    return url


@admin_bp.route('/admin/resources/add', methods=['POST'])
@login_required
@admin_required
def add_resource():
    """Add a new agent resource."""
    data = request.get_json()
    
    label = data.get('label', '').strip()
    url = normalize_url(data.get('url', ''))
    
    if not label or not url:
        return jsonify({'success': False, 'error': 'Label and URL are required'}), 400
    
    # Get max sort order for this org
    max_order = db.session.query(db.func.max(AgentResource.sort_order)).filter_by(
        organization_id=current_user.organization_id
    ).scalar() or 0
    
    try:
        resource = AgentResource(
            organization_id=current_user.organization_id,
            label=label,
            url=url,
            sort_order=max_order + 1,
            created_by_id=current_user.id
        )
        db.session.add(resource)
        db.session.commit()
        
        return jsonify({
            'success': True,
            'resource': resource.to_dict()
        })
    except Exception as e:
        db.session.rollback()
        return jsonify({'success': False, 'error': str(e)}), 500


@admin_bp.route('/admin/resources/<int:resource_id>', methods=['PUT'])
@login_required
@admin_required
def update_resource(resource_id):
    """Update an existing agent resource."""
    resource = AgentResource.query.filter_by(
        id=resource_id,
        organization_id=current_user.organization_id
    ).first_or_404()
    
    data = request.get_json()
    
    label = data.get('label', '').strip()
    url = normalize_url(data.get('url', ''))
    
    if not label or not url:
        return jsonify({'success': False, 'error': 'Label and URL are required'}), 400
    
    try:
        resource.label = label
        resource.url = url
        if 'is_active' in data:
            resource.is_active = data['is_active']
        db.session.commit()
        
        return jsonify({
            'success': True,
            'resource': resource.to_dict()
        })
    except Exception as e:
        db.session.rollback()
        return jsonify({'success': False, 'error': str(e)}), 500


@admin_bp.route('/admin/resources/<int:resource_id>', methods=['DELETE'])
@login_required
@admin_required
def delete_resource(resource_id):
    """Delete an agent resource."""
    resource = AgentResource.query.filter_by(
        id=resource_id,
        organization_id=current_user.organization_id
    ).first_or_404()
    
    try:
        db.session.delete(resource)
        db.session.commit()
        return jsonify({'success': True})
    except Exception as e:
        db.session.rollback()
        return jsonify({'success': False, 'error': str(e)}), 500


@admin_bp.route('/admin/resources/reorder', methods=['POST'])
@login_required
@admin_required
def reorder_resources():
    """Reorder agent resources."""
    data = request.get_json()
    
    try:
        for item in data:
            resource = AgentResource.query.filter_by(
                id=item['id'],
                organization_id=current_user.organization_id
            ).first()
            if resource:
                resource.sort_order = item['sort_order']
        db.session.commit()
        return jsonify({'success': True})
    except Exception as e:
        db.session.rollback()
        return jsonify({'success': False, 'error': str(e)}), 500


# API endpoint for sidebar to fetch resources
@admin_bp.route('/api/resources')
@login_required
def get_resources_api():
    """API endpoint to get resources for sidebar - used by JavaScript."""
    resources = org_query(AgentResource).filter_by(is_active=True).order_by(
        AgentResource.sort_order, AgentResource.label
    ).all()
    
    return jsonify({
        'success': True,
        'resources': [r.to_dict() for r in resources] + [
            r.to_dict() for r in PersonalResource.query.filter_by(
                organization_id=current_user.organization_id, user_id=current_user.id
            ).order_by(PersonalResource.label, PersonalResource.id).all()
        ]
    })