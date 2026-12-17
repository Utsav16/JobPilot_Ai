"""apply: answers.yaml loader, label -> canonical key, option matching and the canonical answers themselves."""
from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from ai_fakes import make_settings
from jobpilot.apply import AnswersInvalid, AnswersMissing, load_answers
from jobpilot.apply.answering import AnswerContext, answer_field, country_code
from jobpilot.apply.answers import parse_answers, question_key
from jobpilot.apply.fields import classify, clean_label, match_option, normalize_field
from jobpilot.config import LLMConfig
from jobpilot.rag.profile import load_profile
from test_apply_common import FakeStore

EXAMPLE = Path(__file__).resolve().parents[2] / "profile.example" / "answers.yaml"


def ctx_for(tmp_path, *, location="Bengaluru, India", answers=None) -> AnswerContext:
    settings = make_settings(tmp_path)
    return AnswerContext(store=FakeStore(), settings=settings,
                         job={"id": 1, "title": "Forward Deployed Engineer", "location_text": location},
                         company={"id": 1, "name": "Acme AI"}, answers=answers or load_answers(settings),
                         profile=load_profile(settings))


def field(label, ftype="text", options=None, required=True, name="q"):
    return normalize_field({"label": label, "name": name, "type": ftype, "options": options or [],
                            "required": required})


# ------------------------------------------------------------------------------------------------- loader
def test_example_answers_load_with_types(tmp_path) -> None:
    a = load_answers(make_settings(tmp_path))
    assert a.contact.first_name == "Asha" and a.full_name == "Asha Rao" and a.work.notice_period_days == 60
    assert a.work.requires_sponsorship is True and a.eeo.default == "Decline to answer"
    assert a.compensation.expected_inr_lpa is None and len(a.custom) == 2   # example shows the optional custom map


def test_live_runs_need_their_own_answers_file(tmp_path) -> None:
    settings = make_settings(tmp_path, llm=LLMConfig(provider="anthropic"))
    (settings.profile_dir / "answers.yaml").unlink()
    with pytest.raises(AnswersMissing, match="copy profile.example/answers.yaml"):
        load_answers(settings)
    assert load_answers(settings, required=False).contact.email is None
    offline = make_settings(tmp_path / "o")
    (offline.profile_dir / "answers.yaml").unlink()
    assert load_answers(offline).contact.first_name == "Asha"          # fake LLM: the fictional example


def test_invalid_answers_name_the_field_never_the_value(tmp_path) -> None:
    settings = make_settings(tmp_path)
    data = yaml.safe_load(EXAMPLE.read_text(encoding="utf-8"))
    data["work"]["notice_period_days"] = "sixty-555-0100"
    (settings.profile_dir / "answers.yaml").write_text(yaml.safe_dump(data), encoding="utf-8")
    with pytest.raises(AnswersInvalid) as info:
        load_answers(settings)
    assert "work.notice_period_days" in str(info.value) and "555-0100" not in str(info.value)
    (settings.profile_dir / "answers.yaml").write_text("- just\n- a list\n", encoding="utf-8")
    with pytest.raises(AnswersInvalid, match="mapping"):
        load_answers(settings)


def test_custom_answers_match_questions_loosely() -> None:
    a = parse_answers({"custom": {"Are you open to working from our office twice a week?": True, "Pronouns": "she/her"}})
    assert a.custom_answer("are you open to working from our office, twice a week") == "Yes"
    assert a.custom_answer("Pronouns *") == "she/her" and a.custom_answer("Why us?") is None
    assert question_key("Why us?") == question_key("why  US") == "why us"


# ------------------------------------------------------------------------------------------------- mapping
@pytest.mark.parametrize("label,ftype,key", [
    ("First Name *", "text", "first_name"), ("Last name", "text", "last_name"), ("Full name ✱", "text", "full_name"),
    ("Name", "text", "full_name"), ("Preferred first name", "text", "preferred_name"), ("Email address", "email", "email"),
    ("Phone number", "tel", "phone"), ("Location (City)", "text", "city"), ("Current location", "text", "location"),
    ("Country", "select", "country"), ("LinkedIn Profile URL", "url", "linkedin"), ("GitHub", "url", "github"),
    ("Portfolio / website", "url", "portfolio"), ("Resume/CV", "file", "resume"), ("Cover Letter", "file", "cover_letter"),
    ("Are you legally authorized to work in the United States without sponsorship?", "select", "work_authorization"),
    ("Will you now or in the future require visa sponsorship?", "select", "sponsorship"),
    ("Are you willing to relocate?", "radio", "relocation"), ("Are you comfortable working remotely?", "radio", "remote"),
    ("What is your notice period?", "select", "notice_period"), ("Earliest start date", "date", "start_date"),
    ("Expected CTC (in LPA)", "number", "salary"), ("Current company", "text", "current_company"),
    ("Years of relevant experience", "number", "years_experience"), ("University", "text", "school"),
    ("How did you hear about us?", "select", "how_did_you_hear"), ("Gender", "select", "eeo_gender"),
    ("Race / Ethnicity", "select", "eeo_race"), ("Veteran Status", "select", "eeo_veteran"),
    ("Disability status", "select", "eeo_disability"), ("Date of birth", "date", "date_of_birth"),
    ("Aadhaar number", "text", "government_id"), ("Bank account number", "text", "bank_details"),
    ("I agree to the privacy policy", "checkbox", "consent"),
    ("Why do you want to work at Acme AI?", "textarea", "free_text"),
    ("Describe a project where you used LLMs", "text", "free_text"),
    ("Do you have experience with Python?", "radio", "free_choice"),
    ("Additional information", "textarea", "additional_info"), ("Department", "select", None),
])
def test_labels_map_to_canonical_keys(label, ftype, key) -> None:
    assert classify(field(label, ftype)) == key


def test_clean_label_and_name_hints() -> None:
    assert clean_label("First Name *") == "First Name" and clean_label("Email ✱ (required)") == "Email"
    assert classify({"label": "", "name": "urls[GitHub]", "type": "url"}) == "github"
    assert classify({"label": "Upload", "name": "resume", "type": "file"}) == "resume"


@pytest.mark.parametrize("value,options,expected", [
    ("Decline to answer", ["Male", "Female", "Decline To Self Identify"], "Decline To Self Identify"),
    ("Decline to answer", ["I am not a protected veteran", "I don't wish to answer"], "I don't wish to answer"),
    ("Decline to answer", ["Prefer not to say", "Yes"], "Prefer not to say"),
    ("Decline to answer", ["Male", "Female"], None),
    (True, ["Yes", "No"], "Yes"), (False, ["Yes", "No"], "No"), ("No", ["Yes, I will", "No, I won't"], "No, I won't"),
    ("India", ["United States", "India", "Other"], "India"),
    ("Company careers page", ["LinkedIn", "Company website", "Referral", "Other"], None),
    ("Bengaluru", [], None), (None, ["Yes"], None),
])
def test_option_matching_never_guesses(value, options, expected) -> None:
    assert match_option(value, options) == expected


# ------------------------------------------------------------------------------------------------- answers
def test_contact_links_and_education_come_from_answers_yaml(tmp_path) -> None:
    ctx = ctx_for(tmp_path)
    assert answer_field(ctx, field("First Name"))["answer"] == "Asha"
    email = answer_field(ctx, field("Email", "email"))
    assert email["answer"] == "asha.rao@example.com" and email["source"] == "answers.yaml:contact.email"
    assert answer_field(ctx, field("Location (City)"))["answer"] == "Bengaluru"
    assert answer_field(ctx, field("Current location"))["answer"] == "Bengaluru, India"
    assert answer_field(ctx, field("LinkedIn URL", "url"))["answer"] == "https://www.linkedin.com/in/example"
    company = answer_field(ctx, field("Current company"))
    assert company["answer"] == "ShipCo Logistics" and company["fact_ids"] == ["shipco-dashboard"]
    assert answer_field(ctx, field("Graduation year", "number"))["answer"] == 2023


def test_work_authorization_is_never_misstated(tmp_path) -> None:
    india = ctx_for(tmp_path / "in")
    q = "Are you legally authorized to work in {}?"
    assert answer_field(india, field(q.format("India"), "select", ["Yes", "No"]))["answer"] == "Yes"
    assert answer_field(india, field(q.format("the United States"), "select", ["Yes", "No"]))["answer"] == "No"
    canada = answer_field(india, field(q.format("Canada"), "select", ["Yes", "No"]))
    assert canada["answer"] is None and canada["needs_human"] is True
    remote = ctx_for(tmp_path / "r", location="Remote")
    unclear = answer_field(remote, field("Are you legally authorized to work in the country where this job is located?",
                                         "select", ["Yes", "No"]))
    assert unclear["needs_human"]
    text = answer_field(india, field("Work authorization", "text"))
    assert text["answer"].startswith("Indian citizen") and text["source"] == "answers.yaml:work.authorization"


def test_sponsorship_follows_the_country(tmp_path) -> None:
    india = ctx_for(tmp_path / "a")
    opts = ["Yes", "No"]
    assert answer_field(india, field("Will you require visa sponsorship to work in India?", "radio", opts))["answer"] == "No"
    assert answer_field(india, field("Will you now or in the future require sponsorship to work in the US?",
                                     "radio", opts))["answer"] == "Yes"
    us_job = ctx_for(tmp_path / "b", location="San Francisco, United States")
    assert answer_field(us_job, field("Will you require visa sponsorship?", "radio", opts))["answer"] == "Yes"
    sg = answer_field(india, field("Will you require sponsorship to work in Singapore?", "radio", opts))
    assert sg["needs_human"] and sg["answer"] is None


def test_notice_period_start_date_and_ranges(tmp_path) -> None:
    ctx = ctx_for(tmp_path)
    ranges = ["Immediately", "Less than 30 days", "30-60 days", "More than 60 days"]
    assert answer_field(ctx, field("What is your notice period?", "select", ranges))["answer"] == "30-60 days"
    assert answer_field(ctx, field("Notice period (days)", "number"))["answer"] == 60
    assert answer_field(ctx, field("Notice period"))["answer"] == "60 days"
    assert answer_field(ctx, field("Earliest start date", "date"))["answer"] == "2027-03-01"
    years = answer_field(ctx, field("Years of experience", "select", ["0-1", "2-3", "4-6", "7+"]))
    assert years["answer"] == "2-3"


def test_eeo_defaults_to_decline_and_never_guesses(tmp_path) -> None:
    ctx = ctx_for(tmp_path)
    gender = answer_field(ctx, field("Gender", "select", ["Male", "Female", "Decline To Self Identify"], required=False))
    assert gender["answer"] == "Decline To Self Identify" and gender["source"] == "answers.yaml:eeo.default"
    forced = answer_field(ctx, field("Gender", "select", ["Male", "Female"], required=True))
    assert forced["answer"] is None and forced["needs_human"]
    assert answer_field(ctx, field("Pronouns", required=False))["answer"] is None     # optional free text stays empty
    custom = ctx_for(tmp_path / "c", answers=parse_answers({"eeo": {"default": "Decline to answer", "gender": "Female"}}))
    assert answer_field(custom, field("Gender", "select", ["Male", "Female"]))["answer"] == "Female"


def test_salary_only_when_required_and_known(tmp_path) -> None:
    ctx = ctx_for(tmp_path)
    assert answer_field(ctx, field("Expected annual salary (INR)", "number", required=False))["answer"] is None
    required_number = answer_field(ctx, field("Expected annual salary (INR)", "number"))
    assert required_number["needs_human"] is True                      # null in answers.yaml: ask the owner
    style = answer_field(ctx, field("What are your salary expectations?", "textarea"))
    assert style["answer"].startswith("Open to a fair range") and style["source"].endswith("answer_style")
    priced = ctx_for(tmp_path / "p", answers=parse_answers({"compensation": {"expected_inr_lpa": 32}}))
    assert answer_field(priced, field("Expected CTC (in LPA)", "number"))["answer"] == 32
    assert answer_field(priced, field("Expected annual salary (INR)", "number"))["answer"] == 3200000
    assert answer_field(priced, field("Expected salary", "text"))["answer"] == "32 LPA"


def test_ids_bank_details_and_birth_dates_are_never_filled(tmp_path) -> None:
    ctx = ctx_for(tmp_path)
    for label in ("Date of birth", "PAN card number", "Bank account number (for payroll)"):
        out = answer_field(ctx, field(label))
        assert out["answer"] is None and out["needs_human"] and "never sends" in out["reason"]
    assert answer_field(ctx, field("Date of birth", required=False))["needs_human"] is False


def test_consent_is_answered_and_listed_for_review(tmp_path) -> None:
    out = answer_field(ctx_for(tmp_path), field("I agree to the privacy policy", "checkbox"))
    assert out["answer"] is True and out["source"] == "consent" and "You agree to" in out["review"]


def test_unknown_required_fields_go_to_the_owner_without_a_model_call(tmp_path, monkeypatch) -> None:
    from test_apply_common import use_llm

    llm = use_llm(monkeypatch)
    out = answer_field(ctx_for(tmp_path), field("Department", "select", ["Engineering", "Sales"]))
    assert out["needs_human"] and out["reason"] == "no answer in answers.yaml or facts.yaml" and llm.calls == []
    optional = answer_field(ctx_for(tmp_path / "b"), field("Department", "select", ["Engineering"], required=False))
    assert optional["answer"] is None and optional["needs_human"] is False


def test_custom_answers_win(tmp_path) -> None:
    answers = parse_answers({"custom": {"Are you open to working from our Bengaluru office two days a week?": "Yes"},
                             "contact": {"first_name": "Asha"}})
    ctx = ctx_for(tmp_path, answers=answers)
    out = answer_field(ctx, field("Are you open to working from our Bengaluru office two days a week?", "radio",
                                  ["Yes", "No"]))
    assert out["answer"] == "Yes" and out["source"] == "answers.yaml:custom"


def test_country_codes() -> None:
    assert country_code("Bengaluru, Karnataka, India") == "IN" and country_code("Remote (US)") == "US"
    assert country_code("Berlin, Germany") == "DE" and country_code("Anywhere") is None
