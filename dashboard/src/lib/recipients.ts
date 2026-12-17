// "Who may receive an email" (constitution §3.1, CONTRACTS §22), mirrored from worker/jobpilot/recipients.py so the
// dashboard can say, before the owner approves, which emails the senders will refuse. The senders apply the same rule
// again; this copy only explains it.
import type { Contact, Db, EmailStatus } from './types';

export const PROVEN_SOURCES = ['team_page', 'connections_csv', 'owner', 'manual', 'reply'];

/** 'Priya <Priya@Northwind.example>' → 'priya@northwind.example' ('' when there is no address). */
export function normalizeAddress(address: string | null | undefined): string {
  if (!address) return '';
  const m = /<([^>]+)>/.exec(address);
  const a = (m ? m[1] : address).trim().toLowerCase();
  return /^[^\s@]+@[^\s@]+$/.test(a) ? a : '';
}

export interface RecipientCheck { ok: boolean; reason: string; status: EmailStatus | 'owner' | 'replied' | 'none' }

export function emailOk(contact: Contact | null | undefined, toEmail: string | null | undefined, inbound: ReadonlySet<string>, ownerEmail?: string | null): RecipientCheck {
  const to = normalizeAddress(toEmail);
  if (!to) return { ok: false, reason: 'no recipient address', status: 'none' };
  if (ownerEmail && to === normalizeAddress(ownerEmail)) return { ok: true, reason: "your own address", status: 'owner' };
  if (inbound.has(to)) return { ok: true, reason: 'this person emailed you', status: 'replied' };
  if (!contact) return { ok: false, reason: 'no contact row for this address', status: 'unknown' };
  if (normalizeAddress(contact.email) !== to) return { ok: false, reason: "address differs from the contact's email", status: contact.email_status ?? 'unknown' };
  const status: EmailStatus = contact.email_status ?? 'unknown';
  if (status === 'verified') return { ok: true, reason: 'verified', status };
  if (status === 'risky' || status === 'invalid') return { ok: false, reason: `email is ${status} (never emailed)`, status };
  const sources = [contact.source ?? '', contact.email_source ?? ''];
  if (sources.some((s) => PROVEN_SOURCES.includes(s))) return { ok: true, reason: 'address from a proven source', status };
  return { ok: false, reason: 'email not verified', status };
}

/** Normalized addresses of everyone who has emailed the owner. */
export function inboundAddresses(db: Pick<Db, 'messages'>): Set<string> {
  const out = new Set<string>();
  for (const m of db.messages) {
    if (m.direction !== 'in') continue;
    const a = normalizeAddress(m.from_addr);
    if (a) out.add(a);
  }
  return out;
}

export function recipientCheck(db: Pick<Db, 'contacts' | 'messages'>, o: { contact_id: number | null; to_email: string | null }, inbound?: ReadonlySet<string>): RecipientCheck {
  const contact = (o.contact_id !== null ? db.contacts.find((c) => c.id === o.contact_id) : undefined)
    ?? db.contacts.find((c) => normalizeAddress(c.email) === normalizeAddress(o.to_email) && !!o.to_email);
  return emailOk(contact, o.to_email, inbound ?? inboundAddresses(db));
}
