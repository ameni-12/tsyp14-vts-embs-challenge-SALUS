"""Build notebooks/salus_ppg_quality_rhythm.ipynb, embedding src/salus/sensors/ppg_features.py.

    .venv/bin/python scripts/build_ppg_notebook.py

The notebook trains two small models on Kaggle (Internet on, CPU is enough):
  1. pulse signal quality, BUT PPG (smartphone camera, 30 Hz)
  2. irregular rhythm (atrial fibrillation vs not), MIMIC PERform AF (ICU finger clip, 125 Hz)
Both are logistic regressions on the shared feature list, exported as JSON so the laptop needs
no extra runtime. Rebuild after any change to ppg_features.py.
"""

import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FEATURES = ROOT / "src/salus/sensors/ppg_features.py"
OUT = ROOT / "notebooks/salus_ppg_quality_rhythm.ipynb"

INTRO = """# SALUS: pulse quality and irregular-rhythm models (Kaggle)

Trains the two pulse models SALUS uses on its real sensors (phone camera, MAX30102 board).

| Model | Data | Licence | Labels |
|---|---|---|---|
| Signal quality | [BUT PPG 2.0.0](https://doi.org/10.13026/tn53-8153), 3,888 smartphone recordings, 50 people, 30 Hz | CC BY 4.0 | good/poor for heart-rate estimation (3-5 annotators) |
| Irregular rhythm | [MIMIC PERform AF](https://doi.org/10.5281/zenodo.6950488), 35 ICU patients, 125 Hz | ODbL | AF (19) vs non-AF (16), per patient |

**Run:** CPU is enough. Data: attach the three archives (see the repository instructions) or set Internet **on** (phone-verified account), then Run all.
Either attach the datasets with "Add Input" (no internet needed) or turn Internet on and it downloads about 140 MB. Outputs land in `/kaggle/working/salus_ppg/`: two JSON models, `model_card.json`, plots.
Bring that folder back into `models/ppg/` in the repository.

**Honesty rules followed here:** every split is by person, never by window; test people are never
seen during training or threshold choice; confidence intervals come from resampling people.
The rhythm labels are per patient (a window from an AF patient may be in sinus rhythm), the
patients are in intensive care, not drivers, and nobody here is driving. Neither model can stop the
car: SALUS uses quality to ignore bad windows and the rhythm score as one piece of cardiac evidence.
"""

SETUP = '''import hashlib, io, json, os, sys, time, zipfile, urllib.request
from pathlib import Path
!pip -q install wfdb==4.1.2
import numpy as np, pandas as pd, wfdb
import matplotlib.pyplot as plt
from sklearn.linear_model import LogisticRegression
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.preprocessing import StandardScaler
from sklearn.pipeline import make_pipeline
from sklearn.model_selection import GroupKFold, GroupShuffleSplit, LeaveOneGroupOut
from sklearn.metrics import roc_auc_score, roc_curve, balanced_accuracy_score

SEED = 42
rng = np.random.default_rng(SEED)
WORK = Path("/kaggle/working") if Path("/kaggle/working").exists() else Path("salus_work")
DATA, OUT = WORK / "data", WORK / "salus_ppg"
DATA.mkdir(parents=True, exist_ok=True); OUT.mkdir(parents=True, exist_ok=True)
T0 = time.time()'''

FEATURES_CELL = '''# Verbatim copy of src/salus/sensors/ppg_features.py (sha256 {sha}). Do not edit here.
SRC = {src!r}
Path("ppg_features.py").write_text(SRC)
sys.path.insert(0, ".")
import ppg_features as pf
FEATURES_SHA256 = hashlib.sha256(SRC.encode()).hexdigest()
assert FEATURES_SHA256 == "{sha}"
print(len(pf.FEATURE_NAMES), "features")'''

DOWNLOAD = '''SOURCES = {
    "butppg": "https://physionet-open.s3.amazonaws.com/butppg/butppg-2.0.0.zip",
    "af": "https://zenodo.org/api/records/6950488/files/mimic_perform_af_wfdb.zip/content",
    "non_af": "https://zenodo.org/api/records/6950488/files/mimic_perform_non_af_wfdb.zip/content",
}
ARCHIVES = {}
INPUT = Path("/kaggle/input")  # datasets attached with "Add Input" are used first: no internet needed
PREFIX = {"butppg": ("butppg", "brno"), "af": ("mimic_perform_af",), "non_af": ("mimic_perform_non_af",)}

def attached(name):
    """Folder (or zip) of this dataset under /kaggle/input, or None."""
    if not INPUT.exists():
        return None
    if name == "butppg":
        hit = next(INPUT.rglob("quality-hr-ann.csv"), None)
        if hit is not None:
            return hit.parent
    for p in sorted(INPUT.rglob("*")):
        n = p.name.lower()
        if n.startswith(PREFIX[name]) and (p.is_dir() or n.endswith(".zip")):
            return p
    return None

def fetch(name, url):
    found = attached(name)
    if found is not None and found.is_dir():
        ARCHIVES[name] = {"url": url, "attached": str(found)}
        return found
    dest = found if found is not None else DATA / f"{name}.zip"
    if not dest.exists():
        req = urllib.request.Request(url, headers={"User-Agent": "salus-notebook"})
        with urllib.request.urlopen(req, timeout=300) as r, open(dest, "wb") as f:
            while chunk := r.read(1 << 20):
                f.write(chunk)
    ARCHIVES[name] = {"url": url, "bytes": dest.stat().st_size,
                      "sha256": hashlib.sha256(dest.read_bytes()).hexdigest()}
    target = DATA / name
    if not target.exists():
        with zipfile.ZipFile(dest) as z:
            z.extractall(target)
    return target

roots = {k: fetch(k, u) for k, u in SOURCES.items()}
print(json.dumps(ARCHIVES, indent=1))'''

BUT_LOAD = '''# BUT PPG: one WFDB record per 10 s signal; the header stores 300 one-sample channels, so flatten.
but_root = next(roots["butppg"].rglob("quality-hr-ann.csv")).parent
ann = pd.read_csv(but_root / "quality-hr-ann.csv", header=None, encoding="utf-8-sig").iloc[:, :3]
ann.columns = ["id", "quality", "hr_ref"]
ann = ann[pd.to_numeric(ann.id, errors="coerce").notna()].apply(pd.to_numeric)  # drop a header row if any
info = pd.read_csv(but_root / "subject-info.csv", encoding="utf-8-sig")
info = info.rename(columns={info.columns[0]: "id"})

rows, skipped = [], 0
for rec_id, quality, hr_ref in ann[["id", "quality", "hr_ref"]].itertuples(index=False):
    rec_id = str(int(rec_id))
    try:
        rec = wfdb.rdrecord(str(but_root / rec_id / f"{rec_id}_PPG"))
    except Exception:
        skipped += 1; continue
    x = rec.p_signal.reshape(-1) if rec.sig_len == 1 else rec.p_signal[:, 0]
    fs = rec.fs if rec.sig_len > 1 else len(x) / 10.0  # 300 values over 10 s
    v = pf.extract(x, fs)  # BUT signals are already inverted (pulse up)
    if v is None:
        skipped += 1; continue
    rows.append((rec_id, rec_id[:3], int(quality), float(hr_ref), *v))
but = pd.DataFrame(rows, columns=["id", "subject", "quality", "hr_ref", *pf.FEATURE_NAMES])
but = but.merge(info[["id", "Ear/finger", "Motion"]].astype({"id": str}), on="id", how="left")
print(len(but), "records,", skipped, "skipped,", but.subject.nunique(), "people,",
      f"{but.quality.mean():.1%} good")'''

HELPERS = '''FEAT = list(pf.FEATURE_NAMES)

def lr():
    return make_pipeline(StandardScaler(), LogisticRegression(C=0.5, max_iter=2000,
                                                              class_weight="balanced"))

def gbm():
    return HistGradientBoostingClassifier(max_depth=3, learning_rate=0.05, max_iter=300,
                                          random_state=SEED)

def cv_scores(make, X, y, groups, splitter):
    p = np.zeros(len(y))
    for tr, te in splitter.split(X, y, groups):
        p[te] = make().fit(X[tr], y[tr]).predict_proba(X[te])[:, 1]
    return p

def people_bootstrap(y, p, groups, n=1000):
    """95 % CI of the AUC, resampling people (not windows)."""
    people = np.unique(groups); idx = {g: np.flatnonzero(groups == g) for g in people}
    aucs = []
    for _ in range(n):
        pick = np.concatenate([idx[g] for g in rng.choice(people, len(people))])
        if len(np.unique(y[pick])) == 2:
            aucs.append(roc_auc_score(y[pick], p[pick]))
    return [float(np.percentile(aucs, 2.5)), float(np.percentile(aucs, 97.5))]

def threshold_for_specificity(y, p, spec):
    fpr, tpr, thr = roc_curve(y, p)
    ok = np.flatnonzero(fpr <= 1 - spec)
    return float(thr[ok[np.argmax(tpr[ok])]])

def rates(y, p, t):
    pred = p >= t
    return {"sensitivity": float(pred[y == 1].mean()), "specificity": float((~pred[y == 0]).mean()),
            "balanced_accuracy": float(balanced_accuracy_score(y, pred))}

def export(pipe, threshold, extra):
    sc, m = pipe.named_steps["standardscaler"], pipe.named_steps["logisticregression"]
    return {"features": FEAT, "mean": sc.mean_.tolist(), "scale": sc.scale_.tolist(),
            "coef": m.coef_[0].tolist(), "intercept": float(m.intercept_[0]),
            "threshold": threshold, "features_sha256": FEATURES_SHA256, **extra}'''

QUALITY = '''# Quality: hold out 20 % of people for the final test, choose everything else on the rest.
Xq, yq, gq = but[FEAT].to_numpy(), but.quality.to_numpy(), but.subject.to_numpy()
tr, te = next(GroupShuffleSplit(n_splits=1, test_size=0.2, random_state=SEED).split(Xq, yq, gq))
cv = GroupKFold(n_splits=5)
p_lr = cv_scores(lr, Xq[tr], yq[tr], gq[tr], cv)
p_gb = cv_scores(gbm, Xq[tr], yq[tr], gq[tr], cv)
print(f"CV AUC  logistic {roc_auc_score(yq[tr], p_lr):.3f}   boosting {roc_auc_score(yq[tr], p_gb):.3f}")

# A poor window wrongly called good is the costly error: keep it under 10 % on CV.
fpr, tpr, thr = roc_curve(yq[tr], p_lr)
t_q = float(thr[np.flatnonzero(fpr <= 0.10)[-1]])
q_model = lr().fit(Xq[tr], yq[tr])
pq = q_model.predict_proba(Xq[te])[:, 1]
q_test = {"people": int(len(np.unique(gq[te]))), "records": int(len(te)),
          "auc": float(roc_auc_score(yq[te], pq)), "auc_ci95_people": people_bootstrap(yq[te], pq, gq[te]),
          **rates(yq[te], pq, t_q),
          "gbm_cv_auc": float(roc_auc_score(yq[tr], p_gb)), "lr_cv_auc": float(roc_auc_score(yq[tr], p_lr))}
good = but.iloc[te][(yq[te] == 1)]
q_test["hr_mae_bpm_good_records"] = float(np.mean(np.abs(good.hr_spectral_bpm - good.hr_ref)))
print(json.dumps(q_test, indent=1))
# Final model: all people, same threshold.
q_final = export(lr().fit(Xq, yq), t_q, {"task": "ppg_quality", "positive": "good",
                                         "trained_on": "BUT PPG 2.0.0, all 50 people"})'''

AF_LOAD = '''# MIMIC PERform AF: 20 min per patient at 125 Hz. Find the pulse channel by name.
def pulse_channel(rec):
    for i, n in enumerate(rec.sig_name):
        if any(k in n.upper() for k in ("PLETH", "PPG")):
            return rec.p_signal[:, i]
    return None

rows, channels = [], set()
for label, key in ((1, "af"), (0, "non_af")):
    for hea in sorted(roots[key].rglob("*.hea")):
        rec = wfdb.rdrecord(str(hea.with_suffix("")))
        channels.update(rec.sig_name)
        x = pulse_channel(rec)
        if x is None:
            continue
        for t, w in pf.windows(np.nan_to_num(x, nan=np.nanmean(x)), rec.fs):
            v = pf.extract(w, rec.fs)
            if v is not None:
                rows.append((f"{key}:{hea.stem}", label, t, *v))
af = pd.DataFrame(rows, columns=["subject", "af", "t", *FEAT])
af["p_good"] = q_model.predict_proba(af[FEAT].to_numpy())[:, 1]
kept = af[af.p_good >= t_q].copy()
print("channels seen:", sorted(channels))
print(len(af), "windows from", af.subject.nunique(), "patients;", len(kept),
      f"kept by the quality model ({len(kept) / len(af):.0%})")'''

RHYTHM = '''# Rhythm: leave one patient out. Window score, then patient score = median of its windows.
Xa, ya, ga = kept[FEAT].to_numpy(), kept.af.to_numpy(), kept.subject.to_numpy()
pa = cv_scores(lr, Xa, ya, ga, LeaveOneGroupOut())
pa_gb = cv_scores(gbm, Xa, ya, ga, LeaveOneGroupOut())
per = pd.DataFrame({"g": ga, "y": ya, "p": pa}).groupby("g").agg(y=("y", "first"), p=("p", "median"))
t_a = threshold_for_specificity(ya, pa, 0.90)
a_test = {"patients": int(len(per)), "windows": int(len(ya)),
          "window_auc": float(roc_auc_score(ya, pa)), "window_auc_ci95_people": people_bootstrap(ya, pa, ga),
          "window_auc_gbm": float(roc_auc_score(ya, pa_gb)),
          "window_threshold_spec90": t_a, **{f"window_{k}": v for k, v in rates(ya, pa, t_a).items()},
          "patient_auc": float(roc_auc_score(per.y, per.p)),
          "patient_accuracy_at_0.5": float(((per.p >= 0.5) == per.y).mean())}
print(json.dumps(a_test, indent=1))
a_final = export(lr().fit(Xa, ya), t_a, {"task": "ppg_irregular_rhythm", "positive": "atrial fibrillation",
                                       "trained_on": "MIMIC PERform AF, 35 ICU patients, quality-filtered windows"})'''

SAVE = '''fig, ax = plt.subplots(1, 2, figsize=(10, 4))
for a, (y, p, title) in zip(ax, ((yq[te], pq, "Quality (held-out people)"), (ya, pa, "Rhythm (leave-one-patient-out)"))):
    f, t, _ = roc_curve(y, p); a.plot(f, t); a.plot([0, 1], [0, 1], ls=":")
    a.set(title=f"{title}, AUC {roc_auc_score(y, p):.2f}", xlabel="false positive rate", ylabel="true positive rate")
fig.tight_layout(); fig.savefig(OUT / "roc.png", dpi=120)

coef = pd.DataFrame({"quality": q_final["coef"], "rhythm": a_final["coef"]}, index=FEAT)
print(coef.round(2))
(OUT / "ppg_quality_lr.json").write_text(json.dumps(q_final, indent=1))
(OUT / "ppg_rhythm_lr.json").write_text(json.dumps(a_final, indent=1))
import sklearn, scipy
card = {"created": time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime()), "seed": SEED,
        "runtime_s": round(time.time() - T0), "archives": ARCHIVES, "features": FEAT,
        "features_sha256": FEATURES_SHA256, "quality_test": q_test, "rhythm_cv": a_test,
        "versions": {"python": sys.version.split()[0], "numpy": np.__version__, "scipy": scipy.__version__,
                     "sklearn": sklearn.__version__, "wfdb": wfdb.__version__},
        "limitations": ["Rhythm labels are per patient, not per window.",
                        "ICU finger-clip and smartphone recordings, not drivers in a moving car.",
                        "Small cohorts (50 and 35 people): wide confidence intervals.",
                        "Not a medical device; neither model can request a stop on its own."]}
(OUT / "model_card.json").write_text(json.dumps(card, indent=1))
print(sorted(p.name for p in OUT.iterdir()))'''


def _cell(kind: str, src: str) -> dict:
    cell = {"cell_type": kind, "metadata": {}, "source": src.splitlines(keepends=True)}
    if kind == "code":
        cell.update(execution_count=None, outputs=[])
    return cell


def build() -> dict:
    src = FEATURES.read_text()
    sha = hashlib.sha256(src.encode()).hexdigest()
    cells = [
        _cell("markdown", INTRO),
        _cell("code", SETUP),
        _cell("code", FEATURES_CELL.format(src=src, sha=sha)),
        _cell("code", DOWNLOAD),
        _cell("code", BUT_LOAD),
        _cell("code", HELPERS),
        _cell("markdown", "## 1. Signal quality (BUT PPG)"),
        _cell("code", QUALITY),
        _cell("markdown", "## 2. Irregular rhythm (MIMIC PERform AF)"),
        _cell("code", AF_LOAD),
        _cell("code", RHYTHM),
        _cell("markdown", "## 3. Export"),
        _cell("code", SAVE),
    ]
    meta = {"kernelspec": {"display_name": "Python 3", "language": "python", "name": "python3"},
            "language_info": {"name": "python"}}
    return {"cells": cells, "metadata": meta, "nbformat": 4, "nbformat_minor": 5}


if __name__ == "__main__":
    OUT.write_text(json.dumps(build(), indent=1) + "\n")
    print("wrote", OUT.relative_to(ROOT))
