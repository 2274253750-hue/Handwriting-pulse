import json
import math
import random
import tempfile
import unittest
from pathlib import Path

from PIL import Image

from expression_training import experiment, metrics
from expression_training.data import LABELS


def probabilities(winner, confidence):
    return {label: confidence if label == winner else (1 - confidence) / 4 for label in LABELS}


class FixtureBackend:
    def __init__(self):
        self.train_calls = 0
        self.split_calls = []
        self.interrupted = False

    def train(self, rows, root, output, *, model, revision, parent, seed, config):
        assert {row['split'] for row in rows} == {'train'}
        assert all((root / row['image']).is_file() for row in rows)
        self.train_calls += 1
        if parent is not None and not self.interrupted:
            self.interrupted = True
            raise RuntimeError('fixture interruption after round rendering')
        output.mkdir()
        (output / 'fixture-only').write_text(str(seed), encoding='utf-8')
        return {
            'gpu_seconds': 0,
            'sample_exposures': len(rows),
            'optimizer_steps': math.ceil(len(rows) / config['grad_accum']),
        }

    def predict(self, rows, root, *, model, revision, adapter, config):
        self.split_calls.append({row.get('split', 'real') for row in rows})
        return [probabilities(row['verified_label'], 0.85) for row in rows]


class ExperimentTest(unittest.TestCase):
    def test_calibration_keeps_equal_scores_and_rejects_only_above_them(self):
        scores = [probabilities(label, .80) for label in LABELS[:-1]] + [probabilities('smile', .60)]
        result = metrics.calibrate(LABELS, scores)
        self.assertEqual(result['status'], 'pass')
        self.assertEqual(result['threshold'], math.nextafter(.60, math.inf))
        self.assertEqual(metrics.decisions(scores, result['threshold']), list(LABELS))

    def test_infeasible_calibration_and_paired_bootstrap_report_distinct_outcomes(self):
        scores = [probabilities(label, 1.0) for label in LABELS[:-1]] + [probabilities('smile', 1.0)]
        result = metrics.calibrate(LABELS, scores)
        self.assertIsNone(result['threshold'])
        self.assertEqual(result['raw']['unknown_false_accept'], 1.0)
        paired = metrics.paired_bootstrap(LABELS, LABELS, LABELS, list(range(5)), seed=4217, draws=30)
        self.assertEqual(paired['macro_f1_delta'], 0.0)
        self.assertEqual(paired['ci95'], [0.0, 0.0])

    def test_all_wrong_development_bucket_is_not_regenerated_as_hard(self):
        rows = [{'split': 'dev', 'verified_label': 'neutral', 'condition': 'head_down/left/plain', 'subject': str(i)}
                for i in range(4)]
        rejected, stats = experiment.hard_allocation(rows, ['brow_furrow'] * 4, 300, 120)
        self.assertEqual(rejected, [])
        self.assertIn('no_correct_examples_review_visibility_and_labels', stats[0]['review_reasons'])
        admitted, _ = experiment.hard_allocation(rows, ['brow_furrow'] * 3 + ['neutral'], 300, 120)
        self.assertEqual(admitted[0]['pairs'], 60)

    def test_sparse_challenges_pool_only_within_the_same_pose_and_light(self):
        rows = [{'split': 'dev', 'verified_label': 'neutral', 'condition': f'head_down/left/{challenge}',
                 'subject': str(i)} for i, challenge in enumerate(('glasses', 'plain', 'brow_shadow'))]
        prediction = ['brow_furrow', 'neutral', 'neutral']
        specs, stats = experiment.hard_allocation(rows, prediction, 20, 12)
        self.assertEqual(specs, [{'truth': 'neutral', 'prediction': 'brow_furrow',
                                  'condition': 'head_down/left/glasses', 'pairs': 6}])
        self.assertTrue(any(bucket['scope'] == 'pose_light' and bucket['eligible'] for bucket in stats))
        rows[-1]['condition'] = 'head_down/right/brow_shadow'
        self.assertEqual(experiment.hard_allocation(rows, prediction, 20, 12)[0], [])

    def test_resume_does_not_retrain_completed_weights_or_open_test_early(self):
        backend = FixtureBackend()
        with tempfile.TemporaryDirectory() as folder:
            run = Path(folder)
            experiment.initialize(run, experiment.DEFAULT_REVISION, 4217, 'smoke', 256)
            with self.assertRaisesRegex(ValueError, 'sealed test'):
                experiment.evaluate(run, backend=backend)
            with self.assertRaisesRegex(RuntimeError, 'fixture interruption'):
                experiment.train_experiment(run, backend)
            frozen = experiment.train_experiment(run, backend)
            self.assertEqual(backend.train_calls, 4)
            self.assertEqual(frozen['rounds_completed'], 1)
            self.assertTrue(all('test' not in splits for splits in backend.split_calls))
            test = run / 'data' / 'initial' / 'test.jsonl'
            original = test.read_bytes()
            test.write_bytes(original + b'\n')
            with self.assertRaisesRegex(ValueError, 'frozen test manifest changed'):
                experiment.evaluate(run, backend=backend)
            test.write_bytes(original)
            report = experiment.evaluate(run, backend=backend)
            self.assertEqual(report['real'], 'unassessed')
            self.assertEqual(experiment._read_json(Path(report['synthetic']))['synthetic']['samples'], 25)

            # Exercise the real-data boundary with synthetic fixture images. The
            # tiny cohort must never qualify for classroom release.
            rng = random.Random(4217)
            real_rows = []
            fixture_dir = run / 'fixture-real'
            fixture_dir.mkdir()
            for i, label in enumerate(LABELS):
                path = fixture_dir / f'{i}.jpg'
                Image.frombytes('L', (64, 64), rng.randbytes(64 * 64)).save(path)
                real_rows.append({
                    'id': str(i), 'clip': str(i), 'session': str(i), 'subject': str(i), 'audience': 'demo',
                    'image': path.name, 'sha256': experiment.sha256_file(path), 'verified_label': label,
                    'annotations': [{'annotator': key, 'label': label} for key in ('x', 'y')],
                    'unknown_reason': 'no_face' if label == 'unknown' else None,
                    'frame_rule': 'fixed fixture', 'consent': True,
                })
            real = fixture_dir / 'manifest.jsonl'
            real.write_text(''.join(json.dumps(row) + '\n' for row in real_rows), encoding='utf-8')
            report = experiment.evaluate(run, backend=backend, real_manifest=real, real_root=fixture_dir)
            cohort = experiment._read_json(Path(report['real']))['cohorts']['demo']
            self.assertEqual(cohort['status'], 'insufficient_samples')
            self.assertFalse(cohort['release_gate']['C']['passed'])
            self.assertIn('arm_not_preregistered_for_release', cohort['release_gate']['B']['reasons'])


if __name__ == '__main__':
    unittest.main()
