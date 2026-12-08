"""Tiny reproducible nearest-centroid classifier; real measured held-out predictions."""
import argparse
import json

TRAIN = [(0, 0, "A"), (2, 0, "A"), (0, 4, "B"), (2, 4, "B")]
TEST = [(0, 1, "A"), (2, 1, "A"), (1, 0, "A"),
        (0, 3, "B"), (2, 3, "B"), (1, 4, "B")]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--features", type=int, choices=(1, 2), required=True)
    n = parser.parse_args().features
    centres = {}
    for label in ("A", "B"):
        points = [row[:n] for row in TRAIN if row[2] == label]
        centres[label] = [sum(p[i] for p in points) / len(points) for i in range(n)]
    for index, row in enumerate(TEST):
        prediction = min(centres, key=lambda label: sum(
            (row[i] - centres[label][i]) ** 2 for i in range(n)))
        print(json.dumps(dict(id="heldout-%02d" % index, metric="accuracy",
                              value=int(prediction == row[2]), split="test",
                              label=row[2], prediction=prediction,
                              metadata={"features": n})))


if __name__ == "__main__":
    main()
