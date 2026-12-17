# Playbook: find_people (version 0)

Goal: the one or two people who decide on this role, with evidence and a reachable channel.

1. Who to look for, by company size:
   - up to 50 people: a founder (CEO or CTO), then the person who wrote the job post;
   - 50–200: head of engineering / AI / solutions, or the hiring manager named in the post;
   - over 200: the hiring manager plus the recruiter for the role.
2. Sources, best first: the company's team/about/leadership pages, the job post, the company blog and talks,
   GitHub org members, search results. LinkedIn only as a link returned by search; never open it.
3. Record for each person: name, title, why we think they own this role (`evidence` with URLs), public profiles.
4. Email: published on the company's own site → verified. Hunter verifier "valid" (score ≥ 80) → verified.
   A pattern guess with MX → risky (never emailed). No MX → invalid. No SMTP probing.
5. At most 2 people per company. If nobody has a verified email, the package uses the application form and a
   LinkedIn message draft for the owner to send by hand.
