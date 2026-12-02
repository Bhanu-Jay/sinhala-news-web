"""
Re-evaluate all five category classifiers on ONE shared test split so the
numbers in the report are directly comparable.

Shared split: 80/20, stratified on label, random_state=42 -- identical to
train_xgboost.py and train_sinbert.py, so the saved XGBoost and fine-tuned
SinBERT models have never seen these test rows.

Metrics: accuracy + weighted precision / recall / F1 (zero_division=0).
Results are appended to evaluations/results/<model>.json and a combined
table is printed / written to evaluations/results/summary.csv.

Run from the repo root:
    python evaluations/evaluate_all.py --models rf xgb sinbert_ft      # fast (~10 min CPU)
    python evaluations/evaluate_all.py --models lstm                   # needs tensorflow
    python evaluations/evaluate_all.py --models sinbert_small          # retrains 10 epochs (slow on CPU)
    python evaluations/evaluate_all.py --summary                       # just print the table
"""
import argparse
import json
import pickle
import sys
import time
from pathlib import Path

if any(m.startswith("sinbert") for m in sys.argv):
    # On Windows torch must load its DLLs before sklearn/xgboost pull in
    # their OpenMP runtime, otherwise c10.dll fails with WinError 1114.
    import torch  # noqa: F401

import numpy as np
import pandas as pd
from sklearn.metrics import accuracy_score, precision_recall_fscore_support
from sklearn.model_selection import train_test_split

REPO_ROOT = Path(__file__).resolve().parent.parent
DATASET_PATH = REPO_ROOT / "evaluations" / "dataset" / "upgraded-sinhala-news-categories.csv"
RESULTS_DIR = REPO_ROOT / "evaluations" / "results"
MODELS_DIR = REPO_ROOT / "temp" / "models"

DISPLAY_NAMES = {
    "rf": "Random Forest (TF-IDF, 5,000 features)",
    "lstm": "LSTM (Keras)",
    "xgb": "XGBoost (TF-IDF, 5,000 features)",
    "sinbert_small": "SinBERT-small (nlpc-uom/SinBERT-small, 10 epochs)",
    "sinbert_ft": "SinBERT fine-tuned (sinbert-1810-categories-finetuned, 3 epochs)",
}
SEED = 42


def load_split():
    df = pd.read_csv(DATASET_PATH)
    df["comments"] = df["comments"].astype(str)
    X_train, X_test, y_train, y_test = train_test_split(
        df["comments"], df["labels"], test_size=0.2, random_state=SEED, stratify=df["labels"]
    )
    return X_train, X_test, y_train.to_numpy(), y_test.to_numpy()


def score(key, y_true, y_pred, seconds):
    p, r, f1, _ = precision_recall_fscore_support(y_true, y_pred, average="weighted", zero_division=0)
    res = {
        "model": DISPLAY_NAMES[key],
        "accuracy": round(100 * accuracy_score(y_true, y_pred), 2),
        "precision": round(100 * p, 2),
        "recall": round(100 * r, 2),
        "f1": round(100 * f1, 2),
        "n_test": int(len(y_true)),
        "seconds": round(seconds, 1),
    }
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    (RESULTS_DIR / f"{key}.json").write_text(json.dumps(res, indent=2), encoding="utf-8")
    print(f"[{key}] {res}", flush=True)
    return res


# ---------------------------------------------------------------- models

def eval_rf(X_train, X_test, y_train, y_test):
    from sklearn.ensemble import RandomForestClassifier
    from sklearn.feature_extraction.text import TfidfVectorizer

    vec = TfidfVectorizer(max_features=5000)
    clf = RandomForestClassifier(n_estimators=100, random_state=SEED, n_jobs=-1)
    clf.fit(vec.fit_transform(X_train), y_train)
    return clf.predict(vec.transform(X_test))


def eval_xgb(X_train, X_test, y_train, y_test):
    # Saved artifacts were trained by train_xgboost.py on this exact split.
    import xgboost as xgb

    with open(MODELS_DIR / "xgboost" / "tfidf_vectorizer.pkl", "rb") as f:
        vec = pickle.load(f)
    clf = xgb.XGBClassifier()
    clf.load_model(str(MODELS_DIR / "xgboost" / "xgbclassifier.json"))
    return clf.predict(vec.transform(X_test))


def eval_lstm(X_train, X_test, y_train, y_test):
    # Same architecture / hyperparameters as eval_lstm.ipynb.
    import tensorflow as tf
    from tensorflow.keras.callbacks import EarlyStopping
    from tensorflow.keras.layers import LSTM, Dense, Dropout, Embedding, Input
    from tensorflow.keras.models import Sequential
    from tensorflow.keras.preprocessing.sequence import pad_sequences
    from tensorflow.keras.preprocessing.text import Tokenizer

    tf.random.set_seed(SEED)
    np.random.seed(SEED)
    max_words, max_len = 10000, 200
    tok = Tokenizer(num_words=max_words)
    tok.fit_on_texts(X_train)
    Xtr = pad_sequences(tok.texts_to_sequences(X_train), maxlen=max_len)
    Xte = pad_sequences(tok.texts_to_sequences(X_test), maxlen=max_len)

    model = Sequential([
        Input(shape=(max_len,)),
        Embedding(max_words, 100),
        LSTM(128),
        Dense(32, activation="relu"),
        Dropout(0.6),
        Dense(14, activation="softmax"),
    ])
    model.compile(optimizer="adam", loss="sparse_categorical_crossentropy", metrics=["accuracy"])
    model.fit(
        Xtr, y_train, epochs=10, batch_size=32, validation_split=0.1, verbose=2,
        callbacks=[EarlyStopping(monitor="val_loss", patience=3, restore_best_weights=True)],
    )
    return model.predict(Xte, verbose=0).argmax(axis=1)


def _hf_predict(model_dir, texts, max_length, batch_size=32):
    import torch
    from transformers import AutoModelForSequenceClassification, AutoTokenizer

    tok = AutoTokenizer.from_pretrained(str(model_dir))
    model = AutoModelForSequenceClassification.from_pretrained(str(model_dir)).eval()
    preds = []
    texts = list(texts)
    with torch.no_grad():
        for i in range(0, len(texts), batch_size):
            enc = tok(texts[i:i + batch_size], truncation=True, max_length=max_length,
                      padding=True, return_tensors="pt")
            preds.extend(model(**enc).logits.argmax(-1).tolist())
            print(f"  predicted {min(i + batch_size, len(texts))}/{len(texts)}", end="\r", flush=True)
    print()
    return np.array(preds)


def eval_sinbert_ft(X_train, X_test, y_train, y_test):
    # Same preprocessing as train_sinbert.py / classifier.py (first 500 chars, 256 tokens).
    texts = X_test.str.slice(0, 500)
    return _hf_predict(MODELS_DIR / "sinbert-1810-categories-finetuned", texts, max_length=256)


def eval_sinbert_small(X_train, X_test, y_train, y_test):
    # Retrain nlpc-uom/SinBERT-small for 10 epochs on the shared train split.
    # Matches the notebook's stemming preprocessing. A 10% slice of the TRAIN
    # split is held out for model selection, so the test set stays unseen.
    import torch
    from sinling import SinhalaStemmer, SinhalaTokenizer
    from torch.utils.data import Dataset
    from transformers import (AutoModelForSequenceClassification, AutoTokenizer,
                              DataCollatorWithPadding, Trainer, TrainingArguments)

    torch.manual_seed(SEED)
    stok, stem = SinhalaTokenizer(), SinhalaStemmer()

    def prep(s):
        return " ".join(stem.stem(t)[0] for t in stok.tokenize(s))

    Xtr = [prep(s) for s in X_train]
    Xte = [prep(s) for s in X_test]
    Xtr, Xval, ytr, yval = train_test_split(Xtr, y_train, test_size=0.1, random_state=SEED, stratify=y_train)

    name = "nlpc-uom/SinBERT-small"
    tok = AutoTokenizer.from_pretrained(name)
    model = AutoModelForSequenceClassification.from_pretrained(name, num_labels=14)

    class DS(Dataset):
        def __init__(self, texts, labels):
            self.enc = tok(list(texts), truncation=True, max_length=256)
            self.labels = list(map(int, labels))

        def __len__(self):
            return len(self.labels)

        def __getitem__(self, i):
            item = {k: v[i] for k, v in self.enc.items()}
            item["labels"] = self.labels[i]
            return item

    def metrics(ev):
        logits, labels = ev
        return {"accuracy": accuracy_score(labels, logits.argmax(-1))}

    out = REPO_ROOT / "temp" / "sinbert_small_eval_checkpoints"
    trainer = Trainer(
        model=model,
        args=TrainingArguments(
            output_dir=str(out), num_train_epochs=10, per_device_train_batch_size=16,
            per_device_eval_batch_size=32, learning_rate=2e-5, weight_decay=0.01,
            eval_strategy="epoch", save_strategy="epoch", save_total_limit=1,
            load_best_model_at_end=True, metric_for_best_model="accuracy",
            logging_steps=50, report_to=[], seed=SEED,
        ),
        train_dataset=DS(Xtr, ytr), eval_dataset=DS(Xval, yval),
        data_collator=DataCollatorWithPadding(tok), compute_metrics=metrics,
    )
    trainer.train()
    return trainer.predict(DS(Xte, y_test)).predictions.argmax(-1)


EVALUATORS = {"rf": eval_rf, "lstm": eval_lstm, "xgb": eval_xgb,
              "sinbert_small": eval_sinbert_small, "sinbert_ft": eval_sinbert_ft}


def print_summary():
    rows = []
    for key in DISPLAY_NAMES:
        p = RESULTS_DIR / f"{key}.json"
        rows.append(json.loads(p.read_text(encoding="utf-8")) if p.exists()
                    else {"model": DISPLAY_NAMES[key]})
    df = pd.DataFrame(rows)[["model", "accuracy", "precision", "recall", "f1"]]
    df.columns = ["Model", "Accuracy (%)", "Precision (%)", "Recall (%)", "F1-score (%)"]
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    df.to_csv(RESULTS_DIR / "summary.csv", index=False)
    print(df.to_string(index=False))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--models", nargs="*", default=[], choices=list(EVALUATORS))
    ap.add_argument("--summary", action="store_true")
    args = ap.parse_args()

    split = load_split()
    print(f"train={len(split[0])} test={len(split[1])}", flush=True)
    for key in args.models:
        print(f"=== {DISPLAY_NAMES[key]}", flush=True)
        t0 = time.time()
        y_pred = EVALUATORS[key](*split)
        score(key, split[3], y_pred, time.time() - t0)
    print_summary()


if __name__ == "__main__":
    main()
