"""Fictional names shared by the dataset builders. Every company domain is `.example`; no person exists."""
from __future__ import annotations

import hashlib
import random
import re

OWNER_FIRST = "Asha"
OWNER_FULL = "Asha Rao"
OWNER_EMAIL = "asha.rao@example.com"

# The inbox world's pipeline: key -> (name, domain, opportunity stage, job title, ATS, contact we emailed or None).
PIPELINE: dict[str, dict] = {
    "harborline": {"name": "Harborline AI", "domain": "harborline.example", "stage": "outreach_sent",
                   "role": "Forward Deployed Engineer", "ats": "greenhouse",
                   "contact": ("Nikhil Rao", "nikhil", "Head of Engineering")},
    "ledgerwise": {"name": "Ledgerwise", "domain": "ledgerwise.example", "stage": "applied",
                   "role": "Applied AI Engineer", "ats": "lever", "contact": None},
    "cartwheel": {"name": "Cartwheel Commerce", "domain": "cartwheel.example", "stage": "applied",
                  "role": "AI Solutions Engineer", "ats": "ashby",
                  "contact": ("Farah Qureshi", "farah", "Engineering Manager")},
    "quarry": {"name": "Quarry Labs", "domain": "quarrylabs.example", "stage": "awaiting_approval",
               "role": "Forward Deployed Engineer, Agents", "ats": "ashby", "contact": None},
    "medisync": {"name": "Medisync Health", "domain": "medisync.example", "stage": "following_up",
                 "role": "LLM Engineer", "ats": "lever", "contact": ("Kavya Iyer", "kavya", "Co-founder & CTO")},
    "paylane": {"name": "Paylane", "domain": "paylane.example", "stage": "outreach_sent",
                "role": "Solutions Engineer, AI", "ats": "greenhouse",
                "contact": ("Maya Chen", "maya", "Head of Solutions")},
    "monsoon": {"name": "Monsoon Logistics", "domain": "monsoonlogistics.example", "stage": "interviewing",
                "role": "AI Engineer, Operations", "ats": "workable",
                "contact": ("Imran Shaikh", "imran", "Founder & CEO")},
    "ferrolink": {"name": "Ferrolink", "domain": "ferrolink.example", "stage": "applied",
                  "role": "Machine Learning Engineer", "ats": "greenhouse", "contact": None},
}
THREADED = [k for k, v in PIPELINE.items() if v["contact"]]

OTHER_COMPANIES = [
    "Vectorhaus", "Orbitwise", "Pixelmint Labs", "Cobaltline", "Tessellate AI", "Brightloom", "Northstar Freight",
    "Sundial Analytics", "Riverbend Robotics", "Lumenstack", "Quantaleaf", "Saffron Systems", "Indigo Ledger",
    "Cinder Cloud", "Marigold Health", "Beacon Foundry", "Tandem Ops", "Glasswing Data", "Corvid Labs", "Juniper Grid",
    "Halcyon Pay", "Wavelet AI", "Stonefly", "Peregrine Logistics", "Copperleaf", "Driftwood AI", "Basalt Security",
    "Fernhill Analytics", "Kitewire", "Opaline Systems", "Tidepool Data", "Amberline", "Graphite Freight",
    "Monarch Ops", "Nimbus Ledger", "Lattice Forge",
]
ROLES = [
    "Forward Deployed Engineer", "Applied AI Engineer", "AI Solutions Engineer", "Machine Learning Engineer",
    "LLM Engineer", "Solutions Engineer, AI", "AI Engineer, Agents", "Founding Engineer (AI)",
    "Data Scientist, GenAI", "Customer Engineer, ML Platform", "AI Deployment Engineer", "Applied Scientist, LLMs",
]
CITIES = ["Bengaluru", "Hyderabad", "Pune", "Gurugram", "Chennai", "Mumbai", "Remote (India)", "Noida"]
FIRST = ["Rhea", "Arjun", "Meera", "Daniel", "Priya", "Tomas", "Leela", "Vikram", "Sana", "Kenji", "Ananya", "Rohan",
         "Ines", "Kabir", "Nadia", "Oliver", "Tara", "Sameer", "Yuki", "Zara", "Aditya", "Lena", "Faisal", "Grace",
         "Ishaan", "Maren", "Neha", "Pablo", "Ritu", "Siddharth", "Elena", "Kiran"]
LAST = ["Kapoor", "Menon", "Shah", "Kim", "Iyer", "Novak", "Fernandes", "Desai", "Qureshi", "Tanaka", "Bose",
        "Joshi", "Moreau", "Malhotra", "Haddad", "Brennan", "Nambiar", "Verma", "Sato", "Ali", "Chatterjee", "Vogel",
        "Rahman", "Okafor", "Bhatt", "Lindqvist", "Pillai", "Ortega", "Saxena", "Rao", "Petrova", "Nair"]
WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday"]
DATES = ["Tuesday, 22 December", "Wednesday, 23 December", "Monday, 28 December", "Tuesday, 5 January",
         "Thursday, 7 January", "Friday, 8 January"]
TIMES = ["11:00 AM", "3:00 PM", "4:30 PM", "10:30 AM", "2:00 PM"]


def rng_for(*parts: object) -> random.Random:
    """A deterministic generator per case (the datasets never change between builds)."""
    digest = hashlib.sha256("|".join(str(p) for p in parts).encode("utf-8")).hexdigest()
    return random.Random(int(digest[:16], 16))


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


def domain_of(company: str) -> str:
    return slug(company).replace("-", "") + ".example"


def person(rng: random.Random) -> tuple[str, str]:
    """(full name, first name)."""
    first = rng.choice(FIRST)
    return f"{first} {rng.choice(LAST)}", first


def digits(rng: random.Random, n: int) -> str:
    return str(rng.randint(10 ** (n - 1), 10 ** n - 1))


def hexid(rng: random.Random, n: int) -> str:
    return "".join(rng.choice("0123456789abcdef") for _ in range(n))


def token(rng: random.Random, n: int = 10) -> str:
    return "".join(rng.choice("abcdefghijkmnpqrstuvwxyz23456789") for _ in range(n))


__all__ = ["CITIES", "DATES", "FIRST", "LAST", "OTHER_COMPANIES", "OWNER_EMAIL", "OWNER_FIRST", "OWNER_FULL",
           "PIPELINE", "ROLES", "THREADED", "TIMES", "WEEKDAYS", "digits", "domain_of", "hexid", "person", "rng_for",
           "slug", "token"]
