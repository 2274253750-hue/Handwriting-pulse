"""Five-way classification, rejection calibration and paired evaluation."""

import math
import random
from collections import defaultdict

from .data import LABELS

UNKNOWN = 'unknown'
KNOWN = tuple(label for label in LABELS if label != UNKNOWN)
INDEX = {label: index for index, label in enumerate(LABELS)}


def validated_scores(scores):
    if set(scores) != set(LABELS):
        raise ValueError('prediction must include exactly the five label scores')
    numeric = {label: float(scores[label]) for label in LABELS}
    if any(not math.isfinite(x) or x < 0 or x > 1 for x in numeric.values()):
        raise ValueError('prediction scores must be finite probabilities')
    if not math.isclose(sum(numeric.values()), 1, abs_tol=1e-5):
        raise ValueError('five-way probabilities must sum to one')
    return numeric


def decisions(scores, threshold=None):
    if threshold is not None and not 0 <= threshold <= 1:
        raise ValueError('confidence threshold must be between zero and one')
    labels = []
    for score in scores:
        score = validated_scores(score)
        label = max(LABELS, key=score.__getitem__)
        if threshold is not None and score[label] < threshold:
            label = UNKNOWN
        labels.append(label)
    return labels


def matrix_for(truth, prediction):
    matrix = [[0] * len(LABELS) for _ in LABELS]
    for observed, chosen in zip(truth, prediction, strict=True):
        matrix[INDEX[observed]][INDEX[chosen]] += 1
    return matrix


def _ratio(numerator, denominator):
    return numerator / denominator if denominator else None


def _macro_f1(matrix):
    return sum(
        _ratio(2 * matrix[i][i], sum(matrix[i]) + sum(row[i] for row in matrix)) or 0
        for i in range(len(LABELS))
    ) / len(LABELS)


def summarize(truth, prediction):
    matrix = matrix_for(truth, prediction)
    per_class = {}
    for i, label in enumerate(LABELS):
        actual = sum(matrix[i])
        chosen = sum(row[i] for row in matrix)
        correct = matrix[i][i]
        per_class[label] = {
            'support': actual,
            'predicted': chosen,
            'true_positive': correct,
            'precision': _ratio(correct, chosen),
            'recall': _ratio(correct, actual),
            'f1': _ratio(2 * correct, actual + chosen) or 0.0,
        }
    unknown_index = INDEX[UNKNOWN]
    unknown_total = sum(matrix[unknown_index])
    known_total = sum(sum(matrix[INDEX[label]]) for label in KNOWN)
    known_accepted = known_total - sum(matrix[INDEX[label]][unknown_index] for label in KNOWN)
    unknown_accepted = unknown_total - matrix[unknown_index][unknown_index]
    return {
        'labels': list(LABELS),
        'n': known_total + unknown_total,
        'macro_f1': _macro_f1(matrix),
        'per_class': per_class,
        'confusion_matrix': matrix,
        'known_count': known_total,
        'known_accepted': known_accepted,
        'known_coverage': _ratio(known_accepted, known_total),
        'unknown_count': unknown_total,
        'unknown_accepted': unknown_accepted,
        'unknown_false_accept': _ratio(unknown_accepted, unknown_total),
    }


def calibrate(truth, scores, min_coverage=0.80, max_false_accept=0.10):
    scores = [validated_scores(score) for score in scores]
    raw = [max(LABELS, key=score.__getitem__) for score in scores]
    if set(truth) != set(LABELS):
        raise ValueError('calibration requires examples of all five labels')
    confidences = [score[label] for score, label in zip(scores, raw, strict=True)]
    # Scores exactly equal to the threshold are accepted. Include just above
    # each known winner score so the search sees every reachable prediction set.
    thresholds = sorted({0.0} | {
        math.nextafter(float(confidence), math.inf)
        for label, confidence in zip(raw, confidences, strict=True)
        if label != UNKNOWN and confidence < 1
    })
    feasible = []
    for threshold in thresholds:
        predictions = [
            label if confidence >= threshold else UNKNOWN
            for label, confidence in zip(raw, confidences, strict=True)
        ]
        result = summarize(truth, predictions)
        if result['known_coverage'] >= min_coverage and result['unknown_false_accept'] <= max_false_accept:
            feasible.append((result['macro_f1'], result['known_coverage'], -threshold, result))
    raw_metrics = summarize(truth, raw)
    if not feasible:
        return {'status': 'infeasible', 'threshold': None, 'raw': raw_metrics, 'metrics': None}
    _, _, negative_threshold, result = max(feasible, key=lambda item: item[:3])
    return {'status': 'pass', 'threshold': -negative_threshold, 'raw': raw_metrics, 'metrics': result}


def promotion(previous, candidate, rules):
    delta_f1 = candidate['macro_f1'] - previous['macro_f1']
    recall_delta = {
        label: candidate['per_class'][label]['recall'] - previous['per_class'][label]['recall']
        for label in KNOWN
    }
    false_accept_delta = candidate['unknown_false_accept'] - previous['unknown_false_accept']
    reasons = []
    tolerance = 1e-12
    if delta_f1 < rules['min_f1_gain'] - tolerance:
        reasons.append('insufficient_macro_f1_gain')
    if any(delta < -rules['max_known_recall_loss'] - tolerance for delta in recall_delta.values()):
        reasons.append('known_recall_regressed')
    if false_accept_delta > rules['max_unknown_false_accept_increase'] + tolerance:
        reasons.append('unknown_false_accept_increased')
    return {
        'passed': not reasons,
        'reasons': reasons,
        'macro_f1_delta': delta_f1,
        'known_recall_delta': recall_delta,
        'unknown_false_accept_delta': false_accept_delta,
    }


def _percentile(values, percentile):
    position = (len(values) - 1) * percentile
    lower = int(position)
    upper = min(lower + 1, len(values) - 1)
    return values[lower] + (values[upper] - values[lower]) * (position - lower)


def paired_bootstrap(truth, candidate, baseline, clusters, seed, draws):
    if draws < 1:
        raise ValueError('at least one bootstrap draw is required')
    grouped = defaultdict(list)
    for actual, after, before, cluster in zip(truth, candidate, baseline, clusters, strict=True):
        grouped[cluster].append((actual, after, before))
    by_cluster = []
    for cluster in sorted(grouped):
        actual, after, before = zip(*grouped[cluster])
        by_cluster.append((matrix_for(actual, after), matrix_for(actual, before)))
    point = _macro_f1(matrix_for(truth, candidate)) - _macro_f1(matrix_for(truth, baseline))
    result = {'macro_f1_delta': point, 'cluster_count': len(by_cluster), 'draws': draws, 'ci95': None}
    if len(by_cluster) < 2:
        return result
    rng = random.Random(seed)
    samples = []
    for _ in range(draws):
        after_total = [[0] * len(LABELS) for _ in LABELS]
        before_total = [[0] * len(LABELS) for _ in LABELS]
        for after, before in rng.choices(by_cluster, k=len(by_cluster)):
            for i, row in enumerate(after):
                for j, count in enumerate(row):
                    after_total[i][j] += count
                    before_total[i][j] += before[i][j]
        samples.append(_macro_f1(after_total) - _macro_f1(before_total))
    samples.sort()
    result['ci95'] = [_percentile(samples, 0.025), _percentile(samples, 0.975)]
    return result


def diagnostics(rows, predictions):
    slices = {
        'head_down_neutral_as_brow_furrow': [],
        'speaking_as_surprise': [],
        'occlusion_false_accept': [],
    }
    for row, label in zip(rows, predictions, strict=True):
        truth = row['verified_label']
        condition = str(row.get('condition', '')).split('/')
        challenge = row.get('challenge', condition[-1])
        if truth == 'neutral' and row.get('pose') == 'head_down':
            slices['head_down_neutral_as_brow_furrow'].append(label == 'brow_furrow')
        if truth != 'surprise' and challenge in {'speaking', 'talking'}:
            slices['speaking_as_surprise'].append(label == 'surprise')
        if truth == UNKNOWN and 'occlu' in str(row.get('unknown_reason', '')):
            slices['occlusion_false_accept'].append(label != UNKNOWN)
    return {
        name: {'n': len(events), 'errors': sum(events), 'rate': _ratio(sum(events), len(events))}
        for name, events in slices.items()
    }


def release_gate(candidate, base, adequate, rules):
    failures = []
    if not adequate:
        failures.append('insufficient_independent_real_samples')
    if candidate is None or base is None:
        failures.append('calibration_infeasible')
        return {'passed': False, 'reasons': failures}
    delta = candidate['macro_f1'] - base['macro_f1']
    if candidate['macro_f1'] < rules['min_macro_f1']:
        failures.append('macro_f1_below_target')
    if delta < rules['min_macro_f1_gain'] - 1e-12:
        failures.append('macro_f1_gain_below_target')
    if any((candidate['per_class'][label]['recall'] or 0) < rules['min_each_known_recall'] for label in KNOWN):
        failures.append('known_recall_below_target')
    false_accept = candidate['unknown_false_accept']
    if false_accept is None or false_accept > rules['max_unknown_false_accept']:
        failures.append('unknown_false_accept_above_target')
    if (candidate['known_coverage'] or 0) < rules['min_known_coverage']:
        failures.append('known_coverage_below_target')
    return {'passed': not failures, 'reasons': failures, 'macro_f1_delta': delta}
