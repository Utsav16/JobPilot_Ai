"""Tuning: measure each screening and verification stage against labelled data, then tune rules and weights.

There is no neural network in JobPilot: "training" means auditing the rule stages against hand labels and searching
their weights and thresholds under constraints. Modules:

- `datasets`: read-only access to a collected database, JSONL label files, stratified sampling and dev/test splits;
- `metrics`: confusion matrices, precision/recall/F1, NDCG@k, ROC AUC, bootstrap and Wilson intervals;
- `search`, `cv`: penalised random search + local refinement on the weight simplex; stratified (nested) k-fold;
- `screen`: eligibility / years-of-experience / job-family audits and the `Weights` + `min_score` tuner;
- `verify`: re-scoring cached verification signals, the constrained weight/threshold search, the capped real run;
- `report`: aggregate-only markdown (no posting text leaves `data/quality/`).

Entry point (offline): `python -I -m jobpilot.tuning <screen|verify> [--report]`. Method, data and results:
docs/TUNING.md. Proposals live in `screen.PROPOSED_MIN_SCORE` / `screen.PROPOSED_WEIGHTS` and `verify.PROPOSED`;
nothing here changes `config.py` or the verification constants.
"""
