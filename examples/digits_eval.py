"""TrainKit-compatible evaluation: two fitted models on the public sklearn digits dataset."""
import argparse
import hashlib
import json
import sys
import time

import numpy as np
import sklearn
from sklearn.datasets import load_digits
from sklearn.ensemble import RandomForestClassifier
from sklearn.linear_model import LogisticRegression
from sklearn.model_selection import train_test_split
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

SEED = 42
MIN_ACCURACY = 0.90


def evaluate(config):
    X, y = load_digits(return_X_y=True)
    train, test = train_test_split(np.arange(len(y)), test_size=0.25,
                                  random_state=SEED, stratify=y)
    model = (make_pipeline(StandardScaler(), LogisticRegression(max_iter=2000, random_state=SEED))
             if config == 'logistic' else RandomForestClassifier(n_estimators=100, random_state=SEED, n_jobs=1))
    start = time.perf_counter()
    model.fit(X[train], y[train])
    fit_s = time.perf_counter() - start
    start = time.perf_counter()
    predictions = model.predict(X[test])
    predict_s = time.perf_counter() - start
    assert len(predictions) == len(test) and len(set(test)) == len(test)
    assert not set(train).intersection(test)
    for idx, pred in zip(test, predictions):
        yield {'id': f'digits-{idx:04d}', 'metric': 'accuracy', 'value': int(pred == y[idx]),
               'split': 'test', 'label': str(y[idx]), 'prediction': str(pred),
               'metadata': {'config': config}}
    print(json.dumps({'config': config, 'seed': SEED, 'train_count': len(train),
                      'test_count': len(test), 'dataset_sha256': hashlib.sha256(X.tobytes()+y.tobytes()).hexdigest(),
                      'split_sha256': hashlib.sha256(test.astype('<i8').tobytes()).hexdigest(),
                      'fit_seconds': fit_s, 'predict_seconds': predict_s,
                      'sklearn': sklearn.__version__, 'numpy': np.__version__,
                      'min_accuracy': MIN_ACCURACY, 'provider_api_calls': 0}), file=sys.stderr)

if __name__ == '__main__':
    p = argparse.ArgumentParser()
    p.add_argument('config', choices=['logistic', 'forest'])
    args = p.parse_args()
    for row in evaluate(args.config):
        print(json.dumps(row, sort_keys=True))
