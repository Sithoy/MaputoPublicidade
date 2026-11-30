import uuid
from datetime import timedelta
from unittest.mock import patch

import pytest
from django.db import transaction
from django.utils import timezone

from apps.accounts.roles import StaffRole
from apps.core.email_connection import cipher
from apps.core.email_delivery import (
    match_report,
    parse_report,
    pending_reports,
    register_report,
    reprocess_report,
)
from apps.core.models import (
    EmailConnection,
    EmailDraft,
    PortalNotification,
    StaffEmailSignature,
    SupportConversation,
    SupportMessage,
)
from apps.core.zoho_mail import send_reply, sync_mail


def dsn(kind='failed', status='5.1.1', recipient='client@example.com', original_id='<mp-send@example.com>'):
    return f'''From: Mail Delivery System <mailer-daemon@example.net>
To: atendimento@maputopublicidade.com
Subject: Undelivered Mail Returned to Sender
MIME-Version: 1.0
Content-Type: multipart/report; report-type=delivery-status; boundary="bounce"

--bounce
Content-Type: text/plain

Delivery could not be completed.
--bounce
Content-Type: message/delivery-status

Reporting-MTA: dns; example.net

Final-Recipient: rfc822; {recipient}
Action: {kind}
Status: {status}
Diagnostic-Code: smtp; synthetic diagnostic

--bounce
Content-Type: message/rfc822

From: atendimento@maputopublicidade.com
To: {recipient}
Message-ID: {original_id}
Subject: Proposta MP-0001-2026

Original synthetic body
--bounce--
'''


@pytest.fixture
def mail_config(db):
    return EmailConnection.objects.create(pk=1, oauth_account_id='12345',
        oauth_refresh=cipher().encrypt(b'synthetic-test-refresh').decode(),
        receiving_enabled=True, sending_enabled=True, receiving_since=timezone.now() - timedelta(days=1))


@pytest.fixture
def sent(staff_user):
    conversation = SupportConversation.objects.create(channel='email', contact_name='Cliente Teste',
        contact_email='client@example.com', subject='Proposta MP-0001-2026', status='awaiting_client')
    return SupportMessage.objects.create(conversation=conversation, sender=staff_user, is_staff=True,
        source='email', body='Synthetic proposal', delivery_status='accepted', email_headers={
            'from': 'atendimento@maputopublicidade.com', 'to': 'client@example.com',
            'rfc_message_id': '<mp-send@example.com>',
        })


def inbound(message_id='777'):
    return {'messageId': message_id, 'folderId': '10', 'fromAddress': 'mailer-daemon@example.net',
            'subject': 'Undelivered Mail Returned to Sender', 'receivedTime': str(int(timezone.now().timestamp() * 1000))}


def zoho_dsn(separator='\x0b', kind='failed', status='550', identifier='<mp-send@example.com>'):
    prefix = dsn(kind, status).split('--bounce\nContent-Type: message/rfc822', 1)[0]
    original = separator.join(['', ' Received: by example.net;', '  synthetic transport',
        f' Message-ID: {identifier}', ' Date: Mon, 30 Nov 2026 03:25:00 +0000',
        ' From: atendimento@maputopublicidade.com', ' To: client@example.com',
        ' Subject: Proposta MP-0001-2026', '', 'Synthetic body', ''])
    return prefix + '--bounce\nContent-Type: text/rfc822\nContent-Transfer-Encoding: 7bit\n\n' + original + '\n--bounce--\n'


@pytest.mark.parametrize('separator', ['\x0b', '\u2028', '\n', '\r\n'])
@pytest.mark.parametrize('kind,status', [('failed', '550'), ('delayed', '450')])
def test_zoho_smtp_codes_and_embedded_header_format(separator, kind, status):
    report = parse_report(zoho_dsn(separator, kind, status))
    assert report['kind'] == kind and report['status_code'] == status
    assert report['original_message_id'] == '<mp-send@example.com>'
    assert report['original_subject'] == 'Proposta MP-0001-2026'


@pytest.mark.parametrize('kind,status', [('failed', '250'), ('failed', '450'), ('delayed', '550'), ('failed', '550 invalid')])
def test_zoho_invalid_or_inconsistent_status_stays_manual(kind, status):
    assert parse_report(zoho_dsn(kind=kind, status=status)) is None


def test_original_id_in_body_is_not_a_header():
    raw = zoho_dsn().replace(' Message-ID: <mp-send@example.com>\x0b', '')
    raw = raw.replace('Synthetic body', 'Synthetic body\x0b Message-ID: <mp-send@example.com>')
    assert parse_report(raw)['original_message_id'] == ''


@pytest.mark.django_db
def test_reprocess_moves_same_bounce_to_source_thread_and_keeps_one_task(sent, staff_user, staff_client):
    old_timestamp = timezone.now() - timedelta(days=2)
    SupportConversation.objects.filter(pk=sent.conversation_id).update(updated_at=old_timestamp)
    old = SupportConversation.objects.create(channel='email', contact_email='mailer-daemon@example.net', subject='Returned mail')
    notice = SupportMessage.objects.create(conversation=old, source='email', body='Synthetic return',
        email_headers={'delivery_issue': {'kind': 'unverified', 'pending': True}})
    notification = PortalNotification.objects.create(recipient=staff_user, title='Returned email', href=f'/admin/apoio?conversa={old.pk}')
    count = SupportMessage.objects.count()
    reprocess_report(notice.pk, zoho_dsn(), staff_user)
    reprocess_report(notice.pk, zoho_dsn(), staff_user)
    notice.refresh_from_db()
    sent.refresh_from_db()
    old.refresh_from_db()
    assert SupportMessage.objects.count() == count
    assert notice.conversation_id == sent.conversation_id
    assert notice.email_headers['delivery_issue']['outbound_id'] == sent.pk
    assert notice.email_headers['delivery_issue']['matched'] is True
    assert notice.email_headers['delivery_reprocessing']['actor_id'] == staff_user.pk
    assert sent.delivery_status == 'failed'
    sent.conversation.refresh_from_db()
    assert sent.conversation.updated_at > old_timestamp
    assert pending_reports().count() == 1 and pending_reports().get().pk == notice.pk
    assert old.status == 'resolved' and old.email_stage == 'resolved'
    notification.refresh_from_db()
    assert notification.href == f'/admin/apoio?conversa={sent.conversation_id}'
    page = staff_client.get('/api/support-conversations/email-failures/').data
    assert page['count'] == 1 and page['results'][0]['conversation_id'] == sent.conversation_id


@pytest.mark.django_db
def test_reprocess_preserves_resolved_tasks_and_rejects_unauthorized_staff(sent, staff_user, client_user):
    from rest_framework.exceptions import PermissionDenied
    notice = SupportMessage.objects.create(conversation=sent.conversation, source='email', body='Notice',
        email_headers={'delivery_issue': {'kind': 'unverified', 'pending': False, 'note': 'Already handled'}})
    reprocess_report(notice.pk, zoho_dsn(), staff_user)
    notice.refresh_from_db()
    assert notice.email_headers['delivery_issue']['note'] == 'Already handled'
    assert notice.email_headers['delivery_issue']['pending'] is False
    with pytest.raises(PermissionDenied):
        reprocess_report(notice.pk, zoho_dsn(), client_user)


@pytest.mark.django_db
def test_reprocess_duplicate_does_not_reopen_an_already_resolved_source(sent, staff_user):
    with transaction.atomic():
        prior = SupportMessage.objects.create(conversation=sent.conversation, source='email', body='Verified report')
        register_report(prior, parse_report(zoho_dsn()), sent)
    prior.email_headers['delivery_issue']['pending'] = False
    prior.save(update_fields=['email_headers'])
    old_timestamp = timezone.now() - timedelta(days=2)
    SupportConversation.objects.filter(pk=sent.conversation_id).update(status='resolved', email_stage='resolved', updated_at=old_timestamp)
    daemon = SupportConversation.objects.create(channel='email', subject='Daemon', contact_email='mailer-daemon@example.net')
    duplicate = SupportMessage.objects.create(conversation=daemon, source='email', body='Unverified duplicate',
        email_headers={'delivery_issue': {'kind': 'unverified', 'pending': True}})
    reprocess_report(duplicate.pk, zoho_dsn(), staff_user)
    duplicate.refresh_from_db()
    sent.conversation.refresh_from_db()
    assert duplicate.email_headers['delivery_issue']['pending'] is False
    assert duplicate.email_headers['delivery_issue']['duplicate_of'] == prior.pk
    assert sent.conversation.status == 'resolved' and sent.conversation.email_stage == 'resolved'
    assert sent.conversation.updated_at == old_timestamp
    assert not pending_reports().exists()


@pytest.mark.parametrize('kind,status', [('failed', '5.1.1'), ('delayed', '4.2.2')])
def test_parse_dsn(kind, status):
    report = parse_report(dsn(kind, status))
    assert report['kind'] == kind and report['status_code'] == status
    assert report['recipient'] == 'client@example.com'
    assert report['original_message_id'] == '<mp-send@example.com>'


def test_normal_mail_positive_receipt_and_oversize_are_not_failures():
    assert parse_report('Subject: Problem\n\nUndelivered mail client@example.com') is None
    assert parse_report(dsn('delivered', '2.0.0')) is None
    assert parse_report('x' * 2_000_001) is None


@pytest.mark.django_db
def test_sync_correlates_deduplicates_and_preserves_client_workflow(mail_config, sent, staff_user, quote):
    sent.conversation.quote = quote
    sent.conversation.save()
    before = (quote.status, quote.proposal_stage, quote.price_approved_at)
    def provider(method, url, **kwargs):
        if url.endswith('/view'):
            return {'data': [inbound()]}
        return {'data': {'content': dsn() if url.endswith('/originalmessage') else 'Synthetic delivery notice'}}
    with patch('apps.core.zoho_mail.headers', return_value={}), patch('apps.core.zoho_mail.provider', side_effect=provider):
        assert sync_mail()['imported'] == 1
        assert sync_mail()['imported'] == 0
    report = pending_reports().get()
    assert report.conversation_id == sent.conversation_id
    assert report.email_headers['delivery_issue']['matched'] is True
    sent.refresh_from_db()
    assert sent.delivery_status == 'failed'
    assert SupportConversation.objects.count() == 1
    assert PortalNotification.objects.filter(recipient=staff_user).count() == 1
    quote.refresh_from_db()
    assert (quote.status, quote.proposal_stage, quote.price_approved_at) == before


@pytest.mark.django_db
def test_missing_or_ambiguous_identifiers_never_mark_another_send(sent):
    report = parse_report(dsn(original_id='<unknown@example.com>'))
    assert match_report(report, timezone.now()) is None
    assert match_report(parse_report(dsn(recipient='other@example.com')), timezone.now()) is None
    sent.pk = None
    sent.save()
    assert match_report(parse_report(dsn()), timezone.now()) is None


@pytest.mark.django_db
def test_duplicate_reports_create_one_task_and_delay_can_become_failure(sent):
    with transaction.atomic():
        first = SupportMessage.objects.create(conversation=sent.conversation, source='email', body='Notice')
        register_report(first, parse_report(dsn('delayed', '4.2.2')), sent)
        duplicate = SupportMessage.objects.create(conversation=sent.conversation, source='email', body='Repeated delay')
        assert register_report(duplicate, parse_report(dsn('delayed', '4.2.2')), sent) is False
        second = SupportMessage.objects.create(conversation=sent.conversation, source='email', body='Final notice')
        assert register_report(second, parse_report(dsn()), sent) is False
    assert pending_reports().count() == 1
    first.refresh_from_db()
    assert first.email_headers['delivery_issue']['kind'] == 'failed'
    with transaction.atomic():
        third = SupportMessage.objects.create(conversation=sent.conversation, source='email', body='Late delayed notice')
        register_report(third, parse_report(dsn('delayed', '4.2.2')), sent)
    sent.refresh_from_db()
    assert sent.delivery_status == 'failed'
    assert sent.email_headers['delivery_report']['kind'] == 'failed'


@pytest.mark.django_db
def test_failed_mime_lookup_preserves_notice_as_manual_task(mail_config, sent):
    from rest_framework.exceptions import ValidationError
    with patch('apps.core.zoho_mail.headers', return_value={}), patch('apps.core.zoho_mail.provider', side_effect=[
        {'data': [inbound()]}, {'data': {'content': 'Synthetic notice'}}, ValidationError('Unavailable'),
    ]):
        assert sync_mail()['imported'] == 1
    assert pending_reports().get().email_headers['delivery_issue']['kind'] == 'unverified'
    sent.refresh_from_db()
    assert sent.delivery_status == 'accepted'


@pytest.mark.django_db
def test_staff_tasks_resolution_and_permissions(staff_client, staff_user, authenticated_client, sent):
    with transaction.atomic():
        message = SupportMessage.objects.create(conversation=sent.conversation, source='email', body='Notice')
        register_report(message, parse_report(dsn()), sent)
    base = '/api/support-conversations/'
    assert authenticated_client.get(base + 'email-failures/').status_code == 403
    assert authenticated_client.post(f'{base}{sent.conversation_id}/email-delivery-resolve/', {}).status_code == 404
    page = staff_client.get(base + 'email-failures/').data
    assert page['count'] == 1 and page['results'][0]['id'] == message.pk
    assert staff_client.get('/api/reception/hq/').data['counts']['email_failures'] == 1
    history = staff_client.get(f'{base}{sent.conversation_id}/messages/').data['results']
    incoming = next(row for row in history if row['id'] == message.pk)
    outgoing = next(row for row in history if row['id'] == sent.pk)
    assert incoming['email_headers']['delivery_issue']['kind'] == 'failed'
    assert outgoing['email_headers']['delivery_report']['status_code'] == '5.1.1'
    assert 'original_message_id' not in incoming['email_headers']['delivery_issue']
    assert 'rfc_message_id' not in outgoing['email_headers']
    wrong = SupportConversation.objects.create(channel='email', contact_email='other@example.com', subject='Other')
    payload = {'report_id': message.pk, 'outcome': 'corrected_address', 'address': 'corrected@example.com', 'note': 'Confirmado por telefone.'}
    draft = EmailDraft.objects.create(conversation=sent.conversation, subject='Proposta', body='Texto preservado', version=3)
    assert staff_client.post(f'{base}{wrong.pk}/email-delivery-resolve/', payload, format='json').status_code == 400
    assert staff_client.post(f'{base}{sent.conversation_id}/email-delivery-resolve/', payload, format='json').status_code == 200
    assert pending_reports().count() == 0
    sent.refresh_from_db()
    assert sent.delivery_status == 'failed'  # Human follow-up must not invent successful delivery.
    sent.conversation.refresh_from_db()
    assert sent.conversation.contact_email == 'corrected@example.com'
    draft.refresh_from_db()
    assert draft.version == 4 and draft.body == 'Texto preservado'
    message.refresh_from_db()
    assert message.email_headers['delivery_issue']['resolved_by'] == staff_user.pk
    history = staff_client.get(f'{base}{sent.conversation_id}/messages/').data['results']
    assert next(row for row in history if row['id'] == message.pk)['email_headers']['delivery_issue']['resolved_at']
    staff_user.profile.staff_role = StaffRole.PRODUCTION
    staff_user.profile.save()
    assert staff_client.get(base + 'email-failures/').status_code == 403


@pytest.mark.django_db
@pytest.mark.parametrize('lookup_fails', [False, True])
def test_send_captures_receipt_without_changing_accepted_on_lookup_failure(mail_config, sent, staff_user, lookup_fails):
    from rest_framework.exceptions import ValidationError
    StaffEmailSignature.objects.create(user=staff_user, display_name='Recepção', title='Atendimento', approved=True)
    SupportMessage.objects.create(conversation=sent.conversation, source='email', body='Pedido', email_id='12345:123', email_headers={'from': 'client@example.com'})
    with patch('apps.core.zoho_mail.send', return_value={'data': {'messageId': '999'}}) as send, patch('apps.core.zoho_mail.headers', return_value={}), patch('apps.core.zoho_mail.provider', **({'side_effect': ValidationError('Unavailable')} if lookup_fails else {'return_value': {'data': {'content': 'Message-ID: <sent-rfc@example.com>\n\nBody'}}})):
        message = send_reply(sent.conversation, staff_user, 'Resposta', uuid.uuid4())
    assert message.email_headers['rfc_message_id'] == ('' if lookup_fails else '<sent-rfc@example.com>')
    assert message.delivery_status == 'accepted'
    send.assert_called_once()


@pytest.mark.django_db
def test_corrected_recipient_is_not_sent_as_a_native_reply_to_old_address(mail_config, sent, staff_user):
    StaffEmailSignature.objects.create(user=staff_user, display_name='Recepção', title='Atendimento', approved=True)
    SupportMessage.objects.create(conversation=sent.conversation, source='email', body='Pedido', email_id='12345:123', email_headers={'from': 'old@example.com'})
    with patch('apps.core.zoho_mail.send', return_value={}) as send:
        send_reply(sent.conversation, staff_user, 'Resposta', uuid.uuid4())
    assert send.call_args.args[3] == ['client@example.com']
    assert send.call_args.kwargs['reply_id'] is None
