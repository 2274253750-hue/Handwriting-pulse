import unittest

from .data import _action, _eye_outline, _identity, _landmarks, _render, _scene, _verify


class EyeContourTest(unittest.TestCase):
    def test_each_eyelid_follows_its_own_eye_direction(self):
        identity = _identity("train", 3, 4217)
        for label in ("neutral", "surprise"):
            landmarks = _landmarks(identity, _action(label, "plain", 1.0))
            for side in ("left", "right"):
                with self.subTest(label=label, side=side):
                    corners = [landmarks[f"{side}_eye_{name}"] for name in ("inner", "outer", "upper", "lower")]
                    outline = _eye_outline(*corners)
                    direction = 1 if side == "right" else -1
                    for lid in (outline[:5], [outline[0], *reversed(outline[4:])]):
                        positions = [direction * x for x, _ in lid]
                        self.assertTrue(all(a < b for a, b in zip(positions, positions[1:])))

    def test_open_mouth_alone_does_not_meet_surprise_geometry(self):
        identity = _identity("train", 3, 4217)
        scene = _scene(2026, "studio", "head_down/right/yawning")
        for label in ("neutral", "surprise"):
            with self.subTest(label=label):
                _, evidence = _render(scene, identity, None, label, None, 128, 1.0)
                actual, reason, _, visible = _verify(evidence, 128)
                self.assertEqual(actual, label)
                self.assertIsNone(reason)
                self.assertEqual(visible, ["brows", "eyes", "mouth"])


if __name__ == "__main__":
    unittest.main()
