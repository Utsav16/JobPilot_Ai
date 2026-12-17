# Playbook: application_answers (version 0)

Goal: complete, true answers that read like the owner wrote them.

1. Contact details, links, location, work authorization, notice period, salary and EEO come only from
   `profile/answers.yaml`. EEO/demographic questions default to "Decline to answer" unless answers.yaml says otherwise.
2. "Why us?": one specific thing about the company (from the brief, with source) + one fact that connects to it.
3. "Tell us about a project": pick the fact or story closest to the job description; situation, what I did,
   result with the exact numbers from facts.yaml.
4. Keep free-text answers under 150 words unless the form asks for more. Mirror the question's words.
5. If a required question has no true answer in answers.yaml or facts, stop and ask the owner. Never guess.
6. Cover letter only when the form asks: the email shape (see write_email), up to 200 words.
