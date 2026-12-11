"""Reproducible, synthetic visible-action data and image-level audit records."""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import asdict, dataclass, replace
from hashlib import sha256
from io import BytesIO
from itertools import cycle
import json
import math
from pathlib import Path
import random
import re
from tempfile import TemporaryDirectory

from PIL import Image, ImageDraw, ImageFilter, ImageOps


LABELS = ("neutral", "smile", "brow_furrow", "surprise", "unknown")
POSES = ("frontal", "head_down", "side")
LIGHTS = ("even", "left", "right", "dim")
CHALLENGES = ("plain", "glasses", "brow_shadow", "speaking", "yawning", "raised_brows")
UNKNOWN_REASONS = ("no_face", "multiple_faces", "occlusion", "blur", "mixed_actions")
TRAIN_STYLES = ("studio", "soft")
HELD_OUT_STYLE = "poster"
DEFAULT_COUNTS = {"train": 240, "dev": 100, "calibration": 50, "test": 100}
DEFAULT_IDENTITIES = {"train": 40, "dev": 15, "calibration": 10, "test": 15}
RENDERER_VERSION = "face-2p5d-v2"
SKIN = ((230, 181, 144), (204, 149, 110), (177, 119, 85), (139, 88, 61), (107, 68, 51))
HAIR = ((44, 32, 28), (67, 47, 36), (100, 62, 40), (43, 41, 44), (75, 70, 68))
REGIONS = ("brows", "eyes", "mouth")


def load_manifest(path):
    with Path(path).open(encoding="utf-8") as stream:
        return [json.loads(line) for line in stream if line.strip()]


def _write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _write_jsonl(path, rows):
    with path.open("w", encoding="utf-8", newline="\n") as stream:
        for row in rows:
            stream.write(json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n")


def _check_hashes(directory, hashes):
    for name, expected in hashes.items():
        if Path(name).name != name:
            raise ValueError(f"冻结记录含有不合规的文件名: {name}")
        file = directory / name
        if sha256(file.read_bytes()).hexdigest() != expected:
            raise ValueError(f"已冻结文件的校验失败: {file}")


def _check_settings(directory, filename, expected):
    record = json.loads((directory / filename).read_text(encoding="utf-8"))
    if any(record.get(key) != value for key, value in expected.items()):
        raise FileExistsError(f"现有冻结批次的配置与请求不同: {directory}")
    _check_hashes(directory, record["sha256"])


def _stable_seed(*parts):
    return int.from_bytes(sha256(str(parts).encode()).digest()[:8], "big")


def _tint(color, gain=1.0, offset=0):
    return tuple(max(0, min(255, round(channel * gain + offset))) for channel in color)


@dataclass(frozen=True)
class Identity:
    subject: str
    mesh_group: str
    texture_group: str
    width: float
    jaw: float
    nose: float
    eye_distance: float
    eyebrow: float
    skin: tuple[int, int, int]
    hair: tuple[int, int, int]
    iris: tuple[int, int, int]
    hairline: float


def _identity(split, ordinal, seed):
    rng = random.Random(_stable_seed(seed, split, ordinal, "identity"))
    return Identity(
        f"{split}-id-{ordinal:03d}", f"{split}-mesh-{ordinal:03d}",
        f"{split}-texture-{ordinal:03d}", rng.uniform(.89, 1.13), rng.uniform(.8, 1.16),
        rng.uniform(.77, 1.3), rng.uniform(.89, 1.10), rng.uniform(.93, 1.2),
        _tint(rng.choice(SKIN), rng.uniform(.95, 1.06)), rng.choice(HAIR),
        rng.choice(((58, 40, 29), (74, 52, 35), (68, 78, 53), (76, 91, 102))),
        rng.uniform(-.56, -.48),
    )


@dataclass(frozen=True)
class Scene:
    seed: int
    pose: str
    light: str
    challenge: str
    style: str
    cx: float
    cy: float
    zoom: float
    pitch: float
    yaw: float
    roll: float
    mirror: bool

    @property
    def condition(self):
        return f"{self.pose}/{self.light}/{self.challenge}"


def _parse_condition(condition):
    parts = tuple(condition.split("/"))
    if len(parts) != 3 or any(value not in options for value, options in zip(parts, (POSES, LIGHTS, CHALLENGES))):
        raise ValueError(f"拍摄条件不在白名单内: {condition}")
    return parts


def _scene(seed, style, condition=None):
    rng = random.Random(seed)
    if condition is None:
        pose = rng.choices(POSES, (.4, .4, .2))[0]
        light = rng.choices(LIGHTS, (.4, .3, .22, .08))[0]
        challenge = rng.choices(CHALLENGES, (.64, .09, .08, .08, .06, .05))[0]
    else:
        pose, light, challenge = _parse_condition(condition)
    return Scene(
        seed, pose, light, challenge, style, rng.uniform(.43, .57), rng.uniform(.47, .54),
        rng.uniform(.58, .76), rng.uniform(.37, .56) if pose == "head_down" else rng.uniform(-.12, .14),
        rng.choice((-1, 1)) * rng.uniform(.32, .50) if pose == "side" else rng.uniform(-.16, .16),
        rng.uniform(-.12, .12), bool(rng.getrandbits(1)),
    )


def _projection(scene, identity, pixels):
    sin_yaw, cos_yaw = math.sin(scene.yaw), math.cos(scene.yaw)
    sin_pitch, cos_pitch = math.sin(scene.pitch), math.cos(scene.pitch)
    sin_roll, cos_roll = math.sin(scene.roll), math.cos(scene.roll)

    def project(x, y, depth=.14):
        # Width recovery at the near cheek and foreshortening follow the same
        # transform for drawing and for the projected landmarks checked by QC.
        x *= identity.width
        world_x = x * cos_yaw + depth * sin_yaw
        world_z = depth * cos_yaw - x * sin_yaw
        world_y = y * cos_pitch + world_z * sin_pitch
        perspective = 1 + .23 * (world_z * cos_pitch - y * sin_pitch)
        projected_x = (world_x * cos_roll - world_y * sin_roll) * perspective
        projected_y = (world_y * cos_roll + world_x * sin_roll) * perspective
        if scene.mirror:
            projected_x = -projected_x
        return ((scene.cx + projected_x * scene.zoom) * pixels,
                (scene.cy + projected_y * scene.zoom) * pixels)

    return project


def _background(scene, size):
    rng = random.Random(_stable_seed(scene.seed, "background"))
    wall = rng.choice(((154, 173, 170), (177, 172, 155), (135, 152, 171),
                       (161, 143, 145), (125, 136, 130), (151, 156, 173)))
    wall = _tint(wall, rng.uniform(.75, 1.19))
    image = Image.new("RGB", (size, size), wall)
    draw = ImageDraw.Draw(image)
    for y in range(0, size, 3):
        draw.rectangle((0, y, size, y + 2), fill=_tint(wall, 1.15 - .3 * y / size))
    width, height = rng.uniform(.18, .44) * size, rng.uniform(.2, .64) * size
    left, top = rng.uniform(-.2, .82) * size, rng.uniform(-.08, .32) * size
    draw.rectangle((left, top, left + width, top + height), fill=_tint(wall, rng.uniform(.65, 1.33)))
    draw.line((left + width * .52, top, left + width * .52, top + height), fill=_tint(wall, .84), width=max(1, size // 80))
    shelf = rng.uniform(.61, .91) * size
    draw.rectangle((0, shelf, size, shelf + size * .049), fill=_tint(wall, .73))
    for _ in range(8):
        x, y = rng.uniform(-.1, .95) * size, rng.uniform(.21, .88) * size
        draw.rounded_rectangle((x, y, x + rng.uniform(.025, .16) * size, y + rng.uniform(.023, .11) * size),
                               radius=size // 32, fill=_tint(wall, rng.uniform(.78, 1.15), rng.randrange(-16, 21)))
    if scene.style != HELD_OUT_STYLE:
        image = image.filter(ImageFilter.GaussianBlur(size * .024))
    return image


def _action(label, challenge, strength):
    return {
        "smile": .108 * strength if label in ("smile", "mixed") else 0.0,
        "furrow": .139 * strength if label in ("brow_furrow", "mixed") else 0.0,
        "eye_open": .079 * strength if label == "surprise" else .036,
        "mouth_open": .096 * strength if label == "surprise" else
                      (.091 if challenge == "yawning" else .059 if challenge == "speaking" else .014),
        "raised_brows": .045 if challenge == "raised_brows" else 0.0,
    }


def _landmarks(identity, action):
    spacing = identity.eye_distance
    landmarks = {}
    for side, sign in (("left", -1), ("right", 1)):
        x = sign * .205 * spacing
        inner_x = x - sign * .099
        brow_inner_x = inner_x - sign * action["furrow"] * .40
        brow_inner_y = -.212 + action["furrow"] * .37 - action["raised_brows"]
        landmarks[f"{side}_brow_inner"] = (brow_inner_x, brow_inner_y)
        landmarks[f"{side}_brow_mid"] = (x, -.251 - action["raised_brows"])
        landmarks[f"{side}_brow_outer"] = (x + sign * .114, -.213 - action["raised_brows"])
        landmarks[f"{side}_eye_inner"] = (inner_x, -.122)
        landmarks[f"{side}_eye_outer"] = (x + sign * .108, -.129)
        landmarks[f"{side}_eye_upper"] = (x, -.126 - action["eye_open"])
        landmarks[f"{side}_eye_lower"] = (x, -.126 + action["eye_open"] * .55)
        landmarks[f"{side}_mouth_corner"] = (sign * (.153 + action["smile"] * .5), .267 - action["smile"])
    landmarks["mouth_upper"] = (0, .257 - action["mouth_open"] * .31)
    landmarks["mouth_lower"] = (0, .264 + action["mouth_open"] * .91)
    landmarks["nose_tip"] = (0, .073)
    return landmarks


def _ellipse_points(cx, cy, rx, ry, count=32, depth=.14):
    return [(cx + rx * math.cos(math.tau * i / count), cy + ry * math.sin(math.tau * i / count), depth)
            for i in range(count)]


def _eye_outline(inner, outer, upper, lower):
    # Trace the upper lid from the inner corner to the outer corner and the
    # lower lid back. The two eyes traverse these edges in opposite directions.
    outward = math.copysign(1, outer[0] - inner[0])
    return [inner, (upper[0] - outward * .052, upper[1] + .017), upper,
            (upper[0] + outward * .052, upper[1] + .014), outer,
            (lower[0] + outward * .055, lower[1] - .007), lower,
            (lower[0] - outward * .05, lower[1] - .006)]


def _draw_face(image, scene, identity, action):
    size = image.width
    project = _projection(scene, identity, size)
    draw = ImageDraw.Draw(image)
    rng = random.Random(_stable_seed(identity.subject, scene.seed, "texture"))
    shade = .76 if scene.light == "dim" else 1.0
    side_light = {"left": -1, "right": 1}.get(scene.light, 0)
    skin, hair = _tint(identity.skin, shade), _tint(identity.hair, shade)
    jawline = identity.jaw * .29
    head = [(-.41, -.34, .03), (-.36, -.51, .03), (-.19, -.60, .05), (0, -.63, .08),
            (.22, -.59, .04), (.37, -.48, .02), (.41, -.29, .02), (.418, -.08, .015),
            (.391, .16, .04), (jawline, .34, .08), (.163, .47, .12), (0, .52, .14),
            (-.163, .47, .12), (-jawline, .34, .08), (-.391, .16, .04), (-.418, -.08, .015)]

    def poly(points, color):
        draw.polygon([project(*point) for point in points], fill=color)

    def line(points, color, scale):
        draw.line([project(*point) for point in points], fill=color,
                  width=max(1, round(size * scene.zoom * scale)), joint="curve")

    def ellipse(cx, cy, rx, ry, color, z=.14):
        poly(_ellipse_points(cx, cy, rx, ry, depth=z), color)

    shirt = rng.choice(((55, 73, 88), (96, 56, 61), (61, 82, 67), (76, 68, 91), (105, 85, 57)))
    poly([(-.63, .95), (-.53, .72), (-.36, .62), (-.17, .56), (.19, .56), (.38, .62), (.56, .72), (.63, .95)], shirt)
    poly([(-.15, .39), (.14, .39), (.21, .62), (.13, .68), (0, .71), (-.13, .68), (-.21, .62)], _tint(skin, .85))
    for side in (-1, 1):
        ellipse(side * .402, .027, .074, .132, _tint(skin, .88), .021)
        ellipse(side * .422, .043, .031, .069, _tint(skin, .71), .024)
    poly(head, skin)
    # Nested projected cheek contours approximate the illumination on a curved face.
    bands = 4 if scene.style == HELD_OUT_STYLE else 15 if scene.style == "studio" else 10
    for layer in range(bands):
        s = 1 - (layer + 1) * .51 / bands
        x_shift = -side_light * .21 * (1 - s)
        gain = 1 + (.22 if side_light else .14) * (1 - s) / .51
        poly([(x * s + x_shift, y * s + .044 * (1 - s), z + .037 * (1 - s)) for x, y, z in head], _tint(skin, gain))
    for sign in (-1, 1):
        ellipse(sign * .29, .16, .105, .059, _tint(skin, 1.025, 4), .135)
    part = rng.choice((-1, 1))
    hairline = identity.hairline + .10
    poly(head[:7] + [(.396, -.15), (.342, -.27), (.301, hairline + .044),
                     (.14 * part, hairline + .064), (.073 * part, hairline - .04),
                     (-.18 * part, hairline + .016), (-.34, hairline + .12),
                     (-.408, -.155)], hair)
    for i in range(13 if scene.style != HELD_OUT_STYLE else 4):
        x = -.32 + i * .047
        line([(x, -.5 + abs(x) * .24, .043), (x + part * .076, -.49, .071),
              (x + part * .101, hairline + abs(x) * .16, .10)], _tint(hair, 1.27), .005)

    lm = _landmarks(identity, action)
    if scene.challenge == "brow_shadow":
        poly([(-.386, -.258), (.367, -.314), (.362, -.245), (-.357, -.194)], _tint(skin, .72))
    for side, sign in (("left", -1), ("right", 1)):
        brow = [lm[f"{side}_brow_{key}"] for key in ("inner", "mid", "outer")]
        line(brow, _tint(hair, .89), .019 * identity.eyebrow)
        inner = lm[f"{side}_eye_inner"]
        outer = lm[f"{side}_eye_outer"]
        upper = lm[f"{side}_eye_upper"]
        lower = lm[f"{side}_eye_lower"]
        eye_path = _eye_outline(inner, outer, upper, lower)
        ellipse(upper[0], upper[1] + .019, .126, action["eye_open"] * .72, _tint(skin, .94))
        poly(eye_path, _tint((251, 245, 233), shade))
        gaze_x = upper[0] + scene.yaw * .024
        gaze_y = -.125 + scene.pitch * .034
        iris_r = min(.039, action["eye_open"] * .65)
        ellipse(gaze_x, gaze_y, .036, iris_r, _tint(identity.iris, shade), .144)
        ellipse(gaze_x, gaze_y, .016, iris_r * .65, (31, 25, 24), .146)
        ellipse(gaze_x - .009, gaze_y - .008, .007, .006, (239, 229, 215), .148)
        line(eye_path[:5], _tint(hair, .88), .009)
        line(eye_path[4:] + eye_path[:1], _tint(skin, .7), .005)

    nose = identity.nose
    poly([(-.02, -.09, .18), (-.068 * nose, .08, .23), (-.025, .123, .25), (.027, .12, .27),
          (.078 * nose, .087, .22), (.025, -.09, .18)], _tint(skin, .90 if side_light else .98))
    poly([(-.019, -.061, .19), (-.04, .066, .24), (-.007, .086, .31), (.037, .068, .26), (.011, -.052, .19)], _tint(skin, 1.13))
    for sign in (-1, 1):
        ellipse(sign * .04 * nose, .106, .018, .009, _tint(skin, .55), .245)

    left, right = lm["left_mouth_corner"], lm["right_mouth_corner"]
    upper, lower = lm["mouth_upper"], lm["mouth_lower"]
    opening = [left, (left[0] * .48, upper[1] + .002), upper, (right[0] * .48, upper[1] + .002),
               right, (right[0] * .49, lower[1] - .008), lower, (left[0] * .49, lower[1] - .008)]
    lip = _tint((_tint(skin, .74)[0], _tint(skin, .58)[1], _tint(skin, .60)[2]), 1.01, 4)
    line([left, (-.067, upper[1] - .008), (0, upper[1] + .001), (.071, upper[1] - .008), right], lip, .021)
    poly(opening, _tint((56, 28, 31), shade))
    line([left, (-.072, lower[1] - .004), lower, (.072, lower[1] - .004), right], _tint(lip, 1.1), .017)
    if action["mouth_open"] >= .048:
        poly([(-.081, upper[1] + .004), (.084, upper[1] + .004), (.065, upper[1] + .023),
              (-.063, upper[1] + .023)], _tint((239, 221, 203), shade))
    if scene.challenge == "glasses":
        frame = _tint((48, 46, 50), shade)
        for sign in (-1, 1):
            eye_x = sign * .206 * identity.eye_distance
            line(_ellipse_points(eye_x, -.121, .137, .091, depth=.195) +
                 [(eye_x + .137, -.121, .195)], frame, .011)
            line([(eye_x + sign * .133, -.132), (sign * .401, -.16, .06)], frame, .013)
        line([(-.079, -.135, .204), (0, -.161, .213), (.079, -.135, .204)], frame, .010)

    landmarks = {name: project(*point) for name, point in lm.items()}
    baseline = {name: project(*point) for name, point in _landmarks(identity, _action("neutral", scene.challenge, 1.0)).items()}
    return landmarks, baseline


def _patch_for_region(landmarks, region, size):
    points = [point for name, point in landmarks.items() if region.rstrip("s") in name]
    xs, ys = zip(*points)
    pad = size * .033
    return (min(xs) - pad, min(ys) - pad, max(xs) + pad, max(ys) + pad)


def _render(scene, identity, secondary, label, reason, pixels, strength, forced_weak=False):
    size = pixels * 2
    image = _background(scene, size)
    rng = random.Random(_stable_seed(scene.seed, "quality"))
    actual = "mixed" if reason == "mixed_actions" else "neutral" if label == "unknown" else label
    action = _action(actual, scene.challenge, .10 if forced_weak else strength)
    projected, baseline, faces, blur, occlusion = {}, {}, [], 0.0, None
    if reason != "no_face":
        if reason == "multiple_faces":
            a = replace(scene, cx=.30, cy=.53, zoom=.49)
            b = replace(scene, cx=.74, cy=.51, zoom=.42, yaw=-scene.yaw)
            _draw_face(image, b, secondary, _action("neutral", scene.challenge, 1.0))
            projected, baseline = _draw_face(image, a, identity, action)
            faces = [identity.subject, secondary.subject]
        else:
            projected, baseline = _draw_face(image, scene, identity, action)
            faces = [identity.subject]
        if reason == "occlusion":
            region = rng.choice(REGIONS)
            occlusion = _patch_for_region(projected, region, size)
            draw = ImageDraw.Draw(image)
            color = rng.choice(((26, 32, 43), (194, 176, 159), (89, 108, 130)))
            draw.rounded_rectangle(occlusion, radius=size // 75, fill=color)
            draw.line((occlusion[0] + 3, occlusion[1] + size * .012, occlusion[2] - 3,
                       occlusion[1] + size * .012), fill=_tint(color, .8), width=max(1, size // 150))
        if reason == "blur":
            blur = size * rng.uniform(.051, .068)
            image = image.filter(ImageFilter.GaussianBlur(blur))
    if scene.style == "soft" and blur == 0:
        image = image.filter(ImageFilter.GaussianBlur(size * .0019))
    image = image.resize((pixels, pixels), Image.Resampling.LANCZOS)
    evidence = {
        "projected": {name: [round(x / 2, 3), round(y / 2, 3)] for name, (x, y) in projected.items()},
        "neutral_reference": {name: [round(x / 2, 3), round(y / 2, 3)] for name, (x, y) in baseline.items()},
        "faces": faces,
        "occlusion_box": [round(value / 2, 3) for value in occlusion] if occlusion else None,
        "blur_radius_px": round(blur / 2, 3),
        "action_parameters": {name: round(value, 5) for name, value in action.items()},
    }
    return image, evidence


def _within(point, box):
    x, y = point
    left, top, right, bottom = box
    return left <= x <= right and top <= y <= bottom


def _distance(a, b):
    return math.hypot(a[0] - b[0], a[1] - b[1])


def _verify(evidence, pixels):
    """Infer a label from drawn geometry and occlusion, without the target label."""
    faces = evidence["faces"]
    if len(faces) != 1:
        return "unknown", "no_face" if not faces else "multiple_faces", {}, []
    if evidence["blur_radius_px"] >= pixels * .045:
        return "unknown", "blur", {}, []
    lm, reference = evidence["projected"], evidence["neutral_reference"]
    box = evidence["occlusion_box"]
    visible = [region for region in REGIONS if all(
        _within(point, (2, 2, pixels - 2, pixels - 2)) and (box is None or not _within(point, box))
        for key, point in lm.items() if region.rstrip("s") in key
    )]
    if len(visible) != len(REGIONS):
        return "unknown", "occlusion" if box else "out_of_frame", {}, visible

    sides = ("left", "right")
    brow_span = _distance(lm["left_brow_inner"], lm["right_brow_inner"])
    reference_span = _distance(reference["left_brow_inner"], reference["right_brow_inner"])
    mouth_corner_change = sum(reference[f"{side}_mouth_corner"][1] - lm[f"{side}_mouth_corner"][1]
                              for side in sides) / 2
    eye_change = min(_distance(lm[f"{side}_eye_upper"], lm[f"{side}_eye_lower"]) /
                     _distance(reference[f"{side}_eye_upper"], reference[f"{side}_eye_lower"]) for side in sides)
    mouth_gap = _distance(lm["mouth_upper"], lm["mouth_lower"]) / pixels
    traits = {
        "smile_lift": round(mouth_corner_change / pixels, 4),
        "brow_inner_contraction": round(1 - brow_span / reference_span, 4),
        "eye_open_ratio": round(eye_change, 4),
        "mouth_gap": round(mouth_gap, 4),
    }
    actions = []
    if traits["smile_lift"] >= .036:
        actions.append("smile")
    if traits["brow_inner_contraction"] >= .23:
        actions.append("brow_furrow")
    if traits["eye_open_ratio"] >= 1.6 and traits["mouth_gap"] >= .045:
        actions.append("surprise")
    if len(actions) > 1:
        return "unknown", "mixed_actions", traits, visible
    return actions[0] if actions else "neutral", None, traits, visible


def _image_bytes(image):
    stream = BytesIO()
    image.save(stream, format="JPEG", quality=91, subsampling=0, optimize=False)
    return stream.getvalue()


def _dhash(image):
    gray = image.convert("L").resize((17, 17), Image.Resampling.LANCZOS)
    pixels = gray.tobytes()
    result = 0
    for y in range(16):
        for x in range(16):
            i = y * 17 + x
            result = result * 2 + (pixels[i] > pixels[i + 1])
            result = result * 2 + (pixels[i] > pixels[i + 17])
    return int(result)


class _FingerprintIndex:
    def __init__(self, ledgers):
        self.exact = set()
        self.near = []
        self.added = []
        for ledger in ledgers:
            for digest, fingerprint in json.loads(ledger.read_text(encoding="utf-8")):
                self.exact.add(digest)
                self.near.append(int(fingerprint, 16))

    def check(self, candidates):
        for index, (digest, normal, mirror, label) in enumerate(candidates):
            if digest in self.exact:
                return "duplicate_sha256"
            if any(min((normal ^ old).bit_count(), (mirror ^ old).bit_count()) <= 4 for old in self.near):
                return "near_duplicate"
            for other_digest, other_normal, _, other_label in candidates[:index]:
                if digest == other_digest:
                    return "duplicate_sha256"
                if label == other_label and min((normal ^ other_normal).bit_count(), (mirror ^ other_normal).bit_count()) <= 4:
                    return "near_duplicate"
        return None

    def add(self, candidates):
        for digest, normal, _, _ in candidates:
            self.exact.add(digest)
            self.near.append(normal)
            self.added.append((digest, f"{normal:0128x}"))


def _difficulty(scene, reason):
    stressors = int(scene.pose != "frontal") + int(scene.light != "even") + int(scene.challenge != "plain")
    stressors += int(reason is not None)
    return ("easy", "medium", "hard")[min(2, stressors)]


class _Batch:
    def __init__(self, stage, relative, split, name, identities, seed, size, fingerprints):
        self.stage = stage
        self.relative = relative
        self.split = split
        self.name = name
        self.rng = random.Random(_stable_seed(seed, name))
        self.identities = list(identities)
        self.rng.shuffle(self.identities)
        self.primary = cycle(self.identities)
        self.size = size
        self.fingerprints = fingerprints
        self.rows = []
        self.failures = []
        self.failure_counts = Counter()
        self.pair_number = 0
        self.unknown_count = 0
        self.image_dir = Path("images") / split
        (stage / self.image_dir).mkdir(parents=True, exist_ok=True)

    def _make(self, scene, identity, secondary, target, reason, sample_id, pair_id, pair_kind, hard_source, weak=False):
        strength = random.Random(_stable_seed(scene.seed, target, "strength")).uniform(.90, 1.13)
        image, evidence = _render(scene, identity, secondary, target, reason, self.size, strength, weak)
        verified, observed_reason, traits, visible = _verify(evidence, self.size)
        passed = verified == target and observed_reason == reason
        encoded = _image_bytes(image)
        with Image.open(BytesIO(encoded)) as jpeg:
            fingerprint = _dhash(jpeg)
            mirror = _dhash(ImageOps.mirror(jpeg))
        digest = sha256(encoded).hexdigest()
        file = self.image_dir / f"{sample_id}.jpg"
        row = {
            "id": sample_id, "split": self.split, "subject": identity.subject, "mesh_group": identity.mesh_group,
            "texture_group": identity.texture_group, "pair": pair_id, "pair_kind": pair_kind,
            "image": (self.relative / file).as_posix(), "source": "renderer", "seed": scene.seed,
            "renderer_version": RENDERER_VERSION, "size": self.size, "style": scene.style,
            "pose": scene.pose, "light": scene.light, "challenge": scene.challenge, "condition": scene.condition,
            "difficulty": _difficulty(scene, reason), "target": target, "verified_label": verified,
            "unknown_reason": observed_reason, "target_unknown_reason": reason,
            "qc": "pass" if passed else "fail", "visibility": visible, "measurements": traits,
            "evidence": evidence, "scene": asdict(scene), "hard_source": hard_source,
            "sha256": digest, "fingerprint": f"{fingerprint:0128x}",
        }
        return row, file, encoded, (digest, fingerprint, mirror, verified)

    def _record_failure(self, candidate, reason, attempt, save_image=True):
        row, file, encoded, _ = candidate
        self.failure_counts[reason] += 1
        if len(self.failures) >= 30:
            return
        row.update(qc="fail", qc_reason=reason)
        if save_image:
            file = Path("rejected") / self.split / f"{file.stem}-try{attempt}.jpg"
            (self.stage / file.parent).mkdir(parents=True, exist_ok=True)
            (self.stage / file).write_bytes(encoded)
            row["image"] = (self.relative / file).as_posix()
        else:
            row["image"] = None
        self.failures.append(row)

    def _test_weak_example(self):
        identity = self.identities[0]
        seed = _stable_seed(self.name, self.size, "weak-brow-qc-example")
        scene = _scene(seed, TRAIN_STYLES[0], "frontal/even/plain")
        example = self._make(scene, identity, None, "brow_furrow", None, f"{self.name}-qc-weak",
                             None, "qc_example", None, weak=True)
        if example[0]["qc"] != "fail":
            raise RuntimeError("验题器未拒绝眉部动作幅度不足的自检样本")
        self._record_failure(example, "weak_brow_check", 0)

    def group(self, labels, *, condition=None, pose_control=False, hard_source=None, held_out=False):
        self.pair_number += 1
        pair_id = f"{self.name}-{self.pair_number:05d}"
        identity = next(self.primary)
        secondary = self.identities[(self.identities.index(identity) + 1) % len(self.identities)]
        reasons = []
        for label in labels:
            if label == "unknown":
                reasons.append(UNKNOWN_REASONS[self.unknown_count % len(UNKNOWN_REASONS)])
                self.unknown_count += 1
            else:
                reasons.append(None)
        for attempt in range(1, 81):
            scene = _scene(self.rng.getrandbits(64), HELD_OUT_STYLE if held_out else self.rng.choice(TRAIN_STYLES), condition)
            scenes = [scene] * len(labels)
            if pose_control:
                # Keep the camera subject, framing, and background seed fixed.
                if self.pair_number % 2:
                    other_light = self.rng.choice([light for light in LIGHTS if light != scene.light])
                    scenes[1] = replace(scene, light=other_light)
                else:
                    other_pose = self.rng.choice([pose for pose in POSES if pose != scene.pose])
                    variant = _scene(scene.seed, scene.style, f"{other_pose}/{scene.light}/{scene.challenge}")
                    scenes[1] = replace(scene, pose=other_pose, pitch=variant.pitch, yaw=variant.yaw)
            kind = "condition" if pose_control else "action" if len(labels) == 2 else "single"
            candidates = [self._make(a_scene, identity, secondary, label, reason,
                                     f"{pair_id}-{index}", pair_id, kind, hard_source)
                          for index, (a_scene, label, reason) in enumerate(zip(scenes, labels, reasons), 1)]
            invalid = [candidate for candidate in candidates if candidate[0]["qc"] != "pass"]
            if invalid:
                for candidate in invalid:
                    self._record_failure(candidate, "geometry_or_visibility_mismatch", attempt)
                continue
            fingerprint_candidates = [candidate[3] for candidate in candidates]
            duplicate_reason = self.fingerprints.check(fingerprint_candidates)
            if duplicate_reason:
                self._record_failure(candidates[-1], duplicate_reason, attempt, save_image=False)
                continue
            for row, file, blob, _ in candidates:
                (self.stage / file).write_bytes(blob)
                self.rows.append(row)
            self.fingerprints.add(fingerprint_candidates)
            return
        raise RuntimeError(f"{pair_id} 连续 80 次验题失败: {dict(self.failure_counts)}")

    def random_groups(self, counts, held_out=False):
        remaining = Counter(counts)
        while remaining.total() > 0:
            # Prefer two contrasting labels at one condition, with regular
            # same-action pose/lighting controls among independently known actions.
            ranked = sorted((label for label in LABELS if remaining[label] > 0),
                            key=lambda label: (-remaining[label], self.rng.random()))
            label = ranked[0]
            pose_control = self.pair_number % 5 == 4 and remaining[label] >= 2 and label != "unknown"
            labels = (label, label) if pose_control else tuple(ranked[:2])
            self.group(labels, pose_control=pose_control, held_out=held_out)
            remaining.subtract(labels)

    def audit(self):
        buckets = defaultdict(list)
        for row in self.rows:
            buckets[(row["verified_label"], row["difficulty"])].append(row)
        for bucket in buckets.values():
            self.rng.shuffle(bucket)
        chosen = []
        while buckets and len(chosen) < 50:
            for key in sorted(buckets):
                chosen.append(buckets[key].pop())
                if not buckets[key]:
                    del buckets[key]
                if len(chosen) == 50:
                    break
        _write_jsonl(self.stage / f"{self.split}-review.jsonl", chosen)
        _write_jsonl(self.stage / f"{self.split}-rejected.jsonl", self.failures)
        _write_json(self.stage / f"{self.split}-qc.json", {
            "verified_labels": dict(Counter(row["verified_label"] for row in self.rows)),
            "unknown_reasons": dict(Counter(row["unknown_reason"] for row in self.rows if row["unknown_reason"])),
            "pair_kinds": dict(Counter(row["pair_kind"] for row in self.rows)),
            "styles": dict(Counter(row["style"] for row in self.rows)),
            "rejections": dict(self.failure_counts), "review_count": len(chosen), "human_review": "pending",
        })


def _validate_layout(counts, identity_counts, size):
    if set(counts) != set(DEFAULT_COUNTS) or set(identity_counts) != set(DEFAULT_IDENTITIES):
        raise ValueError("集合配置必须包括 train、dev、calibration、test")
    if any(type(count) is not int or count < 1 for count in counts.values()):
        raise ValueError("每个集合的单类样本数必须为正整数")
    if any(type(count) is not int or count < 2 for count in identity_counts.values()):
        raise ValueError("每个集合至少需要两个人脸原型")
    if type(size) is not int or not 128 <= size <= 768:
        raise ValueError("合成图片边长须为 128 至 768 像素")


def generate_initial(root, seed, size=256, counts=None, identities=None):
    """Generate and atomically freeze all splits. Counts are per label per split."""
    root = Path(root)
    counts = dict(DEFAULT_COUNTS if counts is None else counts)
    identities = dict(DEFAULT_IDENTITIES if identities is None else identities)
    _validate_layout(counts, identities, size)
    root.mkdir(parents=True, exist_ok=True)
    final = root / "initial"
    settings = {
        "seed": seed, "size": size, "renderer_version": RENDERER_VERSION,
        "counts_per_label": counts, "identity_counts": identities,
        "held_out_style": HELD_OUT_STYLE, "labels": list(LABELS),
    }
    if final.exists():
        _check_settings(final, "dataset.json", settings)
        return {split: load_manifest(final / f"{split}.jsonl") for split in DEFAULT_COUNTS}
    fingerprints = _FingerprintIndex([])
    pools = {split: [_identity(split, i + 1, seed) for i in range(identities[split])] for split in counts}
    results = {}

    with TemporaryDirectory(prefix=".expr-initial-", dir=root) as temporary:
        stage = Path(temporary) / "initial"
        stage.mkdir()
        # Keep sealed data opaque to training by putting the train pool in its
        # own file. The aggregate freeze record contains only manifest digests.
        for split in DEFAULT_COUNTS:
            batch = _Batch(stage, Path("initial"), split, split + "-r0", pools[split], seed, size, fingerprints)
            batch._test_weak_example()
            held_out = max(1, counts[split] // 4) if split == "test" else 0
            batch.random_groups(dict.fromkeys(LABELS, counts[split] - held_out))
            if held_out:
                batch.random_groups(dict.fromkeys(LABELS, held_out), held_out=True)
            _write_jsonl(stage / f"{split}.jsonl", batch.rows)
            _write_json(stage / f"{split}-identities.json", [asdict(identity) for identity in pools[split]])
            batch.audit()
            results[split] = batch.rows
        _write_json(stage / "fingerprints.json", fingerprints.added)
        _write_json(stage / "dataset.json", {
            **settings,
            "sha256": {file.name: sha256(file.read_bytes()).hexdigest()
                       for file in sorted(stage.iterdir()) if file.is_file()},
        })
        try:
            stage.rename(final)
        except FileExistsError:
            _check_settings(final, "dataset.json", settings)
            return {split: load_manifest(final / f"{split}.jsonl") for split in DEFAULT_COUNTS}
    return results


def generate_round(root, seed, name, *, random_counts, hard_specs, size=256):
    """Render newly selected training scenes using only the frozen train identities."""
    root = Path(root)
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,47}", name):
        raise ValueError("轮次名称须由 ASCII 字母、数字、连字符或下划线组成")
    if (set(random_counts) - set(LABELS) or any(type(n) is not int or n < 0 for n in random_counts.values())
            or type(size) is not int or not 128 <= size <= 768):
        raise ValueError("随机类别配额或图像尺寸无效")
    hard_specs = list(hard_specs)
    for spec in hard_specs:
        truth, prediction = spec["truth"], spec["prediction"]
        if truth not in LABELS or prediction not in LABELS or truth == prediction:
            raise ValueError(f"难例标签对无效: {spec}")
        if type(spec["pairs"]) is not int or spec["pairs"] < 1:
            raise ValueError(f"难例配对数量无效: {spec}")
        _parse_condition(spec["condition"])

    relative = Path("rounds") / name
    final = root / relative
    settings = {
        "name": name, "seed": seed, "size": size, "renderer_version": RENDERER_VERSION,
        "random_counts": dict(random_counts), "hard_specs": hard_specs,
    }
    if final.exists():
        _check_settings(final, "round.json", settings)
        return load_manifest(final / "manifest.jsonl")
    final.parent.mkdir(exist_ok=True)
    initial = root / "initial"
    dataset = json.loads((initial / "dataset.json").read_text(encoding="utf-8"))
    train_pool = initial / "train-identities.json"
    _check_hashes(initial, {file: dataset["sha256"][file] for file in ("train-identities.json", "fingerprints.json")})
    if size != dataset["size"] or dataset["renderer_version"] != RENDERER_VERSION:
        raise ValueError("轮次的分辨率和渲染器版本须与初始集合一致")
    identities = [Identity(**row) for row in json.loads(train_pool.read_text(encoding="utf-8"))]
    fingerprints = _FingerprintIndex([initial / "fingerprints.json", *sorted(final.parent.glob("*/fingerprints.json"))])
    with TemporaryDirectory(prefix=".expr-round-", dir=final.parent) as temporary:
        stage = Path(temporary) / name
        stage.mkdir()
        batch = _Batch(stage, relative, "train", name, identities, seed, size, fingerprints)
        batch._test_weak_example()
        for spec in hard_specs:
            for _ in range(spec["pairs"]):
                batch.group((spec["truth"], spec["prediction"]), condition=spec["condition"], hard_source=spec)
        batch.random_groups(dict(random_counts))
        _write_jsonl(stage / "manifest.jsonl", batch.rows)
        _write_json(stage / "fingerprints.json", fingerprints.added)
        batch.audit()
        _write_json(stage / "round.json", {
            **settings,
            "sha256": {file.name: sha256(file.read_bytes()).hexdigest()
                       for file in sorted(stage.iterdir()) if file.is_file()},
        })
        try:
            stage.rename(final)
        except FileExistsError:
            _check_settings(final, "round.json", settings)
            return load_manifest(final / "manifest.jsonl")
    return batch.rows
