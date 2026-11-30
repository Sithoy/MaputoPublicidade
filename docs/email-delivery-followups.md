# Atendimento delivery follow-up

New mail imported through the existing Zoho inbox sync is checked for delivery
notifications. Candidate notices use Zoho's original-message API to parse the MIME
delivery-status report; normal client correspondence is unchanged. Sync still
runs when the email workspace is open. No background scheduler or automatic
resending is introduced, and previously imported notices are not backfilled.

Zoho reports may use SMTP status codes such as 550/450 instead of enhanced
5.x.x/4.x.x codes, and text/rfc822 originals with indented, Unicode-separated
headers. These are supported without searching the message body for identifiers.
An explicitly authorized staff repair can reprocess an unresolved unverified
notice in place, move it to its exactly matched source thread, preserve its ID
and audit origin, and retire an empty daemon thread. It never resends mail or
reopens a resolved task. Notifications on retired empty threads follow the source.

An exact RFC Message-ID plus recipient match links the notice to a staff send
from the same mailbox within the last 30 days. New sends save this identifier
when Zoho returns a message identifier and its original-message lookup succeeds.
Missing, ambiguous, older or multi-recipient reports remain manual-review tasks;
they never change an unrelated outbound message. Legacy sends without an RFC
identifier therefore require manual review. A receipt lookup failure cannot
turn an accepted send into a retryable failure.

Permanent failures and temporary delays appear in Reception → Emails por
entregar and in the Atendimento email workspace. Repeated matched notices are
grouped per send; failures are not downgraded by late delay notices. The source
email retains its failure status after staff resolve the follow-up task.

Support-authorized staff can open the source email, record an alternative
contact or resend they actually performed, or correct the address of the matched
email conversation. Corrections preserve draft text but invalidate earlier
previews, and are blocked while sending is in progress or unconfirmed. They do
not change the client's global profile or quotation billing contact. Resolution
records the actor, time, outcome and note in the report's internal audit metadata.

Delivery reports are untrusted mail, not proof of client identity or a decision.
They never approve/cancel a proposal, authorize production, confirm payment or
mark mail as delivered. Client APIs cannot read the email channel or these tasks.
No database migration or additional service is required.
