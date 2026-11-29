"""Delivery reports are untrusted evidence, never client decisions or send commands."""
import re
from datetime import timedelta
from email import policy
from email.parser import Parser
from email.utils import parseaddr

from django.core.exceptions import ValidationError
from django.core.validators import validate_email

from .models import SupportMessage

MAILBOX = 'atendimento@maputopublicidade.com'


def bounce_candidate(sender, subject):
    if 'delivery status notification (success)' in subject.lower():
        return False
    local = sender.split('@')[0].lower()
    return local in {'mailer-daemon', 'postmaster', 'mail-daemon'} or any(
        text in subject.lower() for text in ('undelivered mail', 'delivery status notification',
                                            'delivery failure', 'mail delivery failed', 'failure notice',
                                            'returned to sender', 'delivery delayed'))


def message_identifier(value):
    value = str(value or '').strip()
    return value if re.fullmatch(r'<[^<>\s]{1,250}@[^<>\s]{1,250}>', value) else ''


def parse_report(raw):
    if not isinstance(raw, str) or len(raw) > 2_000_000:
        return None
    message = Parser(policy=policy.default).parsestr(raw)
    if message.get_content_type() != 'multipart/report' or message.get_param('report-type') != 'delivery-status':
        return None
    original_id = ''
    original_subject = ''
    recipients = []
    for part in message.walk():
        if part.get_content_type() in {'message/rfc822', 'text/rfc822-headers'}:
            payload = part.get_payload()
            original = payload[0] if isinstance(payload, list) and payload else Parser(policy=policy.default).parsestr(str(payload))
            original_id = message_identifier(original.get('Message-ID')) or original_id
            original_subject = str(original.get('Subject', ''))[:255]
        if part.get_content_type() != 'message/delivery-status':
            continue
        for block in part.get_payload() if isinstance(part.get_payload(), list) else []:
            original_id = message_identifier(block.get('Original-Message-ID')) or original_id
            action = str(block.get('Action', '')).strip().lower()
            status = str(block.get('Status', '')).strip()
            recipient = parseaddr(str(block.get('Final-Recipient', block.get('Original-Recipient', ''))).split(';', 1)[-1])[1].lower()
            try:
                validate_email(recipient)
            except ValidationError:
                continue
            if not ((action == 'failed' and re.fullmatch(r'5\.\d{1,3}\.\d{1,3}', status)) or
                    (action == 'delayed' and re.fullmatch(r'4\.\d{1,3}\.\d{1,3}', status))):
                continue
            recipients.append({'recipient': recipient, 'status_code': status, 'kind': action})
    if not recipients:
        return None
    # A normal Atendimento send has one recipient. Keep multi-recipient reports for review.
    primary = recipients[0]
    status = primary['status_code']
    reason = ('Falha temporária: confirmar entrega antes de reenviar.' if primary['kind'] == 'delayed' else
              'Endereço inexistente ou inválido.' if status.startswith('5.1.') else
              'Caixa cheia ou indisponível.' if status.startswith('5.2.') else
              'Mensagem rejeitada por política de segurança.' if status.startswith('5.7.') else
              'O servidor do destinatário recusou a entrega.')
    return {**primary, 'reason': reason, 'original_message_id': original_id,
            'original_subject': original_subject, 'recipients': recipients[:20], 'pending': True}


def pending_reports():
    return SupportMessage.objects.filter(source='email', is_staff=False,
                                        email_headers__delivery_issue__pending=True)


def match_report(report, received):
    if not report or not report['original_message_id'] or len(report['recipients']) != 1:
        return None
    candidates = SupportMessage.objects.filter(
        source='email', is_staff=True, conversation__channel='email',
        created_at__lte=received, created_at__gte=received - timedelta(days=30),
        email_headers__from=MAILBOX, email_headers__to=report['recipient'],
        email_headers__rfc_message_id=report['original_message_id'],
    ).select_related('conversation')
    rows = list(candidates[:2])
    return rows[0] if len(rows) == 1 else None


def register_report(message, report, outbound):
    report = {**report, 'matched': bool(outbound), 'outbound_id': outbound.pk if outbound else None}
    if outbound:
        # Lock the source send to serialize duplicate imports for the same delivery attempt.
        outbound = SupportMessage.objects.select_for_update().get(pk=outbound.pk)
        previous_reports = SupportMessage.objects.filter(source='email', is_staff=False,
            email_headers__delivery_issue__outbound_id=outbound.pk).exclude(pk=message.pk)
        # Resolve against the active canonical task, never a newer duplicate notice.
        previous = (previous_reports.filter(email_headers__delivery_issue__pending=True).order_by('pk').first()
                    or previous_reports.filter(email_headers__delivery_issue__kind='failed').order_by('pk').first()
                    or previous_reports.order_by('pk').first())
        if previous and not (previous.email_headers['delivery_issue'].get('kind') == 'delayed'
                             and report['kind'] == 'failed' and not previous.email_headers['delivery_issue'].get('pending')):
            previous_issue = previous.email_headers['delivery_issue']
            if previous_issue.get('pending') and previous_issue.get('kind') == 'delayed' and report['kind'] == 'failed':
                previous.email_headers = {**previous.email_headers, 'delivery_issue': {**previous_issue,
                    'kind': report['kind'], 'reason': report['reason'], 'status_code': report['status_code']}}
                previous.save(update_fields=['email_headers'])
            report.update(pending=False, duplicate_of=previous.pk)
        if outbound.delivery_status != 'failed' or report['kind'] == 'failed':
            outbound.delivery_status = 'failed' if report['kind'] == 'failed' else 'delayed'
            outbound.email_headers = {**outbound.email_headers, 'delivery_report': {
                'recipient': report['recipient'], 'status_code': report['status_code'],
                'kind': report['kind'], 'reason': report['reason'], 'report_id': message.pk,
            }}
        outbound.save(update_fields=['delivery_status', 'email_headers'])
    message.email_headers = {**message.email_headers, 'delivery_issue': report}
    message.save(update_fields=['email_headers'])
    return report['pending']


def report_scope(conversations):
    return pending_reports().filter(conversation_id__in=conversations.values('pk'))


