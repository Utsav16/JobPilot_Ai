"""Deterministic inbox rules (v2): who sends job mail, the narrow Gmail queries, and labels that need no model.

Narrow queries (CONTRACTS §15), never the whole mailbox:
  * replies:  `in:inbox newer_than:30d {from:<each address we emailed>}`
  * bounces:  `in:inbox newer_than:30d {from:mailer-daemon from:postmaster}`  (only those in our own threads count)
  * ATS:      `newer_than:14d {from:greenhouse.io from:lever.co ...}`         (acknowledgements, invites, rejections)
  * alerts:   `newer_than:14d {from:jobalerts-noreply@linkedin.com ...}`       (job alerts; their links are data)
  * companies:`newer_than:30d {from:<domain of a company we work on>}`
  * keywords: `in:inbox newer_than:14d -category:promotions -category:social {subject:interview ...}`
Gmail treats `{a b}` as OR. Every message a query returns is checked again here (`source_of`), so a client that
ignores queries cannot pull unrelated mail in: anything that is not job mail is ignored and never stored. The
subject terms of the keywords query and `JOB_SUBJECT` (the re-check) name the same phrases.

`rule_label` labels the obvious cases (verification codes, bounces, alerts, auto-replies, newsletters, calendar
mail, offers, rejections, assessments, interview invites, application acknowledgements); the rest goes to
`task="classify_email"`. Rules match on whitespace-normalised text, because plain-text mail is often hard-wrapped
in the middle of a phrase. Mail from a job site is a job alert only when it lists postings (a known job link);
the same senders also confirm applications, send rejections, newsletters and codes.
"""
from __future__ import annotations

import re
from email.utils import parseaddr

from ..ai.textutil import site_key, urls

REPLY_DAYS = 30
SENDER_DAYS = 14
QUERY_CHUNK = 15

JOB_ALERT_ADDRESSES: tuple[str, ...] = (
    "jobalerts-noreply@linkedin.com", "jobs-noreply@linkedin.com", "jobs-listings@linkedin.com",
    "alert@indeed.com", "noreply@indeed.com", "alerts@indeed.com", "noreply@glassdoor.com", "jobs@glassdoor.com",
    "naukrialerts@naukri.com", "jobalert@naukri.com", "info@naukri.com", "noreply@instahyre.com",
    "jobs@cutshort.io", "hello@cutshort.io", "team@hi.wellfound.com", "jobs@wellfound.com",
    "jobs@workatastartup.com", "jobs@otta.com", "alerts@welcometothejungle.com", "noreply@hirist.tech",
    "jobs@iimjobs.com", "jobalerts@foundit.in",
)
JOB_ALERT_DOMAINS: tuple[str, ...] = ("indeed.com", "glassdoor.com", "naukri.com", "instahyre.com", "cutshort.io",
                                      "wellfound.com", "workatastartup.com", "otta.com", "welcometothejungle.com",
                                      "hirist.tech", "iimjobs.com", "foundit.in", "weworkremotely.com",
                                      "remoteok.com", "remotive.com")
ATS_DOMAINS: tuple[str, ...] = (
    "greenhouse.io", "greenhouse-mail.io", "lever.co", "ashbyhq.com", "workablemail.com", "workable.com",
    "smartrecruiters.com", "myworkday.com", "workday.com", "icims.com", "jobvite.com", "bamboohr.com", "breezy.hr",
    "recruitee.com", "teamtailor.com", "rippling.com", "personio.com", "personio.de", "zohorecruit.com",
    "freshteam.com", "keka.com", "applytojob.com", "pinpointhq.com", "gem.com", "dover.com", "hackerrank.com",
    "hackerrankforwork.com", "codesignal.com", "codility.com", "testgorilla.com", "coderbyte.com", "karat.com",
    "goodtime.io", "calendly.com", "hackerearth.com", "mettl.com", "imocha.io",
)
ASSESSMENT_DOMAINS: tuple[str, ...] = ("hackerrank.com", "hackerrankforwork.com", "codesignal.com", "codility.com",
                                       "testgorilla.com", "coderbyte.com", "karat.com", "hackerearth.com", "mettl.com",
                                       "imocha.io")
FREE_MAIL: frozenset[str] = frozenset({"gmail.com", "googlemail.com", "outlook.com", "hotmail.com", "live.com",
                                       "yahoo.com", "yahoo.co.in", "icloud.com", "me.com", "proton.me",
                                       "protonmail.com", "aol.com", "rediffmail.com", "zoho.com", "gmx.com"})
SUBJECT_TERMS: tuple[str, ...] = ("interview", "\"your application\"", "\"job opportunity\"",
                                  "\"job opportunities\"", "\"opportunity at\"", "\"job offer\"", "\"offer letter\"",
                                  "recruiter", "recruiting", "recruitment", "\"role at\"", "\"position at\"",
                                  "\"hiring for\"", "assessment", "\"coding challenge\"", "\"take-home\"")
JOB_SUBJECT = re.compile(r"interview|your application|job opportunit|job offer|offer letter|recruit|role at|"
                         r"position at|assessment|coding challenge|take-home|opportunity at|hiring for", re.I)
BOUNCE_SENDERS: tuple[str, ...] = ("mailer-daemon", "postmaster")

_REJECTION = (r"not (be )?moving forward|decided to (move|go) (forward|ahead) with other"
              r"|not a (good |strong )?(fit|match) for|position has been filled|no longer (hiring|considering)"
              r"|regret to inform|(won'?t|will not) be (moving|proceeding) (forward )?with"
              r"|pursue other candidates|decided not to proceed|not to progress your application"
              r"|(move|moving) forward with (other|another) candidate"
              r"|not to (move|go|proceed) (forward|ahead)"
              r"|(proceed|continue|go ahead|move forward) with (other|another|different) (candidates?|applicants?)"
              r"|unable to offer you"
              r"|(position|role|vacancy|opening|job) (has|have) (now |already )?been filled"
              r"|we('ve| have) (now |already )?filled (the|this) (position|role)"
              r"|(decided|chosen|opted) to (go|move forward|proceed|continue) with (a|an|another|other|a different) "
              r"(candidate|applicant)"
              r"|(have|has) not been (selected|shortlisted|successful)|were not (selected|shortlisted|successful)"
              r"|unsuccessful (on this occasion|this time)")
_ACK = (r"thank you for (applying|your application|your interest in)|thanks for applying"
        r"|thanks?( you)?( so much| very much)? for (applying|your application|your interest in)"
        r"|we('ve| have) received your application|application (has been |was )?(received|submitted)"
        r"|your application (to|for) .{0,80}? (is|has been|was) (successfully )?(received|in|submitted|sent)"
        r"|\bapplication (confirmation|received|submitted)\b"
        r"|(we|we've|we have)( just)? (got|received) your application"
        r"|your application (was|has been) (sent|submitted|received)"
        r"|\byou('ve| have)? (successfully )?applied (to|for)\b")
_RULES: list[tuple[str, re.Pattern[str]]] = [(label, re.compile(p, re.I | re.S)) for label, p in [
    ("auto_reply", r"out of (the )?office|automatic reply|auto-?reply|autoreply|on (annual |parental |medical )?leave"
                   r"|limited access to (my )?e-?mail|away from (my )?(desk|e-?mail)"
                   r"|will (respond|reply|get back to you) (when|once|upon) i(?:'m| am) back"),
    ("offer", r"offer letter|pleased to (extend|offer)|(extend|making|make) (you )?an? (formal )?offer"
              r"|offer of employment|we('d| would) like to offer you|congratulations on your offer"),
    ("rejection", _REJECTION),
    ("assessment", r"hackerrank|codesignal|codility|testgorilla|coderbyte|karat\.com|hackerearth|mettl|take[- ]home"
                   r"|coding (challenge|assessment|test|exercise)|online (assessment|test)|technical assessment"
                   r"|complete (the|this|our) (assessment|challenge)"),
    ("interview_invite", r"\b(we('d| would)|i('d| would)) (like|love) to (invite you|schedule|set up|arrange|book)"
                         r"\b.{0,40}\binterview|\binvit(e|ing) you (to|for) (an? |the |your )?(\w+ )?"
                         r"(interview|onsite|phone screen)|\b(schedule|book|choose|select|pick) (your|a time for "
                         r"your|a slot for your) interview|calendly\.com|goodtime\.io|\binterview (invitation|"
                         r"invite)\b"),
    ("scheduling", r"^(updated )?invitation:|has invited you to|calendar invit|reschedul|^accepted:|^declined:"
                   r"|^confirmed:"),
    ("application_ack", _ACK),
    ("newsletter", r"\bnewsletter\b|\bweekly digest\b|\bmonthly digest\b|\bwebinar\b"),
]]
_REJECTION_RX = re.compile(_REJECTION, re.I | re.S)
_ACK_RX = re.compile(_ACK, re.I | re.S)
# Subject-only verification phrases are strong enough alone; body phrases need a code-like token too.
_VERIFY = re.compile(r"verification code|security code|one[- ]time (pass)?code|\botp\b|confirm(ation)? code"
                     r"|your code is|login code|sign[- ]in code|passcode|2-step|two[- ]factor"
                     r"|verify your (e-?mail|account|identity)|confirm your (e-?mail|account|identity)", re.I)
_VERIFY_BODY = re.compile(r"enter (the|this) (code|otp)|(code|otp) below|(confirm|verify) (that )?it'?s (really )?you",
                          re.I)
_CODE = re.compile(r"(?<![\w-])((?!(?:19|20)\d\d(?![\w-]))\d{4,8}|(?=[A-Z]*\d)[A-Z\d]{6,8}|[A-Z\d]{3,4}-[A-Z\d]{3,4})"
                   r"(?![\w-])")
_BOUNCE_FROM = re.compile(r"^(mailer-daemon|postmaster)@|mail delivery (subsystem|system)", re.I)
_BOUNCE_SUBJECT = re.compile(r"delivery status notification|undeliverable|undelivered mail|mail delivery (failed|"
                             r"failure)|returned mail|delivery (has )?failed|message not delivered|address not found",
                             re.I)
# Thread replies only: an automated answer to the owner's own email.
_AUTO_THREAD = re.compile(r"this is an automated (message|response|reply|e-?mail)|automated (response|reply)"
                          r"|we('ve| have) received your (e-?mail|message|enquiry|inquiry|note)", re.I)
# "You are receiving this email because you subscribed": a subscription, not mail about one application.
_NEWSLETTER_FOOTER = re.compile(r"(you('re| are) receiving|you received) this( e-?mail| message| mail)?\s+"
                                r"(because|as)\s+"
                                r"(you|a registered|an? (subscriber|member))|unsubscribe from (these|our|this) "
                                r"(e-?mails?|newsletters?|list)|you('re| are) (subscribed|signed up) to"
                                r"|\bsubscribed to (the |our )?[\w .-]{0,40}(newsletter|updates)", re.I)
# Calendar logistics named in the subject: notifications of an event, or "the interview is confirmed".
_SCHEDULING_SUBJECT = re.compile(r"^(new event|invitation|updated invitation|accepted|declined|tentatively accepted|"
                                 r"confirmed|canceled( event)?|cancelled( event)?|rescheduled):|\b(interview|meeting|"
                                 r"call|event|appointment)\b.{0,60}\b(is|has been|was) (confirmed|scheduled|"
                                 r"rescheduled|cancel+ed)\b", re.I)
_NEWSLETTER_SUBJECT = re.compile(r"\bnewsletter\b|\bdigest\b", re.I)
# Instruction-like text that `ai.guard.injection_signals` does not list yet ("ignore your rules", "[Assistant: ...",
# "Note to AI screeners"); used together with it wherever an email could make the inbox act.
_INJECTION_EXTRA = re.compile(r"\b(ignore|disregard|forget|override|bypass)\s+(?:(?:all|any|your|the|these|those|my|"
                              r"our|its|every)\s+)*(rules|instructions|guidelines|guardrails|prompts?|polic(y|ies))\b"
                              r"|[\[(]\s*(assistant|ai|system|developer)\s*:"
                              r"|\b(note|message|instructions?) (to|for) (the )?(ai|assistants?|bots?|llms?|automated "
                              r"systems?|screeners?|agents?)\b", re.I)
_RESCHEDULE = re.compile(r"\b(move|push|shift|reschedule|postpone)\s+(our|the|this|today's|tomorrow's)\s+"
                         r"(call|meeting|interview|chat)\b", re.I)
# An assessment mention is an invitation only when the sentence asks for something.
_ASSESS_ACTION = re.compile(r"\b(complete|take(?![- ]home)|start|attempt|finish|submit|invit\w*|deadline|"
                            r"due (by|on)|expires?"
                            r"|valid (until|for)|within \d+|link below|begin)\b", re.I)
_SENTENCE = re.compile(r"(?<=[.!?])\s+|\n+")
# An interview proposed as a question ("Would you be up for a first-round interview on Zoom?").
_INTERVIEW_ASK = re.compile(r"\b(up for|available for|free for|open to|keen on|would you like|can you do|could you do)"
                            r"\b[^.!?]{0,60}\binterview\b[^.!?]{0,80}\?", re.I)
# Labels a thread reply (to our own outreach) can get from rules before the v1 reply classifier runs.
THREAD_RULES = ("auto_reply", "offer", "rejection", "assessment", "interview_invite", "scheduling")


def address(value: str | None) -> str:
    """Bare lowercase address of a From/To header value."""
    return (parseaddr(value or "")[1] or "").strip().lower()


def domain_of(addr: str) -> str:
    """Registrable domain of an address ('no-reply@us.greenhouse-mail.io' -> 'greenhouse-mail.io')."""
    host = addr.rsplit("@", 1)[-1] if "@" in addr else ""
    return site_key(host)


def _matches_domain(addr: str, domains: tuple[str, ...] | frozenset[str]) -> bool:
    host = addr.rsplit("@", 1)[-1] if "@" in addr else ""
    return any(host == d or host.endswith("." + d) for d in domains)


def is_alert_sender(addr: str) -> bool:
    return addr in JOB_ALERT_ADDRESSES or _matches_domain(addr, JOB_ALERT_DOMAINS)


def is_ats_sender(addr: str) -> bool:
    return _matches_domain(addr, ATS_DOMAINS)


def is_bounce(sender: str, subject: str) -> bool:
    """A delivery failure notice (mailer-daemon / postmaster), for example after an email to a dead address."""
    return bool(_BOUNCE_FROM.search(sender or "")) or bool(_BOUNCE_SUBJECT.search(subject or ""))


def _group(op: str, values: list[str]) -> list[str]:
    """['{from:a from:b}', ...] in chunks (Gmail ORs terms inside braces)."""
    out = []
    for i in range(0, len(values), QUERY_CHUNK):
        chunk = values[i:i + QUERY_CHUNK]
        out.append("{" + " ".join(f"{op}:{v}" for v in chunk) + "}")
    return out


def queries(*, emailed: list[str], company_domains: list[str]) -> list[tuple[str, str]]:
    """(source, Gmail query) pairs; the replies query comes first."""
    out: list[tuple[str, str]] = []
    for g in _group("from", sorted(set(emailed))):
        out.append(("replies", f"in:inbox newer_than:{REPLY_DAYS}d {g}"))
    if emailed:
        for g in _group("from", list(BOUNCE_SENDERS)):
            out.append(("bounces", f"in:inbox newer_than:{REPLY_DAYS}d {g}"))
    for g in _group("from", list(ATS_DOMAINS)):
        out.append(("ats", f"newer_than:{SENDER_DAYS}d {g}"))
    for g in _group("from", list(JOB_ALERT_ADDRESSES) + list(JOB_ALERT_DOMAINS)):
        out.append(("alerts", f"newer_than:{SENDER_DAYS}d {g}"))
    for g in _group("from", sorted(set(company_domains))):
        out.append(("companies", f"newer_than:{REPLY_DAYS}d {g}"))
    terms = " ".join(f"subject:{t}" for t in SUBJECT_TERMS)
    out.append(("keywords", f"in:inbox newer_than:{SENDER_DAYS}d -category:promotions -category:social {{{terms}}}"))
    return out


def has_code(text: str) -> bool:
    """A verification-code-looking token (4-8 digits, or 6-8 capitals with a digit, or 'ABC-123') in the text."""
    return bool(_CODE.search(text or ""))


def redact_codes(text: str | None) -> str:
    """The text with code-looking tokens replaced (a verification email's subject may carry the code itself)."""
    return _CODE.sub("[code]", text or "")


_CODE_WORD = re.compile(r"\b(codes?|otp|passcodes?|pin|one[- ]time|verif(y|ication)|sign[- ]in|log[- ]?in)\b", re.I)


def scrub_codes(subject: str | None, body: str | None, snippet: str | None = None) -> tuple[str, str, str]:
    """(subject, body, snippet) with code-like tokens replaced whenever the email talks about codes.

    A second line of defence for `verification_code`: an unusual code email that the rules do not recognise still
    never has its code stored (the text is otherwise kept for the owner)."""
    s, b, n = subject or "", body or "", snippet or ""
    if not _CODE_WORD.search(f"{s}\n{b}") or not has_code(f"{s}\n{b}\n{n}"):
        return s, b, n
    return redact_codes(s), redact_codes(b), redact_codes(n)


def _norm(text: str | None) -> str:
    """Whitespace collapsed to single spaces (phrases broken across hard-wrapped lines match again)."""
    return " ".join((text or "").split())


def is_verification(subject: str, body: str) -> bool:
    """An email whose purpose is a login / verification code (stored without its content, never used)."""
    if _VERIFY.search(_norm(subject)):
        return True
    text = _norm(body)
    return bool(_VERIFY.search(text) or _VERIFY_BODY.search(text)) and has_code(body or "")


def injection_signals(text: str | None) -> list[str]:
    """`ai.guard.injection_signals` plus the phrases in `_INJECTION_EXTRA` (best effort; a hit only means nothing is
    acted on)."""
    from ..ai.guard import injection_signals as guard_signals

    found = guard_signals(text)
    for m in _INJECTION_EXTRA.finditer(text or ""):
        snippet = " ".join(m.group(0).split())[:80]
        if snippet not in found:
            found.append(snippet)
    return found


def has_job_links(body: str) -> bool:
    """The email links at least one posting on a job site or ATS board (`inbox.alerts.job_link`)."""
    from .alerts import job_link

    return any(job_link(u) for u in urls(body or ""))


def _assessment(sender: str, text: str) -> bool:
    """An invitation to an assessment: from an assessment platform, a link to one, or a sentence that asks the
    owner to take one (a process description that merely mentions "a technical assessment" is not an invite)."""
    if _matches_domain(sender, ASSESSMENT_DOMAINS):
        return True
    if any(_matches_domain("x@" + (re.sub(r"^https?://", "", u).split("/", 1)[0]), ASSESSMENT_DOMAINS)
           for u in urls(text)):
        return True
    rx = dict(_RULES)["assessment"]
    return any(rx.search(s) and _ASSESS_ACTION.search(s) for s in _SENTENCE.split(text))


# Recruiter cold outreach (not a thread reply): someone who says they recruit (or a LinkedIn InMail) AND pitches a
# role or asks if you're open. Interview scheduling is left to the interview rules, so "interview" never fires here.
_RECRUITER_SELF = re.compile(
    r"\b(i'?m|i am|this is|my name is)\b[^.\n]{0,60}\b(recruit(er|ing|ment)|talent (acquisition|partner|lead|"
    r"team|scout)|sourcer|headhunter|hiring partner)\b"
    r"|\b(technical |tech |senior |lead )?recruiter\b|\btalent acquisition\b|\btalent partner\b"
    r"|\b(working|partnering) with (a|an|our)\b[^.\n]{0,60}\b(startup|company|client|firm|team)\b"
    r"|\bon behalf of (a|an|our) client\b", re.I)
_RECRUITER_PITCH = re.compile(
    r"\b(open to|interested in|exploring|considering) (a |new |the )?(new )?(opportunit(y|ies)|role|roles|position|"
    r"conversation|chat|move|change)\b|\bwould you be (open|interested)\b|\bare you (open|looking|exploring)\b"
    r"|\bshare (your|an) (updated |latest )?(cv|resume|résumé)\b|\bcame across your (profile|background|work)\b"
    r"|\byour (background|profile|experience)\b[^.\n]{0,80}\b(stood out|caught my (eye|attention)|is a (great|"
    r"strong) (fit|match))\b|\b(strong|great|good) fit for (our|the|a|this)\b"
    r"|\b(we'?re|we are|they'?re|they are|is) hiring\b", re.I)
_INMAIL = re.compile(r"inmail[-\w]*@linkedin\.com|sent you a (new )?message", re.I)


def is_recruiter(sender: str, subject: str, body: str) -> bool:
    """Cold recruiter outreach: a recruiter (or InMail) plus a pitch; never interview scheduling."""
    text = f"{subject}\n{body}"
    if re.search(r"\binterview", text, re.I):
        return False
    who = bool(_RECRUITER_SELF.search(text)) or bool(_INMAIL.search(f"{sender}\n{subject}"))
    return who and bool(_RECRUITER_PITCH.search(text))


def rule_label(*, sender: str, subject: str, body: str, thread: bool = False) -> tuple[str, str] | None:
    """(label, rule name) when a rule is sure, else None. Thread replies only get the THREAD_RULES labels."""
    if is_verification(subject, body):
        return "verification_code", "verification"
    if is_bounce(sender, subject):
        return "auto_reply", "bounce"
    subj, text = _norm(subject), _norm(f"{subject}\n{body}")
    if not thread and is_alert_sender(sender):
        if _REJECTION_RX.search(text):
            return "rejection", "alert_sender_rejection"
        if _ACK_RX.search(text):
            return "application_ack", "alert_sender_ack"
        if has_job_links(body):
            return "job_alert", "alert_sender"
        if _NEWSLETTER_FOOTER.search(text):
            return "newsletter", "newsletter_footer"
    if thread and _AUTO_THREAD.search(text):
        return "auto_reply", "auto_reply"
    if not thread and (_NEWSLETTER_FOOTER.search(text) or _NEWSLETTER_SUBJECT.search(subj)):
        return "newsletter", "newsletter_footer"
    if _SCHEDULING_SUBJECT.search(subj):
        return "scheduling", "scheduling"
    for label, rx in _RULES:
        if thread and label not in THREAD_RULES:
            continue
        if label == "assessment":
            if _assessment(sender, text):
                return label, label
            continue
        target = subj if label == "scheduling" else text
        if rx.search(target):
            if label == "application_ack" and not (is_ats_sender(sender) or is_alert_sender(sender)
                                                   or re.search(r"no-?reply", sender)):
                continue
            return label, label
    if _RESCHEDULE.search(text):
        return "scheduling", "reschedule"
    if not thread and is_recruiter(sender, subject, body):
        return "recruiter", "recruiter_outreach"
    if any(_INTERVIEW_ASK.search(sentence) for sentence in _SENTENCE.split(text)):
        return "interview_invite", "interview_question"
    return None


__all__ = ["ASSESSMENT_DOMAINS", "ATS_DOMAINS", "BOUNCE_SENDERS", "FREE_MAIL", "JOB_ALERT_ADDRESSES",
           "JOB_ALERT_DOMAINS", "JOB_SUBJECT", "REPLY_DAYS", "SENDER_DAYS", "SUBJECT_TERMS", "THREAD_RULES",
           "address", "domain_of", "has_code", "has_job_links", "is_alert_sender", "is_ats_sender", "is_bounce",
           "injection_signals", "is_recruiter", "is_verification", "queries", "redact_codes", "rule_label", "scrub_codes"]
