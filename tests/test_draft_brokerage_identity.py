from html.parser import HTMLParser
from types import SimpleNamespace

import pytest

from models import Organization, TransactionDocument, db
from routes.transactions.helpers import initialize_template_draft
from services.documents import DocumentLoader, FieldResolver, RoleBuilder
from services.documents.docuseal_client import DocuSealClient


class FormInputs(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.inputs = {}
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        if tag == 'input' and 'name' in attributes:
            self.inputs[attributes['name']] = attributes.get('value', '')


def office(org_id, legal_name=None):
    return SimpleNamespace(id=org_id, name='Marketing team', broker_name=legal_name,
                           broker_license_number=f'OFFICE-{org_id}', broker_address=f'{org_id} Main')


def values(slug, org, *, saved=None, tx_org_id=None):
    definition = DocumentLoader.get(slug)
    context = {
        'form': saved or {}, 'organization': org,
        'transaction': SimpleNamespace(organization_id=tx_org_id or org.id),
        'user': SimpleNamespace(first_name='Signing', last_name='Agent', email='agent@example.test'),
    }
    fields = FieldResolver.resolve(definition, context)
    return {field.field_key: field for field in fields}, definition, context


@pytest.mark.parametrize('org', [office(1, 'Agency One LLC'), office(2, 'Agency Two Inc'), office(3)])
def test_new_brokerage_draft_and_provider_fields(org):
    listing, _, _ = values('listing-agreement', org)
    for key in ['broker_name', 'broker_printed_name']:
        assert listing[key].value == (org.broker_name or '')
    assert listing['broker_license_number'].value == org.broker_license_number
    assert listing['broker_address'].value == org.broker_address
    assert listing['broker_city_state_zip'].value == ''
    assert listing['broker_email_fax'].value == ''
    assert listing['broker_email_fax_2'].value == ''
    warning, _, _ = values('wire-fraud-warning', org)
    assert warning['broker_printed_name'].value == (org.broker_name or '')

    disclosure, definition, context = values('iabs', org)
    broker = next(s for s in RoleBuilder.build_for_preview(definition, list(disclosure.values()), context)
                  if s.role == 'Broker')
    provider_fields = {field['name']: field['default_value'] for field in broker.fields}
    assert provider_fields['Broker Name'] == (org.broker_name or '')
    assert provider_fields['Broker License Number'] == org.broker_license_number
    assert provider_fields['Broker Email'] == ''
    assert provider_fields['Designated Broker license number'] == ''
    assert provider_fields['Designated Broker email'] == ''
    assert provider_fields['Designated Broker phone'] == ''


def test_saved_document_fields_and_explicit_clears_take_precedence():
    org = office(1, 'Renamed brokerage')
    fields, _, _ = values('listing-agreement', org, saved={'broker_name': 'Legal name at signing',
                           'broker_license': '', 'broker_email_fax': 'office@example.test'})
    assert fields['broker_name'].value == fields['broker_printed_name'].value == 'Legal name at signing'
    assert fields['broker_license_number'].value == ''
    assert fields['broker_email_fax'].value == 'office@example.test'
    disclosure, _, _ = values('iabs', org, saved={'broker_name': '', 'agent_name': 'Preparing Agent',
                              'designated_broker_email': 'licensed@example.test'})
    assert disclosure['broker_name'].value == ''
    assert disclosure['agent_name'].value == 'Preparing Agent'
    assert disclosure['designated_broker_email'].value == 'licensed@example.test'
    other, _, _ = values('listing-agreement', org, tx_org_id=99)
    assert other['broker_name'].value == other['broker_license_number'].value == ''


def test_new_draft_captures_its_brokerage_identity():
    org = office(3, 'Filing Brokerage LLC')
    draft = SimpleNamespace(template_slug='listing-agreement', field_data={}, status='pending')
    initialize_template_draft(draft, SimpleNamespace(organization_id=org.id),
                              SimpleNamespace(organization=org))
    assert draft.field_data['broker_name'] == 'Filing Brokerage LLC'
    org.broker_name = 'Current Brokerage LLC'
    fields, _, _ = values('listing-agreement', org, saved=draft.field_data)
    assert fields['broker_printed_name'].value == 'Filing Brokerage LLC'


@pytest.fixture
def draft(app, seed, monkeypatch):
    monkeypatch.setattr(DocuSealClient, 'is_mock_mode', lambda: True)
    with app.app_context():
        org = db.session.get(Organization, seed['org_a'])
        old_name = org.broker_name
        org.broker_name = 'Configured Legal Office LLC'
        doc = TransactionDocument(organization_id=org.id, transaction_id=seed['tx_a'],
                                  template_slug='listing-agreement', template_name='New listing draft', status='draft',
                                  field_data={'list_price': '475000', '_meta': {'source': 'uploaded'}})
        db.session.add(doc)
        db.session.commit()
        doc_id = doc.id
    yield doc_id
    with app.app_context():
        db.session.get(Organization, seed['org_a']).broker_name = old_name
        db.session.delete(db.session.get(TransactionDocument, doc_id))
        db.session.commit()


def test_listing_name_in_both_forms_and_saved_overrides(app, seed, owner_a_client, draft):
    tx = f'/transactions/{seed["tx_a"]}/documents'
    single = f'{tx}/{draft}/form'
    combined = f'{tx}/fill-all'

    def input_value(path, prefix):
        response = owner_a_client.get(path)
        assert response.status_code == 200
        html = response.get_data(as_text=True)
        assert 'paid to Origen' not in html
        return FormInputs(html).inputs[prefix + 'broker_name']

    assert input_value(single, 'field_') == 'Configured Legal Office LLC'
    assert input_value(combined, f'doc_{draft}_field_') == 'Configured Legal Office LLC'
    assert owner_a_client.post(combined, data={f'doc_{draft}_field_broker_name': ''}).status_code == 302
    assert input_value(single, 'field_') == ''
    response = owner_a_client.post(single, json={'field_data': {'broker_name': 'Entered Legal Name LLC',
                                                               '_meta': {'source': 'altered'}}})
    assert response.status_code == 200
    assert input_value(combined, f'doc_{draft}_field_') == 'Entered Legal Name LLC'
    with app.app_context():
        assert db.session.get(TransactionDocument, draft).field_data == {
            'broker_name': 'Entered Legal Name LLC', 'list_price': '475000', '_meta': {'source': 'uploaded'}}


@pytest.mark.parametrize('bulk,corrected_name', [(False, 'Corrected Office LLC'), (True, '')])
def test_legacy_printed_name_is_read_and_corrected_on_both_pages(app, seed, owner_a_client, draft,
                                                                bulk, corrected_name):
    with app.app_context():
        doc = db.session.get(TransactionDocument, draft)
        doc.field_data = {'broker_printed_name': 'Legacy Office', 'list_price': '475000'}
        db.session.commit()
    tx = f'/transactions/{seed["tx_a"]}/documents'
    path = f'{tx}/fill-all' if bulk else f'{tx}/{draft}/form'
    prefix = f'doc_{draft}_field_' if bulk else 'field_'
    html = owner_a_client.get(path).get_data(as_text=True)
    assert FormInputs(html).inputs[prefix + 'broker_name'] == 'Legacy Office'

    for brokerage_name in ('Legacy Office', corrected_name):
        if brokerage_name == corrected_name:
            assert owner_a_client.post(path, data={prefix + 'broker_name': corrected_name}).status_code == 302
        with app.app_context():
            doc = db.session.get(TransactionDocument, draft)
            org = db.session.get(Organization, seed['org_a'])
            fields, _, _ = values('listing-agreement', org, saved=doc.field_data)
            assert fields['broker_name'].value == fields['broker_printed_name'].value == brokerage_name
            assert doc.field_data['list_price'] == '475000'


def test_disclosure_draft_fields_can_be_corrected_without_changing_saved_agent(app, seed, owner_a_client, draft):
    path = f'/transactions/{seed["tx_a"]}/documents/{draft}/form'
    with app.app_context():
        doc = db.session.get(TransactionDocument, draft)
        doc.template_slug = 'iabs'
        doc.field_data = {'agent_name': 'Agent at preparation', 'broker_name': 'Previous name'}
        db.session.commit()
    html = owner_a_client.get(path).get_data(as_text=True)
    assert 'Agent at preparation' in html
    assert FormInputs(html).inputs['field_broker_name'] == 'Previous name'
    assert owner_a_client.post(path, data={
        'field_broker_name': '', 'field_designated_broker_name': 'Appointed Broker',
    }).status_code == 302
    with app.app_context():
        data = db.session.get(TransactionDocument, draft).field_data
        assert data == {'agent_name': 'Agent at preparation', 'broker_name': '',
                        'designated_broker_name': 'Appointed Broker'}


@pytest.mark.parametrize('status', ['sent', 'partially_signed', 'signed', 'voided'])
def test_historical_disclosure_survives_all_form_routes(app, seed, owner_a_client, draft, status):
    tx = f'/transactions/{seed["tx_a"]}/documents'
    historical = {'broker_name': 'Historical Legal Office', 'agent_name': 'Original Agent',
                  '_meta': {'original': True}}
    with app.app_context():
        doc = db.session.get(TransactionDocument, draft)
        doc.template_slug = 'iabs'
        doc.status = status
        doc.docuseal_submission_id = 'original-submission'
        doc.field_data = historical
        db.session.commit()
    assert owner_a_client.get(f'{tx}/{draft}/form').status_code == 302
    assert owner_a_client.post(f'{tx}/{draft}/form', json={'field_data': {'broker_name': 'New'}}).status_code == 409
    owner_a_client.get(f'{tx}/fill-all')
    owner_a_client.post(f'{tx}/fill-all', data={f'doc_{draft}_field_broker_name': 'New',
                                                'pending_preview_id': str(draft)})
    with app.app_context():
        doc = db.session.get(TransactionDocument, draft)
        assert doc.field_data == historical
        assert doc.status == status
        assert doc.docuseal_submission_id == 'original-submission'

@pytest.mark.parametrize('legal_name', ['Configured Office LLC', None])
def test_printed_name_on_wire_warning_defaults_to_its_office_and_is_editable(app, seed, owner_a_client, draft, legal_name):
    tx = f'/transactions/{seed["tx_a"]}/documents'
    path = f'{tx}/{draft}/form'
    with app.app_context():
        org = db.session.get(Organization, seed['org_a'])
        org.broker_name = legal_name
        doc = db.session.get(TransactionDocument, draft)
        doc.template_slug = 'wire-fraud-warning'
        doc.field_data = {'_meta': {'original': True}}
        db.session.commit()
    assert path + '#wire-broker-name' in owner_a_client.get(f'{tx}/fill-all').get_data(as_text=True)
    name_field = 'field_broker_printed_name'
    assert FormInputs(owner_a_client.get(path).get_data(as_text=True)).inputs[name_field] == (legal_name or '')
    for override in ['Signed As Office LLC', '']:
        assert owner_a_client.post(path, data={name_field: override}).status_code == 302
        assert FormInputs(owner_a_client.get(path).get_data(as_text=True)).inputs[name_field] == override
        with app.app_context():
            doc = db.session.get(TransactionDocument, draft)
            org = db.session.get(Organization, seed['org_a'])
            fields, _, _ = values('wire-fraud-warning', org, saved=doc.field_data)
            assert fields['broker_printed_name'].to_docuseal_format()['default_value'] == override
            assert doc.field_data['_meta'] == {'original': True}
    with app.app_context():
        doc = db.session.get(TransactionDocument, draft)
        doc.status = 'signed'
        db.session.commit()
    assert owner_a_client.post(path, data={name_field: 'Later change'}).status_code == 409


@pytest.mark.parametrize('bulk', [False, True])
def test_legacy_pending_preview_is_confirmed_only_on_explicit_save(app, seed, owner_a_client, draft, monkeypatch, bulk):
    from services.documents import source_policy

    tx = f'/transactions/{seed["tx_a"]}/documents'
    single = f'{tx}/{draft}/form'
    combined = f'{tx}/fill-all'
    definition = DocumentLoader.get('wire-fraud-warning')
    monkeypatch.setitem(source_policy.TEMPLATE_SOURCE_OWNERS, definition.docuseal_template_id, 'test-realty-a')
    saved = {'broker_printed_name': 'Broker at preparation', '_meta': {'original': True}}
    with app.app_context():
        doc = db.session.get(TransactionDocument, draft)
        doc.template_slug = definition.slug
        doc.field_data = saved
        doc.status = 'pending'
        db.session.commit()

    response = owner_a_client.get(combined if bulk else single)
    assert response.status_code == 200
    html = response.get_data(as_text=True)
    if bulk:
        assert f'name="pending_preview_id" value="{draft}"' in html
    else:
        assert 'Save and continue' in html
        assert f'action="{single}"' in html
    with app.app_context():
        doc = db.session.get(TransactionDocument, draft)
        assert doc.status == 'pending' and doc.field_data == saved

    data = {'submit_action': 'continue'}
    if bulk:
        data['pending_preview_id'] = str(draft)
    response = owner_a_client.post(combined if bulk else single, data=data)
    assert response.status_code == 302
    assert response.location.endswith('/preview-all' if bulk else '/preview')
    with app.app_context():
        doc = db.session.get(TransactionDocument, draft)
        assert doc.status == 'filled'
        assert doc.field_data['broker_printed_name'] == 'Broker at preparation'
        assert doc.field_data['_meta'] == {'original': True}


def test_wire_print_uses_the_displayed_preview_after_a_brokerage_edit(
        app, seed, owner_a_client, draft, monkeypatch):
    from services.documents import source_policy

    base = f'/transactions/{seed["tx_a"]}/documents/{draft}'
    warning = DocumentLoader.get('wire-fraud-warning')
    monkeypatch.setitem(source_policy.TEMPLATE_SOURCE_OWNERS, warning.docuseal_template_id, 'test-realty-a')
    monkeypatch.setattr(DocuSealClient, 'is_mock_mode', lambda: False)
    fetched = []

    def create_preview(template_id, submitters):
        assert template_id == warning.docuseal_template_id
        printed_name = next(field['default_value'] for submitter in submitters for field in submitter.fields
                            if field['name'] == "Broker's Printed Name")
        assert printed_name == 'Corrected Office'
        return {'id': 702, 'slug': 'corrected-preview'}

    def pdfs(submission_id):
        fetched.append(submission_id)
        return {'documents': [{'url': 'https://example.test/corrected.pdf'}]}

    monkeypatch.setattr(DocuSealClient, 'create_preview_submission', create_preview)
    monkeypatch.setattr(DocuSealClient, 'get_submission_documents', pdfs)
    with app.app_context():
        doc = db.session.get(TransactionDocument, draft)
        doc.template_slug = warning.slug
        doc.status = 'filled'
        doc.field_data = {'broker_printed_name': 'Old Office'}
        doc.docuseal_submission_id = '701'
        doc.docuseal_template_id = str(warning.docuseal_template_id)
        db.session.commit()

    # Older saves could leave a preview ID on a changed draft.
    assert owner_a_client.get(f'{base}/print-pdf').status_code == 409
    assert owner_a_client.post(f'{base}/form', data={'field_broker_printed_name': 'Corrected Office'}).status_code == 302
    with app.app_context():
        assert db.session.get(TransactionDocument, draft).docuseal_submission_id is None
    assert owner_a_client.get(f'{base}/print-pdf').status_code == 400
    html = owner_a_client.get(f'{base}/form').get_data(as_text=True)
    assert 'data-src="https://docuseal.com/s/corrected-preview"' in html
    assert 'href="https://example.test/corrected.pdf"' in html
    assert fetched == [702]

    # A provider delay must not bring back the previous printable PDF.
    monkeypatch.setattr(DocuSealClient, 'get_submission_documents', lambda submission_id: [])
    html = owner_a_client.get(f'{base}/form').get_data(as_text=True)
    assert 'data-src="https://docuseal.com/s/corrected-preview"' in html
    assert 'id="print-saved-preview"' not in html


def test_bulk_brokerage_edit_discards_only_the_unsent_preview(app, seed, owner_a_client, draft):
    package = f'/transactions/{seed["tx_a"]}/documents/fill-all'
    with app.app_context():
        doc = db.session.get(TransactionDocument, draft)
        doc.docuseal_submission_id = '801'
        db.session.commit()
    data = {f'doc_{draft}_field_broker_name': 'Current Filing Brokerage'}
    assert owner_a_client.post(package, data=data).status_code == 302
    with app.app_context():
        doc = db.session.get(TransactionDocument, draft)
        assert doc.docuseal_submission_id is None
        assert doc.field_data['broker_name'] == 'Current Filing Brokerage'
