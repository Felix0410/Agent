"""冻结评分口径，保留失败和人工复核分母。"""

from math import ceil


def ratio(n, d):
    return n / d if d else None


def prf(tp, fp, fn):
    return {
        "tp": tp,
        "fp": fp,
        "fn": fn,
        "precision": ratio(tp, tp + fp),
        "recall": ratio(tp, tp + fn),
        "f1": ratio(2 * tp, 2 * tp + fp + fn),
    }


def match(gold, predicted, compatible):
    """用最大一对一匹配让重复项和额外项原样计错。"""
    assigned = {}

    def assign(position, visited):
        for index, expected in enumerate(gold):
            if index in visited or not compatible(expected, predicted[position]):
                continue
            visited.add(index)
            if index not in assigned or assign(assigned[index], visited):
                assigned[index] = position
                return True
        return False

    for index in range(len(predicted)):
        assign(index, set())
    return prf(len(assigned), len(predicted) - len(assigned), len(gold) - len(assigned))


def percentile(values, p):
    ordered = sorted(values)
    return ordered[ceil(len(ordered) * p) - 1] if ordered else None


def bounds(rows, size):
    passed = sum(row["status"] == "PASS" for row in rows)
    pending = sum(row["status"] == "NEEDS_REVIEW" for row in rows)
    return {
        "pass": passed,
        "pending": pending,
        "n": size,
        "lower": ratio(passed, size),
        "upper": ratio(passed + pending, size),
    }
