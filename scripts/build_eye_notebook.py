"""Build notebooks/salus_eye_state.ipynb, embedding src/salus/sensors/eye_crop.py.

    .venv/bin/python scripts/build_eye_notebook.py

The notebook trains a small eye open/closed CNN on the MRL Eye Dataset on Kaggle (GPU T4) and
exports it to ONNX checked against OpenCV's own runtime (cv2.dnn), which the laptop already
has, so no extra package is needed there. Rebuild after any change to eye_crop.py.
"""

import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CROP = ROOT / "src/salus/sensors/eye_crop.py"
OUT = ROOT / "notebooks/salus_eye_state.ipynb"

INTRO = """# SALUS: eye open/closed model (Kaggle)

Replaces the webcam's crude eye proxy ("no eye found by a Haar cascade" = closed) with a small
CNN that judges each eye patch. Feeds the driver-unresponsive check and, later, blink length.

| Data | Size | Labels |
|---|---|---|
| [MRL Eye Dataset](https://mrl.cs.vsb.cz/eyedataset.html) (VSB Ostrava) | 84,898 infrared eye crops, 37 people, 3 sensors | open/closed, glasses, reflections, lighting, sensor (in each file name) |

**Run:** Accelerator **GPU T4**. Data: either attach a Kaggle copy that keeps the original file
names (`s0001_00001_0_0_0_0_0_01.png`), or set Internet **on** and the notebook downloads the
original zip (342 MB). Then Run all, about 15-25 minutes.
Outputs in `/kaggle/working/salus_eye/`: `eye_state.onnx`, `model_card.json`, `curves.png`.
Bring that folder back into `models/eye/` in the repository.

**Honesty rules:** people in the test set are never seen in training or in the threshold choice
(25 train / 5 validation / 7 test people); confidence intervals resample people; results are
broken down by glasses, reflections, lighting and sensor. The images are infrared crops from a
fixed setup, not a colour laptop webcam in a car: the model must be re-checked on the team's own
recordings before its numbers are claimed for SALUS.
"""

SETUP = '''import hashlib, json, re, sys, time, urllib.request, zipfile
from pathlib import Path
import numpy as np, cv2, torch, torch.nn as nn
import matplotlib.pyplot as plt
from sklearn.metrics import roc_auc_score, roc_curve, balanced_accuracy_score

SEED = 42
rng = np.random.default_rng(SEED); torch.manual_seed(SEED)
DEV = "cuda" if torch.cuda.is_available() else "cpu"
WORK = Path("/kaggle/working") if Path("/kaggle/working").exists() else Path("salus_work")
DATA, OUT = WORK / "data", WORK / "salus_eye"
DATA.mkdir(parents=True, exist_ok=True); OUT.mkdir(parents=True, exist_ok=True)
T0 = time.time(); print("device", DEV)'''

CROP_CELL = '''# Verbatim copy of src/salus/sensors/eye_crop.py (sha256 {sha}). Do not edit here.
SRC = {src!r}
Path("eye_crop.py").write_text(SRC)
sys.path.insert(0, ".")
import eye_crop as ec
CROP_SHA256 = hashlib.sha256(SRC.encode()).hexdigest()
assert CROP_SHA256 == "{sha}"'''

DATA_CELL = '''URL = "http://mrl.cs.vsb.cz/data/eyedataset/mrlEyes_2018_01.zip"
NAME = re.compile(r"^s(\\d{4})_(\\d+)_(\\d)_(\\d)_(\\d)_(\\d)_(\\d)_(\\d{2})\\.png$")

def find_images(root):
    """One path per file name: some Kaggle copies hold the dataset twice."""
    found = {}
    if root.exists():
        for p in root.rglob("s*_*.png"):
            if NAME.match(p.name):
                found.setdefault(p.name, p)
    return [found[k] for k in sorted(found)]

ARCHIVE = {"url": URL, "source": "attached"}
files = find_images(Path("/kaggle/input"))
if not files:
    zpath = DATA / "mrlEyes_2018_01.zip"
    if not zpath.exists():
        req = urllib.request.Request(URL, headers={"User-Agent": "salus-notebook"})
        with urllib.request.urlopen(req, timeout=600) as r, open(zpath, "wb") as f:
            while chunk := r.read(1 << 20):
                f.write(chunk)
    ARCHIVE = {"url": URL, "source": "downloaded", "bytes": zpath.stat().st_size,
               "sha256": hashlib.sha256(zpath.read_bytes()).hexdigest()}
    if not (DATA / "mrl").exists():
        with zipfile.ZipFile(zpath) as z:
            z.extractall(DATA / "mrl")
    files = find_images(DATA / "mrl")
assert files, "no MRL images found: attach a copy with the original file names, or turn Internet on"

# Fields in each file name: subject, image, gender, glasses, eye state, reflections, lighting, sensor.
meta = np.array([[int(v) for v in NAME.match(p.name).groups()] for p in files])
subject, open_, glasses, reflect, light, sensor = meta[:, 0], meta[:, 4], meta[:, 3], meta[:, 5], meta[:, 6], meta[:, 7]
print(len(files), "images,", len(np.unique(subject)), "people,", f"{open_.mean():.1%} open")'''

LOAD_CELL = '''# Keep a slightly larger copy (40 px) so training can zoom in and out around the 32 px input.
# Read with 16 threads (Kaggle's input disk is slow one file at a time); progress every 10,000.
from concurrent.futures import ThreadPoolExecutor
BIG = 40
def load_one(p):
    g = cv2.imread(str(p), cv2.IMREAD_GRAYSCALE)
    return np.zeros((BIG, BIG), np.uint8) if g is None else cv2.resize(g, (BIG, BIG), interpolation=cv2.INTER_AREA)
imgs = np.zeros((len(files), BIG, BIG), np.uint8)
t_load = time.time()
with ThreadPoolExecutor(16) as ex:
    for i, im in enumerate(ex.map(load_one, files, chunksize=256)):
        imgs[i] = im
        if (i + 1) % 10000 == 0:
            print(f"{i + 1}/{len(files)} images, {time.time() - t_load:.0f} s", flush=True)

people = np.unique(subject); rng.shuffle(people)
test_p, val_p, train_p = people[:7], people[7:12], people[12:]
split = np.where(np.isin(subject, test_p), "test", np.where(np.isin(subject, val_p), "val", "train"))
for s in ("train", "val", "test"):
    print(s, int((split == s).sum()), "images", f"{open_[split == s].mean():.1%} open")'''

MODEL_CELL = '''def to_input(big, train):
    """40 px uint8 image -> standardised 32 px patch via ec.prepare (same code as runtime)."""
    img = big
    if train:
        pad = int(rng.integers(0, 9))  # zoom out: the runtime crop is looser than MRL's
        if pad:
            img = cv2.copyMakeBorder(img, pad, pad, pad, pad, cv2.BORDER_REFLECT)
        side = int(rng.integers(int(0.8 * img.shape[0]), img.shape[0] + 1))
        x, y = rng.integers(0, img.shape[0] - side + 1, 2)
        img = img[y:y + side, x:x + side].astype(np.float32)
        img = np.clip(img * rng.uniform(0.6, 1.4) + rng.uniform(-30, 30), 0, 255)
        if rng.random() < 0.3:
            img = cv2.GaussianBlur(img, (3, 3), 0)
        if rng.random() < 0.5:
            img = img[:, ::-1]
        img = img + rng.normal(0, 4, img.shape)
    out = ec.prepare(np.ascontiguousarray(img, dtype=np.float32))
    return np.zeros((ec.PATCH, ec.PATCH), np.float32) if out is None else out

class EyeNet(nn.Module):
    def __init__(self):
        super().__init__()
        def block(i, o):
            return nn.Sequential(nn.Conv2d(i, o, 3, padding=1), nn.BatchNorm2d(o), nn.ReLU(), nn.MaxPool2d(2))
        self.features = nn.Sequential(block(1, 16), block(16, 32), block(32, 64),
                                      nn.Conv2d(64, 64, 3, padding=1), nn.ReLU(), nn.AdaptiveAvgPool2d(1))
        self.head = nn.Linear(64, 1)
    def forward(self, x):
        return self.head(torch.flatten(self.features(x), 1))  # logit of "open"

def batches(idx, train, size=256):
    for s in range(0, len(idx), size):
        b = idx[s:s + size]
        x = np.stack([to_input(imgs[i], train) for i in b])[:, None]
        yield torch.from_numpy(x).to(DEV), torch.from_numpy(open_[b].astype(np.float32)).to(DEV)

def predict(model, idx):
    model.eval(); out = []
    with torch.no_grad():
        for x, _ in batches(idx, False, 1024):
            out.append(torch.sigmoid(model(x)).squeeze(1).cpu().numpy())
    return np.concatenate(out)'''

TRAIN_CELL = '''tr, va, te = (np.flatnonzero(split == s) for s in ("train", "val", "test"))
model = EyeNet().to(DEV)
opt = torch.optim.AdamW(model.parameters(), lr=2e-3, weight_decay=1e-4)
EPOCHS = 12
sched = torch.optim.lr_scheduler.OneCycleLR(opt, 2e-3, total_steps=EPOCHS * (len(tr) // 256 + 1))
pos = open_[tr].mean()
loss_fn = nn.BCEWithLogitsLoss(pos_weight=torch.tensor((1 - pos) / pos, device=DEV))
best, history = (0.0, None), []
for epoch in range(EPOCHS):
    model.train(); rng.shuffle(tr)
    for x, y in batches(tr, True):
        opt.zero_grad(); loss = loss_fn(model(x).squeeze(1), y); loss.backward(); opt.step(); sched.step()
    auc = roc_auc_score(open_[va], predict(model, va))
    history.append(auc); print(f"epoch {epoch + 1}: validation AUC {auc:.4f}")
    if auc > best[0]:
        best = (auc, {k: v.detach().clone() for k, v in model.state_dict().items()})
model.load_state_dict(best[1])
pv = predict(model, va)
fpr, tpr, thr = roc_curve(open_[va], pv)
THRESH = float(thr[np.argmax(tpr - fpr)])  # chosen on validation people only
print("threshold", THRESH)'''

EVAL_CELL = '''pt = predict(model, te)
y = open_[te]; g = subject[te]

def boot(y, p, g, n=1000):
    ids = np.unique(g); where = {k: np.flatnonzero(g == k) for k in ids}; out = []
    for _ in range(n):
        pick = np.concatenate([where[k] for k in rng.choice(ids, len(ids))])
        if len(np.unique(y[pick])) == 2:
            out.append(roc_auc_score(y[pick], p[pick]))
    return [float(np.percentile(out, 2.5)), float(np.percentile(out, 97.5))]

def summary(mask):
    yy, pp = y[mask], pt[mask]
    r = {"images": int(mask.sum())}
    if len(np.unique(yy)) == 2:
        pred = pp >= THRESH
        r.update(auc=float(roc_auc_score(yy, pp)), balanced_accuracy=float(balanced_accuracy_score(yy, pred)),
                 closed_detected=float((~pred[yy == 0]).mean()), open_detected=float(pred[yy == 1].mean()))
    return r

test = {"people": int(len(np.unique(g))), **summary(np.ones(len(y), bool)), "auc_ci95_people": boot(y, pt, g)}
by = {}
for name, field, labels in (("glasses", glasses, {0: "no", 1: "yes"}), ("reflections", reflect, {0: "none", 1: "small", 2: "big"}),
                            ("lighting", light, {0: "bad", 1: "good"}), ("sensor", sensor, {1: "RealSense", 2: "IDS", 3: "Aptina"})):
    by[name] = {labels.get(k, str(k)): summary(field[te] == k) for k in np.unique(field[te])}
print(json.dumps(test, indent=1)); print(json.dumps(by, indent=1))'''

EXPORT_CELL = '''model.eval().cpu()
dummy = torch.zeros(1, 1, ec.PATCH, ec.PATCH)
onnx_path = OUT / "eye_state.onnx"
kw = dict(input_names=["patch"], output_names=["logit_open"], opset_version=12)
try:
    torch.onnx.export(model, dummy, onnx_path, dynamo=False, **kw)  # classic exporter: plain graph for OpenCV
except TypeError:  # older torch without the dynamo switch
    torch.onnx.export(model, dummy, onnx_path, **kw)

# The laptop runs the model with OpenCV, so check OpenCV gives the same answers as PyTorch.
net = cv2.dnn.readNetFromONNX(str(onnx_path))
sample = te[:256]
x = np.stack([to_input(imgs[i], False) for i in sample])[:, None]
with torch.no_grad():
    ref = model(torch.from_numpy(x)).squeeze(1).numpy()
got = []
for xi in x:
    net.setInput(xi[None]); got.append(float(net.forward().reshape(-1)[0]))
max_diff = float(np.max(np.abs(np.array(got) - ref)))
t1 = time.perf_counter()
for _ in range(200):
    net.setInput(x[:1]); net.forward()
cpu_ms = (time.perf_counter() - t1) / 200 * 1000
print(f"OpenCV vs PyTorch max logit difference {max_diff:.2e}; {cpu_ms:.2f} ms per eye on CPU")
assert max_diff < 1e-3

fig, ax = plt.subplots(1, 2, figsize=(10, 4))
f, t, _ = roc_curve(y, pt); ax[0].plot(f, t); ax[0].plot([0, 1], [0, 1], ls=":")
ax[0].set(title=f"Eye open vs closed, 7 unseen people, AUC {test['auc']:.3f}", xlabel="false positive rate", ylabel="true positive rate")
ax[1].plot(range(1, len(history) + 1), history, marker="o"); ax[1].set(title="Validation AUC per epoch", xlabel="epoch")
fig.tight_layout(); fig.savefig(OUT / "curves.png", dpi=120)

import sklearn
card = {"created": time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime()), "seed": SEED,
        "runtime_s": round(time.time() - T0), "data": ARCHIVE, "input": {"shape": [1, 1, ec.PATCH, ec.PATCH],
        "preprocessing": "eye_crop.prepare: grey, resize, standardise", "output": "logit of eye open"},
        "eye_crop_sha256": CROP_SHA256, "threshold_open": THRESH,
        "onnx_sha256": hashlib.sha256(onnx_path.read_bytes()).hexdigest(),
        "split_people": {"train": sorted(map(int, train_p)), "val": sorted(map(int, val_p)), "test": sorted(map(int, test_p))},
        "validation_auc_per_epoch": history, "test": test, "test_by_condition": by,
        "opencv_check": {"max_logit_diff": max_diff, "cpu_ms_per_eye": cpu_ms, "opencv": cv2.__version__},
        "versions": {"python": sys.version.split()[0], "torch": torch.__version__, "numpy": np.__version__,
                     "sklearn": sklearn.__version__},
        "limitations": ["Infrared eye crops from a lab setup, not a colour webcam in a car.",
                        "37 people, 4 women: check on the team's own recordings before claiming numbers.",
                        "One frame at a time: SALUS still needs eyes closed for several seconds before it counts.",
                        "Not a medical device; the eye state alone can never request a stop."]}
(OUT / "model_card.json").write_text(json.dumps(card, indent=1))
print(sorted(p.name for p in OUT.iterdir()))'''


def _cell(kind: str, src: str) -> dict:
    cell = {"cell_type": kind, "metadata": {}, "source": src.splitlines(keepends=True)}
    if kind == "code":
        cell.update(execution_count=None, outputs=[])
    return cell


def build() -> dict:
    src = CROP.read_text()
    sha = hashlib.sha256(src.encode()).hexdigest()
    cells = [
        _cell("markdown", INTRO),
        _cell("code", SETUP),
        _cell("code", CROP_CELL.format(src=src, sha=sha)),
        _cell("code", DATA_CELL),
        _cell("code", LOAD_CELL),
        _cell("code", MODEL_CELL),
        _cell("markdown", "## Train (validation people choose the epoch and the threshold)"),
        _cell("code", TRAIN_CELL),
        _cell("markdown", "## Test on 7 people never seen"),
        _cell("code", EVAL_CELL),
        _cell("markdown", "## Export to ONNX and check it in OpenCV"),
        _cell("code", EXPORT_CELL),
    ]
    meta = {"kernelspec": {"display_name": "Python 3", "language": "python", "name": "python3"},
            "language_info": {"name": "python"}, "accelerator": "GPU"}
    return {"cells": cells, "metadata": meta, "nbformat": 4, "nbformat_minor": 5}


if __name__ == "__main__":
    OUT.write_text(json.dumps(build(), indent=1) + "\n")
    print("wrote", OUT.relative_to(ROOT))
