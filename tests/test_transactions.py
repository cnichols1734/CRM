"""
Integration tests for transaction routes.

Covers: CRUD, status updates, documents, participants, API endpoints,
history, intake, download, signing, and cross-org isolation.
"""
import pytest
from models import Contact, Task, Transaction, TransactionDocument, TransactionParticipant, db
from routes.transactions.api import format_contact_address
from types import SimpleNamespace


@pytest.fixture
def transaction_contact(app, seed):
    with app.app_context():
        contact = Contact(organization_id=seed['org_a'], user_id=seed['owner_a'],
                          first_name='TransactionAudit', last_name='Client',
                          email='transaction-audit@test.com', street_address='123 Main St',
                          city='Austin', state='TX', zip_code='78701')
        db.session.add(contact)
        db.session.commit()
        contact_id = contact.id
    yield contact_id
    with app.app_context():
        Task.query.filter_by(contact_id=contact_id).delete(synchronize_session=False)
        db.session.delete(db.session.get(Contact, contact_id))
        db.session.commit()


@pytest.fixture
def transaction_record(app, seed, owner_a_client):
    with app.app_context():
        transaction = Transaction(organization_id=seed['org_a'], created_by_id=seed['owner_a'],
                                  transaction_type_id=seed['tx_type_a'],
                                  street_address='Audit Transaction', city='Austin', state='TX', status='active')
        db.session.add(transaction)
        db.session.commit()
        transaction_id = transaction.id
    yield transaction_id
    owner_a_client.post(f'/transactions/{transaction_id}/delete')


class TestTransactionList:
    """Transaction listing."""

    def test_transactions_no_cross_org(self, owner_a_client, seed):
        resp = owner_a_client.get('/transactions/')
        assert resp.status_code == 200
        assert b'100 Main St' in resp.data
        assert b'200 Oak Ave' not in resp.data


class TestTransactionView:
    """View individual transactions."""

    def test_view_own_transaction(self, owner_a_client, seed):
        resp = owner_a_client.get(f'/transactions/{seed["tx_a"]}')
        assert resp.status_code == 200
        assert b'100 Main St' in resp.data or b'Main' in resp.data

    def test_view_nonexistent(self, owner_a_client, seed):
        resp = owner_a_client.get('/transactions/99999')
        assert resp.status_code == 404


class TestTransactionCreate:
    """Transaction creation."""

    def test_new_form_loads(self, owner_a_client, seed):
        resp = owner_a_client.get('/transactions/new')
        assert resp.status_code == 200
        assert b'clientAddressSelect' in resp.data
        assert b'Use a client address' in resp.data
        assert b'streetAddressInput' in resp.data

    def test_create_edit_and_status_changes_persist(self, owner_a_client, seed, app, transaction_contact):
        response = owner_a_client.post('/transactions/', data={
            'transaction_type_id': str(seed['tx_type_a']), 'contact_ids': str(transaction_contact),
            'street_address': '999 Test Blvd', 'city': 'Houston', 'state': 'TX',
        })
        assert response.status_code == 302
        with app.app_context():
            transaction = Transaction.query.filter_by(street_address='999 Test Blvd').one()
            transaction_id = transaction.id
            assert (transaction.organization_id, transaction.created_by_id, transaction.status) == (
                seed['org_a'], seed['owner_a'], 'preparing_to_list')
            seller = transaction.participants.filter_by(role='seller').one()
            assert seller.contact_id == transaction_contact
        try:
            assert owner_a_client.get(f'/transactions/{transaction_id}/edit').status_code == 200
            response = owner_a_client.post(f'/transactions/{transaction_id}', data={
                'street_address': '999 Revised Blvd', 'city': 'Austin', 'state': 'TX',
            })
            assert response.status_code == 302
            response = owner_a_client.post(f'/transactions/{transaction_id}/status', json={'status': 'active'})
            assert response.status_code == 200
            with app.app_context():
                transaction = db.session.get(Transaction, transaction_id)
                assert (transaction.street_address, transaction.city, transaction.status) == ('999 Revised Blvd', 'Austin', 'active')
        finally:
            owner_a_client.post(f'/transactions/{transaction_id}/delete')


class TestTransactionEdit:
    """Transaction editing."""

    def test_edit_cross_org_blocked(self, owner_a_client, seed):
        resp = owner_a_client.get(f'/transactions/{seed["tx_b"]}/edit')
        assert resp.status_code == 404

    def test_update_cross_org_blocked(self, owner_a_client, seed):
        resp = owner_a_client.post(f'/transactions/{seed["tx_b"]}', data={
            'street_address': 'Hacked',
        })
        assert resp.status_code == 404


class TestTransactionDelete:
    """Transaction deletion."""

    def test_delete_cross_org_blocked(self, owner_a_client, seed):
        resp = owner_a_client.post(f'/transactions/{seed["tx_b"]}/delete')
        assert resp.status_code == 404

    def test_delete_with_seller_commission_terms(self, app, seed, owner_a_client):
        """Commission terms must be purged — not nullified — on SQLite delete."""
        from decimal import Decimal

        from models import SellerCommissionTerms, Transaction, db

        with app.app_context():
            # Dedicated tx — session seed tx_a accumulates VTC rows that block delete.
            tx = Transaction(
                organization_id=seed['org_a'],
                created_by_id=seed['owner_a'],
                transaction_type_id=seed['tx_type_a'],
                street_address='Delete Commission St',
                city='Austin',
                state='TX',
                status='active',
            )
            db.session.add(tx)
            db.session.flush()
            terms = SellerCommissionTerms(
                organization_id=seed['org_a'],
                transaction_id=tx.id,
                created_by_id=seed['owner_a'],
                listing_commission_flat=Decimal('8000'),
                coop_compensation_percent=Decimal('2'),
                source='listing_agreement_extraction',
            )
            db.session.add(terms)
            db.session.commit()
            terms_id = terms.id
            tx_id = tx.id

        resp = owner_a_client.post(
            f'/transactions/{tx_id}/delete',
            follow_redirects=False,
        )
        assert resp.status_code in (302, 303)
        assert b'Error deleting transaction' not in (resp.data or b'')

        with app.app_context():
            assert Transaction.query.get(tx_id) is None
            assert SellerCommissionTerms.query.get(terms_id) is None

    def test_delete_with_controlling_contract_documents(self, app, seed, owner_a_client):
        """Contract package rows must be deleted — not nullified — on Postgres."""
        from models import (
            SellerAcceptedContract,
            SellerContractDocument,
            Transaction,
            TransactionDocument,
            db,
        )

        with app.app_context():
            tx = Transaction(
                organization_id=seed['org_a'],
                created_by_id=seed['owner_a'],
                transaction_type_id=seed['tx_type_a'],
                street_address='Delete Contract Docs St',
                city='Austin',
                state='TX',
                status='under_contract',
            )
            db.session.add(tx)
            db.session.flush()
            doc = TransactionDocument(
                organization_id=seed['org_a'],
                transaction_id=tx.id,
                template_slug='seller-accepted-contract',
                template_name='Executed Contract',
                status='signed',
                signed_file_path='test/executed.pdf',
            )
            db.session.add(doc)
            db.session.flush()
            contract = SellerAcceptedContract(
                organization_id=seed['org_a'],
                transaction_id=tx.id,
                created_by_id=seed['owner_a'],
                position='primary',
                status='active',
            )
            db.session.add(contract)
            db.session.flush()
            link = SellerContractDocument(
                organization_id=seed['org_a'],
                transaction_id=tx.id,
                accepted_contract_id=contract.id,
                transaction_document_id=doc.id,
                created_by_id=seed['owner_a'],
                document_type='final_acceptance',
                display_name='Executed Contract',
                is_primary_contract_document=True,
            )
            db.session.add(link)
            db.session.commit()
            tx_id = tx.id
            contract_id = contract.id
            link_id = link.id
            doc_id = doc.id

        resp = owner_a_client.post(
            f'/transactions/{tx_id}/delete',
            follow_redirects=False,
        )
        assert resp.status_code in (302, 303), resp.get_data(as_text=True)
        assert b'Error deleting transaction' not in (resp.data or b'')

        with app.app_context():
            assert Transaction.query.get(tx_id) is None
            assert SellerAcceptedContract.query.get(contract_id) is None
            assert SellerContractDocument.query.get(link_id) is None
            assert TransactionDocument.query.get(doc_id) is None


class TestTransactionSignersAPI:
    """Signers API."""

    def test_get_signers(self, owner_a_client, seed):
        resp = owner_a_client.get(f'/transactions/api/{seed["tx_a"]}/signers')
        assert resp.status_code == 200


class TestTransactionContactSearch:
    """Contact search API within transactions."""

    def test_search_contacts_includes_address(self, owner_a_client, transaction_contact):
        response = owner_a_client.get('/transactions/api/contacts/search?q=TransactionAudit')
        assert response.status_code == 200
        assert len(response.json) == 1
        contact = response.json[0]
        assert contact['id'] == transaction_contact
        assert (contact['street_address'], contact['city'], contact['state'], contact['zip_code']) == (
            '123 Main St', 'Austin', 'TX', '78701')
        assert contact['full_address'] == '123 Main St, Austin, TX 78701'

    def test_format_contact_address(self):
        contact = SimpleNamespace(
            street_address='6004 Lakeside Dr',
            city='Austin',
            state='TX',
            zip_code='78746',
        )
        assert format_contact_address(contact) == '6004 Lakeside Dr, Austin, TX 78746'
        assert format_contact_address(SimpleNamespace(
            street_address='  10 Main  ', city='', state='', zip_code='',
        )) == '10 Main'
        assert format_contact_address(SimpleNamespace(
            street_address='', city='', state='', zip_code='',
        )) == ''


class TestTransactionDocuments:
    """Document management within transactions."""

    def test_document_form_loads(self, owner_a_client, transaction_record):
        documents = f'/transactions/{transaction_record}/documents'
        created = owner_a_client.post(documents, data={
            'template_slug': 'listing-agreement', 'template_name': 'Listing Agreement',
        })
        assert created.status_code == 200
        doc_id = created.json['document']['id']
        resp = owner_a_client.get(f'{documents}/{doc_id}/form')
        assert resp.status_code == 200
        assert b'name="field_broker_name"' in resp.data

    def test_add_document(self, owner_a_client, seed, app, transaction_record):
        response = owner_a_client.post(f'/transactions/{transaction_record}/documents', data={
            'template_slug': 'listing-agreement', 'template_name': 'Listing Agreement',
        })
        assert response.status_code == 200
        with app.app_context():
            document = db.session.get(TransactionDocument, response.json['document']['id'])
            assert (document.organization_id, document.transaction_id, document.template_slug) == (
                seed['org_a'], transaction_record, 'listing-agreement')

    def test_add_document_cross_org_blocked(self, owner_a_client, seed):
        resp = owner_a_client.post(
            f'/transactions/{seed["tx_b"]}/documents',
            data={'template_slug': 'listing-agreement'},
        )
        assert resp.status_code == 404


class TestTransactionHistory:
    """Transaction history endpoints."""

    def test_history_loads(self, owner_a_client, seed):
        resp = owner_a_client.get(f'/transactions/{seed["tx_a"]}/history')
        assert resp.status_code == 200

    def test_history_view(self, owner_a_client, seed):
        resp = owner_a_client.get(f'/transactions/{seed["tx_a"]}/history/view')
        assert resp.status_code == 200


class TestTransactionIntake:
    """Intake questionnaire endpoints."""

    def test_intake_loads(self, owner_a_client, seed):
        resp = owner_a_client.get(f'/transactions/{seed["tx_a"]}/intake')
        assert resp.status_code in (200, 302)
        if resp.status_code == 200:
            assert b'data-answer="yes"' in resp.data
            assert b'data-answer="no"' in resp.data
            assert b'.toggle-input:checked + .toggle-card[data-answer="yes"]' in resp.data
            assert b'var(--positive-soft)' in resp.data
            assert b'var(--danger-soft)' in resp.data


class TestTransactionParticipants:
    """Participant management endpoints."""

    def test_add_participant(self, owner_a_client, seed, app, transaction_contact, transaction_record):
        response = owner_a_client.post(f'/transactions/{transaction_record}/participants', data={
            'role': 'buyer', 'contact_id': str(transaction_contact),
        })
        assert response.status_code == 200
        with app.app_context():
            participant = db.session.get(TransactionParticipant, response.json['participant']['id'])
            assert (participant.organization_id, participant.transaction_id, participant.contact_id, participant.role) == (
                seed['org_a'], transaction_record, transaction_contact, 'buyer')


def test_brokerage_stock_never_enters_a_foreign_draft_packet(app, seed, owner_a_client, transaction_record, monkeypatch):
    from feature_flags import GLOBAL_FEATURE_OVERRIDES
    from services.documents import DocuSealClient, DocumentLoader

    monkeypatch.setitem(GLOBAL_FEATURE_OVERRIDES, 'DOCUMENT_GENERATION', True)
    monkeypatch.setattr(DocuSealClient, 'is_mock_mode', lambda: False)
    provider_calls = []

    def provider(*args, **kwargs):
        provider_calls.append((args, kwargs))
        return {'id': 80000, 'slug': 'unintended-provider-view'}

    for method in ('create_preview_submission', 'create_submission', 'create_template_from_pdf',
                   'merge_templates', 'get_submission_documents'):
        monkeypatch.setattr(DocuSealClient, method, provider)

    with app.app_context():
        from services.documents.source_policy import TEMPLATE_SOURCE_OWNERS

        origen_sources = {key for key, owner in TEMPLATE_SOURCE_OWNERS.items() if owner == 'origen-realty'}
        definitions = [d for d in DocumentLoader.get_sorted() if d.docuseal_template_id in origen_sources]
        assert {d.docuseal_template_id for d in definitions} == origen_sources
        docs = [TransactionDocument(
            organization_id=seed['org_a'], transaction_id=transaction_record, template_slug=d.slug,
            template_name=d.name, status='generated', docuseal_submission_id='500',
        ) for d in definitions]
        static_doc = TransactionDocument(organization_id=seed['org_a'], transaction_id=transaction_record,
                                         template_slug='iabs', template_name='Uploaded disclosure', status='filled',
                                         document_source='static', source_file_path='synthetic/office.pdf')
        db.session.add_all([*docs, static_doc])
        db.session.commit()
        doc_ids = {doc.template_slug: doc.id for doc in docs}

    base = f'/transactions/{transaction_record}/documents'
    for doc_id in doc_ids.values():
        assert owner_a_client.post(f'{base}/{doc_id}/send').status_code == 409
        assert owner_a_client.get(f'{base}/{doc_id}/print-pdf').status_code == 409
    for path in (f'{doc_ids["iabs"]}/form', 'fill-all'):
        response = owner_a_client.get(f'{base}/{path}')
        assert response.status_code == 200
        assert 'brokerage’s licensed PDF' in response.get_data(as_text=True)
        assert b'data-src="https://docuseal.com/s/' not in response.data
    for method, path in [('get', f'{doc_ids["iabs"]}/preview'), ('get', 'preview-all'), ('post', 'send-all')]:
        response = getattr(owner_a_client, method)(f'{base}/{path}')
        assert response.status_code == 302 and '#brokerage-pdf-' in response.location
        assert int(response.location.split('#brokerage-pdf-')[1]) in doc_ids.values()
    assert owner_a_client.get(f'{base}/print-all-pdf').status_code == 409
    assert provider_calls == []
    with app.app_context():
        assert db.session.get(TransactionDocument, doc_ids['iabs']).docuseal_submission_id == '500'
        assert not TransactionDocument.query.filter_by(transaction_id=transaction_record, status='sent').count()


def test_uploaded_replacement_keeps_its_own_pdf_through_preview_print_and_signature(app, seed, owner_a_client, transaction_record, monkeypatch):
    import io
    import fitz
    from services import supabase_storage

    with fitz.open() as pdf:
        page = pdf.new_page()
        page.insert_text((60, 60), 'Synthetic brokerage copy')
        uploaded_pdf = pdf.tobytes()
    files = {'synthetic/second.pdf': uploaded_pdf}
    def store(**kwargs):
        path = 'synthetic/' + kwargs['original_filename']
        files[path] = kwargs['file_data']
        return {'path': path}

    monkeypatch.setattr(supabase_storage, 'upload_external_document', store)
    monkeypatch.setattr(supabase_storage, 'download_document', files.__getitem__)
    monkeypatch.setattr('services.intake_service.post_upload_processing', lambda doc: None)
    with app.app_context():
        stock = TransactionDocument(organization_id=seed['org_a'], transaction_id=transaction_record,
                                    template_slug='iabs', template_name='Disclosure', status='generated',
                                    docuseal_submission_id='500')
        db.session.add(stock)
        db.session.commit()
        stock_id = stock.id

    base = f'/transactions/{transaction_record}/documents'
    response = owner_a_client.post(f'{base}/{stock_id}/upload-static',
                                   data={'file': (io.BytesIO(uploaded_pdf), 'office.pdf')})
    assert response.status_code == 200
    with app.app_context():
        doc = db.session.get(TransactionDocument, stock_id)
        assert (doc.document_source, doc.docuseal_submission_id) == ('static', None)
    preview = owner_a_client.get(f'{base}/{stock_id}/form', follow_redirects=True)
    assert preview.mimetype == 'application/pdf' and preview.data == uploaded_pdf
    for url in (f'{base}/{stock_id}/print-pdf', f'{base}/print-all-pdf'):
        data = owner_a_client.get(url).get_json()
        assert data['success'] and owner_a_client.get(data['url']).data == uploaded_pdf

    with app.app_context():
        db.session.add(TransactionDocument(organization_id=seed['org_a'], transaction_id=transaction_record,
            template_slug='listing-agreement', template_name='Supplied agreement', status='filled',
            document_source='external', source_file_path='synthetic/second.pdf',
            field_placements=[{'type': 'signature', 'role': 'Seller', 'page': 1}]))
        db.session.add(TransactionParticipant(organization_id=seed['org_a'], transaction_id=transaction_record,
                       role='seller', is_primary=True, name='Synthetic Seller', email='seller@example.test'))
        db.session.commit()
    packet = owner_a_client.get(f'{base}/print-all-pdf').get_json()
    assert packet['document_count'] == 2
    with fitz.open(stream=owner_a_client.get(packet['url']).data, filetype='pdf') as merged:
        assert [p.get_text().strip() for p in merged] == ['Synthetic brokerage copy'] * 2

    from feature_flags import GLOBAL_FEATURE_OVERRIDES
    from services.documents import DocuSealClient

    monkeypatch.setitem(GLOBAL_FEATURE_OVERRIDES, 'DOCUMENT_GENERATION', True)
    monkeypatch.setattr(DocuSealClient, 'is_mock_mode', lambda: True)
    uploaded_template_ids = []

    def merge(template_ids, name, **kwargs):
        assert template_ids == uploaded_template_ids
        return DocuSealClient._mock_merged_template(template_ids, name)

    def create_from_upload(pdf_base64, document_name, fields, external_id):
        from base64 import b64decode
        assert b64decode(pdf_base64) == uploaded_pdf
        uploaded_template_ids.append(85000 + len(uploaded_template_ids))
        return {'id': uploaded_template_ids[-1]}

    monkeypatch.setattr(DocuSealClient, 'merge_templates', merge)
    monkeypatch.setattr(DocuSealClient, 'create_template_from_pdf', create_from_upload)
    response = owner_a_client.post(f'{base}/send-all')
    assert response.status_code == 302 and response.location.endswith(f'/transactions/{transaction_record}')
    assert len(uploaded_template_ids) == 2
    with app.app_context():
        docs = TransactionDocument.query.filter_by(transaction_id=transaction_record).all()
        assert len(docs) == 2 and {doc.status for doc in docs} == {'sent'}
        assert all(doc.sent_at and doc.docuseal_submission_id for doc in docs)


def test_originating_brokerage_can_preview_and_other_brokerage_can_print_archived_copy(
        app, seed, owner_a_client, transaction_record, monkeypatch):
    from models import Organization
    from services.documents import DocuSealClient

    monkeypatch.setattr(DocuSealClient, 'is_mock_mode', lambda: False)
    monkeypatch.setattr(DocuSealClient, 'create_preview_submission', lambda template_id, submitters:
                        {'id': 777, 'slug': 'synthetic-permitted'} if template_id == 2508644 else {})
    monkeypatch.setattr(DocuSealClient, 'get_submission_documents', lambda submission_id:
                        [{'url': 'https://example.test/historical-signed.pdf'}] if submission_id == 928 else [])
    with app.app_context():
        office = db.session.get(Organization, seed['org_a'])
        prior_slug = office.slug
        office.slug = 'origen-realty'
        doc = TransactionDocument(organization_id=office.id, transaction_id=transaction_record,
                                  template_slug='iabs', template_name='Disclosure', status='filled')
        db.session.add(doc)
        db.session.commit()
        doc_id = doc.id
    base = f'/transactions/{transaction_record}/documents/{doc_id}'
    try:
        response = owner_a_client.get(f'{base}/form')
        assert b'data-src="https://docuseal.com/s/synthetic-permitted"' in response.data
    finally:
        with app.app_context():
            db.session.get(Organization, seed['org_a']).slug = prior_slug
            doc = db.session.get(TransactionDocument, doc_id)
            doc.status, doc.docuseal_submission_id = 'signed', '928'
            db.session.commit()
    assert owner_a_client.get(f'{base}/print-pdf').get_json()['url'] == 'https://example.test/historical-signed.pdf'
    assert owner_a_client.post(f'{base}/upload-static').status_code == 400


def test_changed_provider_source_requires_fresh_ownership_review(monkeypatch):
    from services.documents.source_policy import TEMPLATE_SOURCE_OWNERS, requires_brokerage_pdf

    definition = SimpleNamespace(docuseal_template_id=80000001)
    office = SimpleNamespace(slug='example-realty')
    other = SimpleNamespace(slug='other-realty')
    assert requires_brokerage_pdf(definition, office)
    monkeypatch.setitem(TEMPLATE_SOURCE_OWNERS, definition.docuseal_template_id, office.slug)
    assert not requires_brokerage_pdf(definition, office)
    assert requires_brokerage_pdf(definition, other)


@pytest.mark.parametrize('broker_role', ['Broker', 'Agent'])
def test_merged_packet_keeps_saved_brokerage_fields_and_manual_signatures(
        app, seed, owner_a_client, transaction_record, monkeypatch, broker_role):
    from feature_flags import GLOBAL_FEATURE_OVERRIDES
    from models import Organization
    from services.documents import DocuSealClient
    from services.documents.source_policy import TEMPLATE_SOURCE_OWNERS

    monkeypatch.setitem(GLOBAL_FEATURE_OVERRIDES, 'DOCUMENT_GENERATION', True)
    with app.app_context():
        org = db.session.get(Organization, seed['org_a'])
        for source_id in (2468023, 2508644, 2661511):
            monkeypatch.setitem(TEMPLATE_SOURCE_OWNERS, source_id, org.slug)
        for slug, data in [('listing-agreement', {'broker_name':'Signed Office LLC', 'broker_license':''}),
                           ('iabs', {'broker_name':'', 'broker_license':'OFFICE100'}),
                           ('wire-fraud-warning', {'broker_name':'Broker at Preparation'})]:
            db.session.add(TransactionDocument(organization_id=org.id, transaction_id=transaction_record,
                           template_slug=slug, template_name=slug, status='filled', field_data=data))
        for role in ('seller', 'co_seller', 'listing_agent'):
            db.session.add(TransactionParticipant(organization_id=org.id, transaction_id=transaction_record,
                           role=role, name='Assigned '+role, email=role+'@example.test'))
        db.session.commit()

    # DocuSeal identifies the field owner by its merged submitter UUID.
    fields = [
        ('System', 'Broker name'), ('System', 'Broker license number'),
        (broker_role, 'Broker Name'), (broker_role, 'Broker License Number'),
        ("Broker's Agent", "Broker's Printed Name"),
    ]
    provider_roles = list(dict.fromkeys(['Seller', 'Seller 2', 'System', 'Agent', broker_role, "Broker's Agent"]))
    merged = {'id': 457, 'submitters': [{'name': role, 'uuid': 'uuid-'+role} for role in provider_roles],
              'fields': [{'name': name, 'submitter_uuid': 'uuid-'+role} for role, name in fields]}
    captures = {}
    def submit(template_id, submitters, send_email, **kwargs):
        assert template_id == merged['id']
        captures[send_email] = {sub.role: sub.to_dict() for sub in submitters}
        return {'id': 458, 'submitters': []}

    monkeypatch.setattr(DocuSealClient, 'is_mock_mode', lambda: False)
    monkeypatch.setattr(DocuSealClient, 'merge_templates', lambda **kwargs: merged)
    monkeypatch.setattr(DocuSealClient, 'create_submission', submit)
    monkeypatch.setattr(DocuSealClient, 'get_submission_documents',
                        lambda submission_id, merge: [{'url': 'https://example.test/packet.pdf'}])

    path = f'/transactions/{transaction_record}/documents'
    assert owner_a_client.get(path+'/print-all-pdf').get_json()['url'] == 'https://example.test/packet.pdf'
    sent = owner_a_client.post(path+'/send-all')
    assert sent.status_code == 302 and sent.location.endswith(f'/transactions/{transaction_record}')
    assert set(captures) == {False, True}
    for sending, by_role in captures.items():
        assert set(by_role) == set(provider_roles)
        for role, expected in [('System', {'Broker name':'Signed Office LLC', 'Broker license number':''}),
                               (broker_role, {'Broker Name':'', 'Broker License Number':'OFFICE100'}),
                               ("Broker's Agent", {"Broker's Printed Name":'Broker at Preparation'})]:
            payload = {field['name']: field['default_value'] for field in by_role[role]['fields']}
            assert payload == expected
        assert by_role['Seller']['email'] == 'seller@example.test'
        assert by_role['Seller 2']['email'] == 'co_seller@example.test'
        assert by_role[broker_role]['email'] == 'listing_agent@example.test'
        assert by_role['System']['email'] == 'owner_a@test.com'
        # The listing agreement requires an actual Broker signature, even when the disclosure
        # allows its Broker role to complete automatically, or the provider merges it into Agent.
        auto_completed = {role for role, data in by_role.items() if data.get('completed')}
        expected_auto = {'System', 'Agent'} if broker_role == 'Broker' else {'System'}
        assert auto_completed == (expected_auto if sending else set())


@pytest.mark.parametrize('side', ['buyer', 'seller'])
def test_workspace_can_replace_the_specific_unsigned_brokerage_pdf(
        app, seed, owner_a_client, transaction_record, monkeypatch, side):
    from io import BytesIO
    from feature_flags import GLOBAL_FEATURE_OVERRIDES
    from models import TransactionType

    with app.app_context():
        tx = db.session.get(Transaction, transaction_record)
        tx.transaction_type_id = TransactionType.query.filter_by(organization_id=tx.organization_id,
                                                                  name=side).one().id
        doc = TransactionDocument(organization_id=tx.organization_id, transaction_id=tx.id, template_slug='iabs',
                                  template_name='Agency disclosure', status='generated')
        signed = TransactionDocument(organization_id=tx.organization_id, transaction_id=tx.id, template_slug='iabs',
                                     template_name='Historical signed disclosure', status='signed',
                                     signed_file_path='synthetic/historical.pdf')
        db.session.add_all([doc, signed])
        db.session.commit()
        doc_id, signed_id = doc.id, signed.id

    path = f'/transactions/{transaction_record}'
    doc_path = f'{path}/documents/{doc_id}'
    anchor = f'brokerage-pdf-{doc_id}'
    detail = owner_a_client.get(path).get_data(as_text=True)
    assert 'id="transaction-document-hub"' in detail
    assert f'id="{anchor}"' in detail and f'id="brokerage-pdf-{signed_id}"' not in detail
    assert f'showUploadForSignatureModal({doc_id},' not in detail
    assert f'showFulfillPlaceholderModal({doc_id},' in detail
    assert f'{path}#{anchor}' in owner_a_client.get(doc_path+'/form').get_data(as_text=True)

    monkeypatch.setitem(GLOBAL_FEATURE_OVERRIDES, 'DOCUMENT_GENERATION', True)
    detail = owner_a_client.get(path).get_data(as_text=True)
    assert detail.count('id="uploadStaticModal"') == detail.count('id="uploadForSignatureModal"') == 1
    assert detail.count(f'showUploadStaticModal({doc_id},') == 1
    assert detail.count(f'showUploadForSignatureModal({doc_id},') == 1
    assert f'showUploadForSignatureModal({signed_id},' not in detail
    assert owner_a_client.get(doc_path+'/preview').location.endswith('#'+anchor)
    monkeypatch.setattr('services.supabase_storage.upload_external_document',
                        lambda **kwargs: {'path':'synthetic/office-supplied.pdf'})
    monkeypatch.setattr('services.intake_service.post_upload_processing', lambda doc: None)
    uploaded = owner_a_client.post(doc_path+'/upload-for-signature',
                                  data={'file': (BytesIO(b'%PDF-synthetic'), 'agency-form.pdf')})
    assert uploaded.status_code == 200 and uploaded.json['redirect_url'] == doc_path+'/editor'
    with app.app_context():
        updated = db.session.get(TransactionDocument, doc_id)
        assert (updated.document_source, updated.source_file_path, updated.status) == (
            'external', 'synthetic/office-supplied.pdf', 'pending')
        assert db.session.get(TransactionDocument, signed_id).signed_file_path == 'synthetic/historical.pdf'


def test_pending_restricted_draft_blocks_send_while_ready_upload_remains_printable(
        app, seed, owner_a_client, transaction_record, monkeypatch):
    from feature_flags import GLOBAL_FEATURE_OVERRIDES
    from models import Organization
    from services.documents import DocuSealClient
    from services.documents.source_policy import TEMPLATE_SOURCE_OWNERS

    with app.app_context():
        def doc(source, status, **kwargs):
            return TransactionDocument(organization_id=seed['org_a'], transaction_id=transaction_record,
                                       template_slug='listing-agreement', template_name='Listing agreement',
                                       document_source=source, status=status, **kwargs)
        blocked = doc('template', 'pending')
        upload = doc('external', 'filled', source_file_path='synthetic/replacement.pdf',
                     field_placements=[{'type': 'signature', 'role': 'Seller', 'page': 1}])
        placeholder = doc('placeholder', 'pending', is_placeholder=True)
        archived = doc('template', 'signed', signed_file_path='synthetic/historical.pdf')
        db.session.add_all([blocked, upload, placeholder, archived, TransactionParticipant(
            organization_id=seed['org_a'], transaction_id=transaction_record,
            role='seller', name='Synthetic Seller', email='seller@example.test', is_primary=True)])
        db.session.commit()
        blocked_id, upload_id, placeholder_id, archived_id = blocked.id, upload.id, placeholder.id, archived.id
        org_slug = db.session.get(Organization, seed['org_a']).slug

    base = f'/transactions/{transaction_record}/documents'
    anchor = f'#brokerage-pdf-{blocked_id}'
    workspace = owner_a_client.get(f'/transactions/{transaction_record}').get_data(as_text=True)
    assert f'id="{anchor[1:]}"' in workspace
    assert f'showFulfillPlaceholderModal({blocked_id},' in workspace
    assert f'showUploadForSignatureModal({blocked_id},' not in workspace
    assert owner_a_client.post(base+'/send-all', json={}).status_code == 403

    monkeypatch.setitem(GLOBAL_FEATURE_OVERRIDES, 'DOCUMENT_GENERATION', True)
    monkeypatch.setattr(DocuSealClient, 'is_mock_mode', lambda: True)
    monkeypatch.setattr('services.supabase_storage.get_transaction_document_url',
                        lambda *args, **kwargs: '/synthetic/replacement.pdf')
    uploaded_sources = []
    def supply_pdf(path):
        uploaded_sources.append(path)
        return 'JVBERi0='
    monkeypatch.setattr('services.supabase_storage.get_document_as_base64', supply_pdf)

    preview = owner_a_client.get(base+'/preview-all').get_data(as_text=True)
    assert '1 PDF is ready to preview and print.' in preview
    assert anchor in preview and 'Ready to Send' not in preview
    assert 'id="confirmSendBtn"' in preview and 'disabled' in preview.split('id="confirmSendBtn"', 1)[1].split('>', 1)[0]
    packet = owner_a_client.get(base+'/print-all-pdf').get_json()
    assert packet['document_count'] == 1 and packet['url'].endswith(f'/{upload_id}/pdf')
    blocked_send = owner_a_client.post(base+'/send-all')
    assert blocked_send.status_code == 302 and blocked_send.location.endswith(anchor)
    assert uploaded_sources == []
    with app.app_context():
        assert db.session.get(TransactionDocument, upload_id).status == 'filled'

    # A licensed but unfinished draft stays outside the ready packet. A placeholder
    # and a completed original never require a replacement before another PDF can send.
    monkeypatch.setitem(TEMPLATE_SOURCE_OWNERS, 2468023, org_slug)
    sent = owner_a_client.post(base+'/send-all')
    assert sent.status_code == 302 and sent.location.endswith(f'/transactions/{transaction_record}')
    assert uploaded_sources == ['synthetic/replacement.pdf']
    with app.app_context():
        assert db.session.get(TransactionDocument, upload_id).status == 'sent'
        assert db.session.get(TransactionDocument, blocked_id).status == 'pending'
        assert db.session.get(TransactionDocument, placeholder_id).status == 'pending'
        assert db.session.get(TransactionDocument, archived_id).signed_file_path == 'synthetic/historical.pdf'


@pytest.mark.parametrize(('status', 'source', 'archived_path', 'expected'), [
    ('filled', 'external', None, 'original'),
    ('sent', 'external', None, 'provider'),
    ('partially_signed', 'external', None, 'provider'),
    ('signed', 'external', None, 'provider'),
    ('signed', 'external', 'archived.pdf', 'archived'),
    ('signed', 'external', 'unavailable.pdf', 'provider'),
    ('signed', 'hybrid', 'original.pdf', 'provider'),
])
def test_current_web_pdf_before_and_after_signing(
        app, seed, owner_a_client, transaction_record, monkeypatch, status, source, archived_path, expected):
    from feature_flags import GLOBAL_FEATURE_OVERRIDES
    from services import supabase_storage
    from services.documents import DocuSealClient
    from unittest.mock import Mock

    monkeypatch.setitem(GLOBAL_FEATURE_OVERRIDES, 'DOCUMENT_GENERATION', False)
    monkeypatch.setattr(DocuSealClient, 'is_mock_mode', lambda: False)
    provider_url = 'https://example.test/current.pdf'
    assets = Mock(return_value=[{'name': 'Disclosure', 'url': provider_url}])
    monkeypatch.setattr(DocuSealClient, 'get_submission_documents', assets)
    files = {'archived.pdf': b'%PDF-1.4 archived', 'original.pdf': b'%PDF-1.4 original'}
    monkeypatch.setattr(supabase_storage, 'download_document', files.__getitem__)
    def stored_url(path, expires_in):
        if path not in files:
            raise FileNotFoundError(path)
        return f'/stored/{path}'

    monkeypatch.setattr(supabase_storage, 'get_transaction_document_url', stored_url)
    download = Mock()
    download.iter_content.side_effect = lambda chunk_size: iter([b'%PDF-1.4 ', b'provider'])
    fetch = Mock(return_value=download)
    monkeypatch.setattr('routes.transactions.download.requests.get', fetch)
    with app.app_context():
        from datetime import datetime
        doc = TransactionDocument(transaction_id=transaction_record, organization_id=seed['org_a'],
                                  template_slug='iabs', template_name='Disclosure', document_source=source,
                                  source_file_path='original.pdf', signed_file_path=archived_path, status=status,
                                  sent_at=datetime.utcnow() if status != 'filled' else None,
                                  docuseal_submission_id='403' if status != 'filled' else None)
        db.session.add(doc)
        db.session.commit()
        base = f'/transactions/{transaction_record}/documents/{doc.id}'

    for route in ('pdf', 'preview', 'form'):
        response = owner_a_client.get(f'{base}/{route}', follow_redirects=True)
        assert response.status_code == 200
        assert response.mimetype == 'application/pdf'
        assert response.data == f'%PDF-1.4 {expected}'.encode()
        assert response.headers['Cache-Control'] == 'private, no-cache'
        response.close()
    printed = owner_a_client.get(f'{base}/print-pdf').get_json()
    if printed['url'] == base + '/pdf':
        response = owner_a_client.get(printed['url'])
        assert response.data == f'%PDF-1.4 {expected}'.encode()
        response.close()
    else:
        assert expected == 'provider' and printed['url'] == provider_url
    if status == 'signed':
        url = provider_url if expected == 'provider' else '/stored/archived.pdf'
        assert owner_a_client.get(f'{base}/download').get_json()['documents'][0]['url'] == url
        assert owner_a_client.get(f'{base}/view-signed').get_json()['url'] == url
    if expected == 'provider':
        fetch.assert_called_with(provider_url, timeout=(5, 30), stream=True)
        assert download.close.call_count == fetch.call_count
    else:
        fetch.assert_not_called()
        assets.assert_not_called()


@pytest.mark.parametrize('failure', ['no_submission', 'missing_pdf', 'provider_error', 'invalid_file'])
def test_missing_signing_copy_never_opens_the_unsigned_upload(
        app, seed, owner_a_client, transaction_record, monkeypatch, failure):
    from unittest.mock import Mock
    from services import supabase_storage
    from services.documents import DocuSealClient

    monkeypatch.setattr(DocuSealClient, 'is_mock_mode', lambda: False)
    monkeypatch.setattr(supabase_storage, 'download_document', lambda path: pytest.fail(f'Read unsigned PDF: {path}'))
    assets = Mock(return_value=[])
    if failure == 'provider_error':
        assets.side_effect = RuntimeError('provider offline')
    if failure == 'invalid_file':
        assets.return_value = [{'url': 'https://example.test/current.pdf'}]
        download = Mock()
        download.iter_content.side_effect = lambda chunk_size: iter([b'Provider error page'])
        monkeypatch.setattr('routes.transactions.download.requests.get', lambda *args, **kwargs: download)
    monkeypatch.setattr(DocuSealClient, 'get_submission_documents', assets)
    with app.app_context():
        doc = TransactionDocument(transaction_id=transaction_record, organization_id=seed['org_a'],
                                  template_slug='iabs', template_name='Disclosure', document_source='external',
                                  source_file_path='unsigned.pdf', status='signed',
                                  docuseal_submission_id=None if failure == 'no_submission' else '403')
        db.session.add(doc)
        db.session.commit()
        base = f'/transactions/{transaction_record}/documents/{doc.id}'
    for route in ('pdf', 'preview', 'form', 'download', 'view-signed', 'print-pdf'):
        if failure == 'invalid_file' and route in ('download', 'view-signed', 'print-pdf'):
            continue  # A link-only action does not download the file.
        response = owner_a_client.get(f'{base}/{route}', follow_redirects=True)
        assert response.status_code == (404 if failure in ('no_submission', 'missing_pdf') else 502)
        assert response.get_json() == {'success': False, 'error': 'The signing copy of this document is unavailable.'}
