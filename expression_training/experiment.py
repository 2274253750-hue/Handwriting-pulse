"""Run, freeze and evaluate the paired Qwen3-VL expression experiment."""

import argparse
import hashlib
import json
import math
import os
import random
import re
import sys
import tempfile
from collections import Counter, defaultdict
from contextlib import contextmanager
from pathlib import Path

from . import data, metrics

MODEL = 'Qwen/Qwen3-VL-4B-Instruct'
DEFAULT_REVISION = 'ebb281ec70b05090aa6165b016eac8ec08e71b17'
LABELS = data.LABELS
SPLITS = ('train', 'dev', 'calibration', 'test')
ARMS = ('A', 'B', 'C')
PROFILES = {
    'standard': {
        'counts': {'train': 240, 'dev': 100, 'calibration': 50, 'test': 100},
        'identities': {'train': 40, 'dev': 15, 'calibration': 10, 'test': 15},
        'initial_samples': 1200,
        'initial_repeats': 1,
        'max_rounds': 3,
        'hard': 300,
        'explore': 180,
        'replay': 120,
        'bucket_max': 120,
        'bootstrap_draws': 2000,
    },
    'smoke': {
        'counts': {'train': 13, 'dev': 8, 'calibration': 5, 'test': 5},
        'identities': {'train': 15, 'dev': 6, 'calibration': 5, 'test': 5},
        'initial_samples': 64,
        'initial_repeats': 2,
        'max_rounds': 1,
        'hard': 30,
        'explore': 20,
        'replay': 10,
        'bucket_max': 12,
        'bootstrap_draws': 200,
    },
}
CALIBRATION = {'min_coverage': 0.80, 'max_false_accept': 0.10}
PROMOTION = {'min_f1_gain': 0.01, 'max_known_recall_loss': 0.03, 'max_unknown_false_accept_increase': 0.02}
HARD_SCOPE = 'pose_light_challenge_with_pose_light_backup'
REAL_GATE = {
    'min_macro_f1': 0.75,
    'min_macro_f1_gain': 0.02,
    'min_each_known_recall': 0.65,
    'max_unknown_false_accept': 0.10,
    'min_known_coverage': 0.80,
    'min_per_label': 60,
    'min_participants': 30,
}


def sha256_file(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def _digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode('utf-8')).hexdigest()


def _read_json(path):
    return json.loads(path.read_text(encoding='utf-8'))


def _write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, name = tempfile.mkstemp(prefix='._', suffix='.tmp', dir=path.parent)
    temporary = Path(name)
    try:
        with os.fdopen(descriptor, 'w', encoding='utf-8', newline='\n') as stream:
            json.dump(value, stream, ensure_ascii=False, indent=2, allow_nan=False)
            stream.write('\n')
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


@contextmanager
def _locked(run):
    run.mkdir(parents=True, exist_ok=True)
    with (run / '.lock').open('a+b') as lock:
        if os.name == 'nt':
            import msvcrt

            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def _relative_file(root, relative):
    if not isinstance(relative, str) or Path(relative).is_absolute():
        raise ValueError('image or artifact paths must be relative to their declared root')
    path = (root / relative).resolve()
    if not path.is_relative_to(root.resolve()) or not path.is_file():
        raise ValueError(f'missing or out-of-root file: {relative}')
    return path


def artifact_sha256(path):
    files = sorted(file for file in path.rglob('*') if file.is_file())
    if not files:
        raise ValueError(f'empty adapter directory: {path}')
    return _digest({file.relative_to(path).as_posix(): sha256_file(file) for file in files})


def _seed(seed, *purpose):
    return int(_digest([seed, *purpose])[:8], 16)


def _manifest(run, split):
    return run / 'data' / 'initial' / f'{split}.jsonl'


def check_quarantine(run):
    if (run / 'invalidated.json').is_file():
        raise ValueError('the data or renderer for this run was quarantined; initialize a new run')


def _validate_images(root, rows):
    hashes = set()
    for row in rows:
        digest = sha256_file(_relative_file(root, row['image']))
        if row['sha256'].lower() != digest:
            raise ValueError(f'image digest changed for {row["id"]}')
        if digest in hashes:
            raise ValueError(f'duplicate image in manifest: {row["id"]}')
        hashes.add(digest)


def _read_split(run, plan, split):
    path = _manifest(run, split)
    if sha256_file(path) != plan['manifests'][split]:
        raise ValueError(f'frozen {split} manifest changed')
    rows = data.load_manifest(path)
    if len({row['id'] for row in rows}) != len(rows):
        raise ValueError(f'duplicate sample ID in {split}')
    if any(row['split'] != split or row['qc'] != 'pass' for row in rows):
        raise ValueError(f'{split} includes a different split or failed QC')
    expected = {label: plan['schedule']['counts'][split] for label in LABELS}
    if Counter(row['verified_label'] for row in rows) != expected:
        raise ValueError(f'{split} label counts do not match the frozen plan')
    if len({row['subject'] for row in rows if row['subject']}) < plan['schedule']['identities'][split]:
        raise ValueError(f'{split} has too few identity groups')
    _validate_images(run / 'data', rows)
    return rows


def initialize(run, revision, seed, profile, size, release_arm='C'):
    if not re.fullmatch('[a-f0-9]{40}', revision):
        raise ValueError('revision must be a pinned 40-character Git commit SHA')
    if size not in {128, 192, 256, 384}:
        raise ValueError('planned image size must be 128, 192, 256 or 384')
    if not 0 <= seed < 2 ** 32:
        raise ValueError('seed must fit an unsigned 32-bit integer')
    if release_arm not in {'B', 'C'}:
        raise ValueError('release arm must be B or C')
    schedule = PROFILES[profile]
    config = {'size': size, 'grad_accum': 8, 'learning_rate': 1e-4, 'lora_rank': 8, 'lora_alpha': 16, 'lora_dropout': 0.05}
    with _locked(run):
        check_quarantine(run)
        destination = run / 'plan.json'
        if destination.exists():
            existing = _read_json(destination)
            parameters = (existing['revision'], existing['seed'], existing['profile'], existing['config'], existing['release_arm'])
            if parameters != (revision, seed, profile, config, release_arm):
                raise ValueError('the run already has a different frozen plan')
            return existing
        data.generate_initial(run / 'data', seed, size, schedule['counts'], identities=schedule['identities'])
        dataset = run / 'data' / 'initial' / 'dataset.json'
        plan = {
            'schema': 1,
            'model': MODEL,
            'revision': revision,
            'seed': seed,
            'profile': profile,
            'config': config,
            'schedule': schedule,
            'promotion': PROMOTION,
            'hard_scope': HARD_SCOPE,
            'calibration': CALIBRATION,
            'real_gate': REAL_GATE,
            'release_arm': release_arm,
            'paired_stop': {'consecutive_failures_either_arm': 2},
            'dataset_sha256': sha256_file(dataset),
            'manifests': {split: sha256_file(_manifest(run, split)) for split in SPLITS},
        }
        _write_json(destination, plan)
        return plan


def _hard_bins(rows, prediction, *, pool_challenges):
    support = Counter()
    subjects = defaultdict(set)
    successes = Counter()
    errors = defaultdict(Counter)
    conditions = defaultdict(Counter)
    for row, chosen in zip(rows, prediction, strict=True):
        if row['split'] != 'dev':
            raise ValueError('hard allocation accepts development rows only')
        truth = row['verified_label']
        condition = row.get('condition')
        if truth not in metrics.KNOWN or not condition:
            continue
        condition_key = '/'.join(condition.split('/')[:2]) if pool_challenges else condition
        group = (truth, condition_key)
        support[group] += 1
        subjects[group].add(row['subject'])
        if chosen == truth:
            successes[group] += 1
        elif chosen in metrics.KNOWN:
            bucket = (truth, chosen, condition_key)
            errors[bucket][row['subject']] += 1
            conditions[bucket][condition] += 1
    stats = []
    for (truth, chosen, condition), wrong in sorted(errors.items()):
        group = (truth, condition)
        wrong_count = sum(wrong.values())
        ineligible = []
        if len(subjects[group]) < 3:
            ineligible.append('fewer_than_three_development_subjects')
        if successes[group] == 0:
            ineligible.append('no_correct_examples_review_visibility_and_labels')
        stats.append({
            'truth': truth,
            'prediction': chosen,
            'condition': condition,
            'n': support[group],
            'wrong': wrong_count,
            'correct': successes[group],
            'development_subjects': len(subjects[group]),
            'error_subjects': len(wrong),
            'error_rate': wrong_count / support[group],
            'scope': 'pose_light' if pool_challenges else 'pose_light_challenge',
            'error_capture_conditions': dict(conditions[(truth, chosen, condition)]),
            'eligible': not ineligible,
            'review_reasons': ineligible,
            'pairs': 0,
        })
    return stats


def hard_allocation(rows, prediction, budget, maximum):
    stats = _hard_bins(rows, prediction, pool_challenges=False)
    eligible = [item for item in stats if item['eligible']]
    if not eligible:
        # Small development splits can leave all exact buckets too sparse.
        # Groups still require three identities and both correct and wrong
        # predictions. Render the concrete conditions behind the mistakes.
        pooled = _hard_bins(rows, prediction, pool_challenges=True)
        stats.extend(pooled)
        eligible = [item for item in pooled if item['eligible']]
    for _ in range(budget // 2):
        available = [item for item in eligible if item['pairs'] < maximum // 2]
        if not available:
            break
        selected = max(available, key=lambda item: item['error_rate'] / (item['pairs'] + 1))
        selected['pairs'] += 1
    specs = []
    for item in eligible:
        by_condition = Counter()
        weights = item['error_capture_conditions']
        for _ in range(item['pairs']):
            condition = max(weights, key=lambda key: weights[key] / (by_condition[key] + 1))
            by_condition[condition] += 1
        for condition, pairs in sorted(by_condition.items()):
            specs.append({'truth': item['truth'], 'prediction': item['prediction'],
                          'condition': condition, 'pairs': pairs})
    return specs, stats


def _balanced(size, seed):
    labels = list(LABELS)
    random.Random(seed).shuffle(labels)
    quotient, remainder = divmod(size, len(labels))
    return {label: quotient + (index < remainder) for index, label in enumerate(labels)}


def _replay(rows, counts, seed):
    rng = random.Random(seed)
    pool = defaultdict(dict)
    for row in rows:
        pool[row['verified_label']][row['id']] = row
    return [row for label in LABELS for row in rng.sample(list(pool[label].values()), counts[label])]


def _backend_args(plan):
    return {'model': plan['model'], 'revision': plan['revision'], 'config': dict(plan['config'])}


def _train_candidate(run, plan, backend, path, rows, parent, seed):
    destination = run / path
    expected_steps = math.ceil(len(rows) / plan['config']['grad_accum'])
    inputs = {
        'plan_sha256': sha256_file(run / 'plan.json'),
        'samples_sha256': _digest([(row['id'], row['sha256'], row['verified_label']) for row in rows]),
        'parent': parent,
        'parent_sha256': artifact_sha256(run / parent) if parent else None,
        'seed': seed,
    }
    receipt_path = destination / 'receipt.json'
    if receipt_path.exists():
        receipt = _read_json(receipt_path)
        if receipt['input'] != inputs:
            raise ValueError(f'training inputs changed since {path} completed')
        actual = _digest({
            file.relative_to(destination).as_posix(): sha256_file(file)
            for file in sorted(destination.rglob('*')) if file.is_file() and file != receipt_path
        })
        if receipt['model_files_sha256'] != actual:
            raise ValueError(f'adapter files changed since {path} completed')
        return receipt['training']
    destination.parent.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix='training-', dir=destination.parent)) / 'adapter'
    receipt = backend.train(
        rows, run / 'data', work, seed=seed, parent=run / parent if parent else None, **_backend_args(plan)
    )
    if receipt['sample_exposures'] != len(rows) or receipt['optimizer_steps'] != expected_steps:
        raise ValueError(f'actual sample exposures or optimizer steps differ from the plan for {path}')
    if not math.isfinite(receipt['gpu_seconds']) or receipt['gpu_seconds'] < 0:
        raise ValueError(f'missing or invalid GPU duration for {path}')
    _write_json(work / 'receipt.json', {'input': inputs, 'training': receipt, 'model_files_sha256': artifact_sha256(work)})
    work.rename(destination)
    work.parent.rmdir()
    return receipt


def _scores(run, plan, backend, rows, data_root, adapter, cache_key=None):
    path = run / 'scores' / f'{cache_key}.json' if cache_key else None
    identity = {
        'samples_sha256': _digest([(row['id'], row['sha256']) for row in rows]),
        'adapter_sha256': artifact_sha256(run / adapter) if adapter else None,
        'plan_sha256': sha256_file(run / 'plan.json'),
    }
    if path and path.exists():
        cached = _read_json(path)
        if cached['identity'] != identity:
            raise ValueError(f'cached predictions do not match their inputs: {path.name}')
        if len(cached['scores']) != len(rows):
            raise ValueError(f'cached predictions have the wrong row count: {path.name}')
        return [metrics.validated_scores(score) for score in cached['scores']]
    values = [
        metrics.validated_scores(score) for score in
        backend.predict(rows, data_root, adapter=run / adapter if adapter else None, **_backend_args(plan))
    ]
    if len(values) != len(rows):
        raise ValueError('prediction returned a different number of rows than the manifest')
    if path:
        _write_json(path, {'identity': identity, 'scores': values})
    return values


def _development(run, plan, backend, dev, adapter):
    name = adapter.replace('/', '-') if adapter else 'A'
    prediction = metrics.decisions(_scores(run, plan, backend, dev, run / 'data', adapter, f'dev-{name}'))
    truth = [row['verified_label'] for row in dev]
    result = metrics.summarize(truth, prediction)
    result['diagnostics'] = metrics.diagnostics(dev, prediction)
    _write_json(run / 'development' / f'{name}.json', {
        'metrics': result,
        'errors': [
            {'id': row['id'], 'subject': row['subject'], 'condition': row.get('condition'),
             'truth': row['verified_label'], 'prediction': chosen}
            for row, chosen in zip(dev, prediction, strict=True) if chosen != row['verified_label']
        ],
    })
    return prediction, result


def _round_data(run, plan, number, dev, c_prediction):
    schedule = plan['schedule']
    seed = _seed(plan['seed'], 'render', number)
    specs, bins = hard_allocation(dev, c_prediction, schedule['hard'], schedule['bucket_max'])
    hard_count = sum(spec['pairs'] * 2 for spec in specs)
    exploration = _balanced(schedule['explore'] + schedule['hard'] - hard_count, seed)
    c_rows = data.generate_round(
        run / 'data', seed, f'C-r{number}', random_counts=exploration, hard_specs=specs, size=plan['config']['size']
    )
    class_counts = Counter(row['verified_label'] for row in c_rows)
    b_rows = data.generate_round(
        run / 'data', seed, f'B-r{number}', random_counts=dict(class_counts), hard_specs=[], size=plan['config']['size']
    )
    if (sum(class_counts.values()) != schedule['hard'] + schedule['explore']
            or class_counts != Counter(row['verified_label'] for row in b_rows)):
        raise ValueError(f'B/C new sample counts differ from the matched budget in round {number}')
    for rows in (b_rows, c_rows):
        if any(row['split'] != 'train' or row['qc'] != 'pass' for row in rows):
            raise ValueError('round includes another split or failed QC')
        _validate_images(run / 'data', rows)
    distribution = {
        'new_by_class_each_arm': dict(class_counts),
        'hard_images_C': hard_count,
        'exploration_by_class_C': exploration,
        'assignment_C': specs,
        'development_buckets_C': bins,
        'capture_conditions': {
            arm: dict(Counter(row['condition'] for row in rows))
            for arm, rows in (('B', b_rows), ('C', c_rows))
        },
    }
    return {'B': b_rows, 'C': c_rows}, distribution


def _check_frozen(run, frozen):
    if sha256_file(run / 'plan.json') != frozen['plan_sha256']:
        raise ValueError('experiment plan changed after candidate freeze')
    for info in frozen['winners'].values():
        adapter = info['adapter']
        if adapter and artifact_sha256(run / adapter) != info['artifact_sha256']:
            raise ValueError(f'frozen adapter changed: {adapter}')


def train_experiment(run, backend=None):
    with _locked(run):
        check_quarantine(run)
        destination = run / 'frozen.json'
        if destination.exists():
            frozen = _read_json(destination)
            _check_frozen(run, frozen)
            return frozen
        if backend is None:
            from . import model as backend
        plan = _read_json(run / 'plan.json')
        if sha256_file(run / 'data' / 'initial' / 'dataset.json') != plan['dataset_sha256']:
            raise ValueError('dataset metadata changed after plan freeze')
        shared = _read_split(run, plan, 'train')
        dev = _read_split(run, plan, 'dev')
        if {row['subject'] for row in shared} & {row['subject'] for row in dev}:
            raise ValueError('training and development identities overlap')
        train_subjects = {row['subject'] for row in shared}
        schedule = plan['schedule']
        rng = random.Random(_seed(plan['seed'], 'initial-samples'))
        initial = rng.sample(shared, schedule['initial_samples']) * schedule['initial_repeats']
        rng.shuffle(initial)
        initial_adapter = 'adapters/shared'
        initial_receipt = _train_candidate(run, plan, backend, initial_adapter, initial, None, plan['seed'])
        initial_prediction, initial_dev = _development(run, plan, backend, dev, initial_adapter)
        _, base_dev = _development(run, plan, backend, dev, None)
        states = {
            arm: {'adapter': initial_adapter, 'prediction': initial_prediction, 'metrics': initial_dev,
                  'history': list(initial), 'streak': 0, 'winner_round': 0} for arm in ('B', 'C')
        }
        progress = {'initial': {'training': initial_receipt, 'development': initial_dev, 'base_development': base_dev}, 'rounds': []}
        stop_reason = 'round_limit'
        for number in range(1, schedule['max_rounds'] + 1):
            new_by_arm, distribution = _round_data(run, plan, number, dev, states['C']['prediction'])
            report = {'number': number, 'distribution': distribution, 'arms': {}}
            replay_counts = _balanced(schedule['replay'], _seed(plan['seed'], 'replay-counts', number))
            seed = _seed(plan['seed'], 'training', number)
            for arm, new_rows in new_by_arm.items():
                state = states[arm]
                if any(row['subject'] and row['subject'] not in train_subjects for row in new_rows):
                    raise ValueError('round generation used an identity outside the initial training split')
                replay = _replay(state['history'], replay_counts, _seed(plan['seed'], 'replay', number))
                training = new_rows + replay
                random.Random(seed).shuffle(training)
                adapter = f'adapters/{arm}/r{number}'
                parent = state['adapter']
                receipt = _train_candidate(run, plan, backend, adapter, training, parent, seed)
                prediction, summary = _development(run, plan, backend, dev, adapter)
                gate = metrics.promotion(state['metrics'], summary, plan['promotion'])
                if gate['passed']:
                    state.update(adapter=adapter, prediction=prediction, metrics=summary, streak=0, winner_round=number)
                    state['history'].extend(new_rows)
                else:
                    state['streak'] += 1
                report['arms'][arm] = {
                    'training': receipt,
                    'candidate': adapter,
                    'parent': parent,
                    'gate': gate,
                    'development': summary,
                    'retained': state['adapter'],
                    'failed_streak': state['streak'],
                    'sample_ids': [row['id'] for row in training],
                    'replay_ids': [row['id'] for row in replay],
                    'exposures_by_class': dict(Counter(row['verified_label'] for row in training)),
                }
            if report['arms']['B']['exposures_by_class'] != report['arms']['C']['exposures_by_class']:
                raise ValueError('B/C trained on different class budgets')
            progress['rounds'].append(report)
            _write_json(run / 'history.json', progress)
            if any(state['streak'] >= plan['paired_stop']['consecutive_failures_either_arm'] for state in states.values()):
                stop_reason = 'paired_stop_consecutive_failures'
                break
        progress['stop_reason'] = stop_reason
        _write_json(run / 'history.json', progress)

        # Candidate selection is complete before opening the separate calibration split.
        fixed = {'A': None, **{arm: state['adapter'] for arm, state in states.items()}}
        _write_json(run / 'selected.json', {
            'plan_sha256': sha256_file(run / 'plan.json'),
            'history_sha256': sha256_file(run / 'history.json'),
            'candidates': fixed,
        })
        calibrate = _read_split(run, plan, 'calibration')
        overlaps = ({row['subject'] for row in shared} | {row['subject'] for row in dev}) & {row['subject'] for row in calibrate}
        if overlaps:
            raise ValueError('calibration identities overlap with training or development')
        truth = [row['verified_label'] for row in calibrate]
        winners = {}
        calibrations = {}
        for arm, adapter in fixed.items():
            if adapter not in calibrations:
                cache_key = f'calibration-{adapter.replace("/", "-") if adapter else "A"}'
                scores = _scores(run, plan, backend, calibrate, run / 'data', adapter, cache_key)
                calibrations[adapter] = metrics.calibrate(truth, scores, **plan['calibration'])
            calibration = calibrations[adapter]
            number = states[arm]['winner_round'] if arm != 'A' else 0
            artifact = artifact_sha256(run / adapter) if adapter else None
            version_hash = (artifact or plan['revision'])[:8]
            winners[arm] = {
                'adapter': adapter,
                'artifact_sha256': artifact,
                'threshold': calibration['threshold'],
                'calibration_status': calibration['status'],
                'calibration': calibration,
                'model_version': f'expr-v1-{arm.lower()}-r{number}-s{plan["seed"]}-{plan["config"]["size"]}-{version_hash}',
            }
        frozen = {
            'schema': 1,
            'plan_sha256': sha256_file(run / 'plan.json'),
            'history_sha256': sha256_file(run / 'history.json'),
            'model': plan['model'],
            'revision': plan['revision'],
            'config': plan['config'],
            'profile': plan['profile'],
            'release_arm': plan['release_arm'],
            'seed': plan['seed'],
            'winners': winners,
            'stop_reason': stop_reason,
            'rounds_completed': len(progress['rounds']),
            'test_manifest_sha256': plan['manifests']['test'],
            'real_status': 'unassessed',
        }
        _write_json(destination, frozen)
        return frozen


def _token(record, key):
    value = record.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f'missing {key} in real test manifest')
    return value


def _real_rows(path, image_root):
    from PIL import Image, ImageOps

    rows = data.load_manifest(path)
    if not rows:
        raise ValueError('real test manifest is empty')
    ids = set()
    clips = set()
    fingerprints = []
    for row in rows:
        sample = _token(row, 'id')
        if not isinstance(row.get('sha256'), str) or not re.fullmatch('[A-Fa-f0-9]{64}', row['sha256']):
            raise ValueError(f'invalid image SHA-256 for {sample}')
        clip = _token(row, 'clip')
        _token(row, 'session')
        _token(row, 'audience')
        _token(row, 'frame_rule')
        if sample in ids or clip in clips:
            raise ValueError(f'repeated sample or clip in real test manifest: {sample}')
        ids.add(sample)
        clips.add(clip)
        if row.get('consent') is not True:
            raise ValueError(f'consent is not recorded for {sample}')
        truth = row.get('verified_label')
        if truth not in LABELS:
            raise ValueError(f'unknown verified label for {sample}')
        if truth == metrics.UNKNOWN:
            _token(row, 'unknown_reason')
        else:
            _token(row, 'subject')
        if row.get('subject') is not None:
            _token(row, 'subject')
        votes = row.get('annotations')
        if not isinstance(votes, list) or len(votes) != 2 or any(not isinstance(vote, dict) for vote in votes):
            raise ValueError(f'exactly two independent annotations are required for {sample}')
        annotators = {_token(vote, 'annotator') for vote in votes}
        labels = {vote.get('label') for vote in votes}
        if len(annotators) != 2 or labels - set(LABELS):
            raise ValueError(f'invalid or repeated first-pass annotation for {sample}')
        if len(labels) == 1:
            if truth not in labels:
                raise ValueError(f'verified label differs from agreeing annotators for {sample}')
        else:
            review = row.get('adjudication')
            if (not isinstance(review, dict) or _token(review, 'annotator') in annotators
                    or review.get('label') != truth):
                raise ValueError(f'an independent adjudication must resolve {sample}')
            _token(review, 'reason')
    _validate_images(image_root, rows)
    for row in rows:
        with Image.open(_relative_file(image_root, row['image'])) as image:
            if image.width * image.height > 16_000_000:
                raise ValueError(f'real test frame exceeds the input resolution limit: {row["id"]}')
            oriented = ImageOps.exif_transpose(image)
            whole_frame = data._dhash(oriented)
            reflected = data._dhash(ImageOps.mirror(oriented))
        for previous_id, previous in fingerprints:
            if min((previous ^ whole_frame).bit_count(), (previous ^ reflected).bit_count()) <= 4:
                raise ValueError(f'near-duplicate real test frames: {previous_id}, {row["id"]}')
        fingerprints.append((row['id'], whole_frame))
    return rows


def _case_errors(rows, prediction):
    return [
        {'id': row['id'], 'truth': row['verified_label'], 'prediction': chosen,
         'condition': row.get('condition'), 'unknown_reason': row.get('unknown_reason')}
        for row, chosen in zip(rows, prediction, strict=True) if chosen != row['verified_label']
    ]


def _compare(rows, by_arm, plan, frozen, cluster_key):
    truth = [row['verified_label'] for row in rows]
    clusters = [cluster_key(row) for row in rows]
    summaries = {}
    predictions = {}
    for arm, scores in by_arm.items():
        threshold = frozen['winners'][arm]['threshold']
        predictions[arm] = {'raw': metrics.decisions(scores), 'calibrated': None}
        if threshold is not None:
            predictions[arm]['calibrated'] = metrics.decisions(scores, threshold)
        summaries[arm] = {}
        for mode, labels in predictions[arm].items():
            if labels is None:
                summaries[arm][mode] = None
                continue
            summary = metrics.summarize(truth, labels)
            summary['diagnostics'] = metrics.diagnostics(rows, labels)
            summary['errors'] = _case_errors(rows, labels)
            summaries[arm][mode] = summary
    comparisons = {}
    for after, before in (('B', 'A'), ('C', 'A'), ('C', 'B')):
        pair = comparisons[f'{after}_vs_{before}'] = {}
        for mode in ('raw', 'calibrated'):
            candidate, baseline = predictions[after][mode], predictions[before][mode]
            pair[mode] = None if candidate is None or baseline is None else metrics.paired_bootstrap(
                truth, candidate, baseline, clusters,
                seed=_seed(plan['seed'], 'bootstrap'), draws=plan['schedule']['bootstrap_draws'],
            )
    paired = comparisons['C_vs_B']['calibrated']
    confidence = paired['ci95'] if paired else None
    advantage = 'undetermined'
    if confidence is not None and confidence[0] > 0:
        advantage = 'adaptive_higher_this_seed'
    if confidence is not None and confidence[1] < 0:
        advantage = 'random_higher_this_seed'
    return {
        'samples': len(rows),
        'groups': summaries,
        'comparisons': comparisons,
        'adaptive_advantage': advantage,
    }


def _test_scores(run, plan, frozen, backend, rows, image_root):
    unique = {}
    scores = {}
    for arm in ARMS:
        adapter = frozen['winners'][arm]['adapter']
        if adapter not in unique:
            unique[adapter] = _scores(run, plan, backend, rows, image_root, adapter)
        scores[arm] = unique[adapter]
    return scores


def _subset_scores(rows, scores, condition):
    selected = [index for index, row in enumerate(rows) if condition(row)]
    return [rows[index] for index in selected], {arm: [values[i] for i in selected] for arm, values in scores.items()}


def _evaluate_synthetic(run, plan, frozen, frozen_sha, backend):
    rows = _read_split(run, plan, 'test')
    reserved = set()
    for split in ('train', 'dev', 'calibration'):
        reserved.update(row['subject'] for row in _read_split(run, plan, split))
    if reserved & {row['subject'] for row in rows}:
        raise ValueError('test identities overlap with another split')
    scores = _test_scores(run, plan, frozen, backend, rows, run / 'data')
    held, held_scores = _subset_scores(rows, scores, lambda row: row.get('style') == data.HELD_OUT_STYLE)
    seen, seen_scores = _subset_scores(rows, scores, lambda row: row.get('style') != data.HELD_OUT_STYLE)
    if not held or not seen:
        raise ValueError('sealed synthetic test requires both known and held-out rendering styles')
    return {
        'schema': 1,
        'frozen_sha256': frozen_sha,
        'dataset_sha256': frozen['test_manifest_sha256'],
        'synthetic': _compare(rows, scores, plan, frozen, _synthetic_cluster),
        'seen_style': _compare(seen, seen_scores, plan, frozen, _synthetic_cluster),
        'held_out_style': _compare(held, held_scores, plan, frozen, _synthetic_cluster),
        'held_out_style_name': data.HELD_OUT_STYLE,
    }


def _synthetic_cluster(row):
    key = 'pair' if row['verified_label'] == metrics.UNKNOWN else 'subject'
    return (key, row[key])


def _real_cluster(row):
    if row['verified_label'] == metrics.UNKNOWN:
        return ('session', row['session'])
    return ('subject', row['subject'])


def _evaluate_real(run, plan, frozen, frozen_sha, backend, manifest, image_root):
    manifest_sha = sha256_file(manifest)
    rows = _real_rows(manifest, image_root)
    if sha256_file(manifest) != manifest_sha:
        raise ValueError('real test manifest changed during validation')
    scores = _test_scores(run, plan, frozen, backend, rows, image_root)
    cohorts = {}
    for audience in sorted({row['audience'] for row in rows}):
        cohort, values = _subset_scores(rows, scores, lambda row: row['audience'] == audience)
        result = _compare(cohort, values, plan, frozen, _real_cluster)
        counts = Counter(row['verified_label'] for row in cohort)
        subjects = {row['subject'] for row in cohort if row.get('subject')}
        rules = plan['real_gate']
        adequate = len(subjects) >= rules['min_participants'] and all(counts[label] >= rules['min_per_label'] for label in LABELS)
        disagreements = [row for row in cohort if row['annotations'][0]['label'] != row['annotations'][1]['label']]
        release = {}
        for arm in ('B', 'C'):
            gate = metrics.release_gate(result['groups'][arm]['calibrated'], result['groups']['A']['calibrated'], adequate, rules)
            gate['numeric_passed'] = gate['passed']
            if arm != frozen['release_arm']:
                gate['passed'] = False
                gate['reasons'].append('arm_not_preregistered_for_release')
            release[arm] = gate
        result.update({
            'status': 'evaluated' if adequate else 'insufficient_samples',
            'sample_counts': {label: counts[label] for label in LABELS},
            'participants': len(subjects),
            'sessions': len({row['session'] for row in cohort}),
            'frames_by_rule': dict(Counter(row['frame_rule'] for row in cohort)),
            'annotation_agreement': (len(cohort) - len(disagreements)) / len(cohort),
            'annotation_disagreements': [
                {'id': row['id'], 'reason': row['adjudication']['reason']} for row in disagreements
            ],
            'release_gate': release,
        })
        cohorts[audience] = result
    return {
        'schema': 1,
        'frozen_sha256': frozen_sha,
        'dataset_sha256': manifest_sha,
        'cohorts': cohorts,
    }


def evaluate(run, *, backend=None, real_manifest=None, real_root=None, real_batch=None):
    if (real_manifest is None) != (real_root is None):
        raise ValueError('specify both the real test manifest and its local image root')
    if real_batch is not None and (real_manifest is None or not re.fullmatch('[A-Za-z0-9_-]{1,48}', real_batch)):
        raise ValueError('a real batch requires a manifest and an ASCII batch identifier')
    with _locked(run):
        check_quarantine(run)
        if backend is None:
            from . import model as backend
        plan = _read_json(run / 'plan.json')
        frozen_path = run / 'frozen.json'
        if not frozen_path.exists():
            raise ValueError('finish training, selection and calibration before opening the sealed test')
        frozen = _read_json(frozen_path)
        frozen_sha = sha256_file(frozen_path)
        _check_frozen(run, frozen)
        synthetic = run / 'evaluation-synthetic.json'
        if synthetic.exists():
            if _read_json(synthetic)['frozen_sha256'] != frozen_sha:
                raise ValueError('sealed synthetic report belongs to a different frozen candidate')
        else:
            _write_json(synthetic, _evaluate_synthetic(run, plan, frozen, frozen_sha, backend))
        result = {'synthetic': str(synthetic), 'real': 'unassessed'}
        if real_manifest is not None:
            name = f'evaluation-real-{real_batch}.json' if real_batch else 'evaluation-real.json'
            real = run / name
            if real.exists():
                report = _read_json(real)
                if report['frozen_sha256'] != frozen_sha or report['dataset_sha256'] != sha256_file(real_manifest):
                    raise ValueError('this real test batch already sealed a different manifest or candidate')
            else:
                _write_json(real, _evaluate_real(run, plan, frozen, frozen_sha, backend, real_manifest, real_root))
            result['real'] = str(real)
        return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='action', required=True)
    init = commands.add_parser('init', help='render and pre-register a new run')
    train = commands.add_parser('train', help='run paired training, selection and calibration, or resume a run')
    test = commands.add_parser('evaluate', help='evaluate frozen candidates on sealed synthetic and optional real data')
    for command in (init, train, test):
        command.add_argument('--run-dir', type=Path, required=True)
    init.add_argument('--revision', default=DEFAULT_REVISION)
    init.add_argument('--seed', type=int, default=4217)
    init.add_argument('--profile', choices=tuple(PROFILES), default='standard')
    init.add_argument('--size', type=int, choices=(128, 192, 256, 384), default=256)
    init.add_argument('--release-arm', choices=('B', 'C'), default='C')
    test.add_argument('--real-manifest', type=Path)
    test.add_argument('--real-root', type=Path)
    test.add_argument('--real-batch', help='identifier for a separate, independent real test batch')
    args = parser.parse_args()
    try:
        if args.action == 'init':
            initialize(args.run_dir, args.revision, args.seed, args.profile, args.size, args.release_arm)
            result = {'plan': str(args.run_dir / 'plan.json')}
        elif args.action == 'train':
            freeze = train_experiment(args.run_dir)
            result = {'frozen': str(args.run_dir / 'frozen.json'), 'rounds_completed': freeze['rounds_completed']}
        else:
            result = evaluate(args.run_dir, real_manifest=args.real_manifest, real_root=args.real_root, real_batch=args.real_batch)
    except (ValueError, OSError) as exc:
        print(f'Experiment: {exc}', file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
