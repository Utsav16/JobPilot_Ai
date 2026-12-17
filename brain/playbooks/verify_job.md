# Playbook: verify_job (version 0)

Goal: never waste the owner's time on a fake, scam or ghost job, and never block a real one without saying why.

Strong signs it is real: the post is on the company's own ATS board or careers domain; the company domain is old
(RDAP), resolves and has MX; the company appears independently in search results or news; the post is recent.

Scam signs (any one → scam): asks for money, a "training fee", equipment purchase or crypto; contact only by
Telegram/WhatsApp; "HR" using a free email domain; offer without interview; asks for ID numbers or bank details.

Ghost-job signs (lower trust, not scam): open more than 45 days, reposted repeatedly, vague duties, no team named,
company recently announced a hiring freeze or layoffs.

Decide: hard scam sign → scam. Otherwise score the signals: ≥ 0.75 verified, ≥ 0.45 suspicious, else unknown when
data is missing. Every signal keeps its evidence URL. Explain the verdict in one plain sentence.
