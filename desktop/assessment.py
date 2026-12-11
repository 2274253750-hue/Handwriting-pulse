"""教师端本机学习评测档案。平板只提交当前作答，报告只供教师端读取。"""

import base64
import hashlib
import json
import sqlite3
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

from profiles import InputError
from question_ocr import decode_question_image


SUBMISSION_BYTES = 32 * 1024 * 1024
METRICS = ("K1", "K2", "K3", "M1", "M2", "M3", "M4", "R1", "R2", "R3")
EVENT_NAMES = {"hint": "实际展示的提示", "question": "学生发出的提问",
               "reply": "实际展示的老师回复", "action": "学生操作记录"}
SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (name TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS students (id TEXT PRIMARY KEY, name TEXT NOT NULL UNIQUE);
CREATE TABLE IF NOT EXISTS goals (id TEXT PRIMARY KEY, name TEXT NOT NULL UNIQUE);
CREATE TABLE IF NOT EXISTS tasks (
    id TEXT PRIMARY KEY, student TEXT NOT NULL, data TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS attempts (
    id TEXT PRIMARY KEY, student TEXT NOT NULL, task TEXT, submitted INTEGER NOT NULL,
    digest TEXT NOT NULL, data TEXT NOT NULL, labels TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS attempt_task ON attempts(task);
CREATE TABLE IF NOT EXISTS assets (id TEXT PRIMARY KEY, jpeg BLOB NOT NULL);
CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY, fingerprint TEXT NOT NULL, student TEXT NOT NULL, goal TEXT NOT NULL,
    created INTEGER NOT NULL, status TEXT NOT NULL, error TEXT NOT NULL DEFAULT '',
    material TEXT NOT NULL, images TEXT NOT NULL, report TEXT, receipt TEXT, markdown TEXT);
CREATE INDEX IF NOT EXISTS job_fingerprint ON jobs(fingerprint);
"""


def _json(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def _text(value, label, limit, *, required=False):
    if not isinstance(value, str) or len(value) > limit or (required and not value.strip()):
        raise InputError(f"{label}为空或过长。")
    return value.strip()


def _now():
    return int(time.time() * 1000)


def _identity(value):
    if not isinstance(value, str) or not 1 <= len(value) <= 96 or not value.isascii() or not all(
            c.isalnum() or c in ":_-" for c in value):
        raise InputError("档案、任务或作答编号无效。")
    return value


def _mode(value):
    if value not in ("independent", "assisted"):
        raise InputError("请选择独立作答或辅助练习。")
    return value


def _labels(body):
    metrics = body.get("metrics")
    if (not isinstance(metrics, list) or not metrics or any(m not in METRICS for m in metrics)
            or len(set(metrics)) != len(metrics)):
        raise InputError("请选择有效且不重复的评分指标。")
    labels = {"goalId": _identity(body.get("goalId")), "metrics": [m for m in METRICS if m in metrics],
              "criteria": _text(body.get("criteria", ""), "题目判据", 8000),
              "phase": _text(body.get("phase", ""), "阶段", 80, required=True)}
    for field in ("unseen", "comparable"):
        flag = body.get(field)
        if flag is not None and type(flag) is not bool:
            raise InputError("未见新题和任务等值性应为是、否或未知。")
        labels[field] = flag
    return labels


def _get(db, table, identity):
    row = db.execute(f"SELECT * FROM {table} WHERE id=?", (_identity(identity),)).fetchone()
    if row is None:
        raise InputError("未找到指定的档案或任务，请刷新后重试。")
    return row


def _job_summary(row):
    return {"id": row["id"], "studentId": row["student"], "goalId": row["goal"], "status": row["status"],
            "error": row["error"], "createdAt": row["created"]}


def _attempt_material(identity, data, labels, images):
    evidence = []

    def add(label, source, text, photo=None):
        key = f"{identity}-{label}"
        evidence.append({"编号": key, "来源": source, "内容": text})
        if photo:
            images[key] = photo

    if data["questionImage"]:
        add("Q", "题目原图", "学生作答所依据的题目图片。", data["questionImage"])
    for event in data["events"]:
        kind, seq = event["kind"], event["seq"]
        source = EVENT_NAMES[kind] + (" · " + event["source"] if event["source"] else "")
        before = kind in ("hint", "reply") and "展示前草稿" in event["source"]
        if before and event["image"]:
            add(f"E{seq}-IMG", "实际展示前冻结的学生草稿", f"草稿冻结在事件 {seq} 的文字可见之前。", event["image"])
        add(f"E{seq}", source, event["text"])
        if not before and event["image"]:
            add(f"E{seq}-IMG", "事件对应的学生草稿",
                f"事件 {seq} 的画布快照。取图与该次操作或展示相邻，除非来源明确说明，不能断定笔画完成在展示前。"
                f"记录来源：{source}。", event["image"])
    if data["finalImage"]:
        add("FINAL", "学生最终提交的草稿", "封存作答时画布上的最终笔迹。", data["finalImage"])
    if data["method"]:
        add("METHOD", "学生提交的方法说明", data["method"])
    if data["reflection"]:
        add("REFLECT", "学生自愿提交的反思或自述", data["reflection"])

    if not data["helpComplete"]:
        help_note = "应用内帮助记录不完整，未记录部分的帮助情况未知（?）。不得从没有提示事件推定独立。"
    elif data["mode"] == "independent" and not any(e["kind"] in ("hint", "reply") for e in data["events"]):
        help_note = "本次使用独立测验模式，应用内帮助入口关闭，记录完整，未展示教学提示或回复。"
    else:
        help_note = "请依实际展示的提示、老师回复及学生证据的先后，逐步标注帮助。未确认的独立性记未知（?）。"

    flags = {True: "是", False: "否", None: "未知"}
    return {"编号": identity, "阶段": labels["phase"], "任务说明": data["question"] or "见本次题目原图",
            "题目判据": labels["criteria"] or "教师未另填本题判据，按评分卡与实际题意核对。",
            "指定指标": labels["metrics"], "是否未见新题": flags[labels["unseen"]],
            "与同目标任务等值": flags[labels["comparable"]], "帮助条件": help_note,
            "作答时间（Unix毫秒）": {"开始": data["startedAt"], "提交": data["submittedAt"]}, "证据": evidence}


class Assessment:
    def __init__(self, directory, grader=None):
        self.directory = Path(directory) / "学习评测"
        self.directory.mkdir(parents=True, exist_ok=True)
        self.database = self.directory / "档案.sqlite3"
        self.grader = grader
        self.lock = threading.RLock()
        self.worker = None
        self.closed = False
        if self.grader is None:
            self._grading().reset()
        with self.connection() as db:
            db.executescript(SCHEMA)
            db.execute("INSERT OR IGNORE INTO settings VALUES ('site',?)", (uuid.uuid4().hex,))
            db.execute("UPDATE jobs SET status='interrupted',error='上次教师端关闭，任务中断，可手动重试。' "
                       "WHERE status IN ('queued','running')")

    @contextmanager
    def connection(self):
        db = sqlite3.connect(self.database, timeout=15)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def _grading(self):
        if self.grader is None:
            import assessment_grader
            self.grader = assessment_grader
        return self.grader

    def create_profile(self, table, body):
        name = _text(body.get("name"), "学生代号" if table == "students" else "学习目标", 120, required=True)
        with self.lock, self.connection() as db:
            db.execute(f"INSERT OR IGNORE INTO {table}(id,name) VALUES(?,?)", (uuid.uuid4().hex, name))
            row = dict(db.execute(f"SELECT * FROM {table} WHERE name=?", (name,)).fetchone())
            if table == "students":
                db.execute("INSERT OR IGNORE INTO settings VALUES('active',?)", (row["id"],))
            return row

    def select(self, body):
        with self.lock, self.connection() as db:
            student = _get(db, "students", body.get("studentId"))
            db.execute("INSERT OR REPLACE INTO settings VALUES('active',?)", (student["id"],))
            return {"activeStudentId": student["id"]}

    def task(self, body):
        labels = _labels(body)
        task = {**labels, "id": uuid.uuid4().hex, "studentId": _identity(body.get("studentId")),
                "question": _text(body.get("question"), "任务题目", 16000, required=True), "mode": _mode(body.get("mode"))}
        with self.lock, self.connection() as db:
            _get(db, "goals", task["goalId"])
            _get(db, "students", task["studentId"])
            db.execute("INSERT INTO tasks VALUES(?,?,?)", (task["id"], task["studentId"], _json(task)))
        return task

    def inbox(self):
        with self.lock, self.connection() as db:
            settings = dict(db.execute("SELECT name,value FROM settings"))
            student_id = settings.get("active")
            student = dict(_get(db, "students", student_id)) if student_id else None
            tasks = db.execute("SELECT data FROM tasks t WHERE student=? AND NOT EXISTS "
                               "(SELECT 1 FROM attempts a WHERE a.task=t.id) ORDER BY rowid DESC", (student_id,))
            return {"siteId": settings["site"], "student": student, "tasks": [json.loads(r[0]) for r in tasks]}

    def state(self):
        with self.lock, self.connection() as db:
            settings = dict(db.execute("SELECT name,value FROM settings"))
            attempts = []
            for row in db.execute("SELECT id,student,task,submitted,data,labels FROM attempts ORDER BY submitted DESC,rowid DESC"):
                data, labels = json.loads(row["data"]), json.loads(row["labels"])
                attempts.append({"id": row["id"], "studentId": row["student"], "taskId": row["task"],
                                 "mode": data["mode"], "question": data["question"], "submittedAt": row["submitted"], **labels})
            return {"activeStudentId": settings.get("active"), "students": [dict(r) for r in db.execute("SELECT * FROM students")],
                    "goals": [dict(r) for r in db.execute("SELECT * FROM goals")],
                    "tasks": [json.loads(r[0]) for r in db.execute("SELECT data FROM tasks ORDER BY rowid DESC")],
                    "attempts": attempts, "jobs": [_job_summary(r) for r in db.execute(
                        "SELECT id,student,goal,created,status,error FROM jobs ORDER BY created DESC,rowid DESC")]}

    def submit(self, body):
        identity = _identity(body.get("attemptId"))
        student = _identity(body.get("studentId"))
        site = _identity(body.get("siteId"))
        task = body.get("taskId")
        if task is not None:
            task = _identity(task)
        mode = _mode(body.get("mode"))
        started, submitted = body.get("startedAt"), body.get("submittedAt")
        if (type(started) is not int or type(submitted) is not int
                or not 0 < started <= submitted <= 9_007_199_254_740_991):
            raise InputError("作答的开始和提交时间无效。")
        events, complete = body.get("events"), body.get("helpComplete")
        if not isinstance(events, list) or len(events) > 1024 or type(complete) is not bool:
            raise InputError("作答事件或帮助记录状态无效。")
        receipt = {"attemptId": identity, "status": "received"}
        # 保留客户端封存内容的指纹，包括同编号冲突检测；未知字段不进入档案或模型。
        try:
            fingerprint = hashlib.sha256(json.dumps(body, sort_keys=True, ensure_ascii=False,
                                                     separators=(",", ":"), allow_nan=False).encode()).hexdigest()
        except (TypeError, ValueError, UnicodeError):
            raise InputError("作答包含无效数据。") from None
        with self.lock, self.connection() as db:
            settings = dict(db.execute("SELECT name,value FROM settings"))
            if site != settings["site"]:
                raise InputError("请连接作答开始时绑定的教师电脑，再重试这份作答。")
            # 封存的作答固定归属于开始时的学生；另一位学生随后使用同一平板不改变其归属。
            _get(db, "students", student)
            previous = db.execute("SELECT digest FROM attempts WHERE id=?", (identity,)).fetchone()
            if previous:
                if previous[0] != fingerprint:
                    raise InputError("此编号已接收过不同的作答，请保留本机材料供核对。")
                return receipt
            labels = {"goalId": None, "metrics": [], "criteria": "", "phase": "", "unseen": None, "comparable": None}
            if task is not None:
                assigned = json.loads(_get(db, "tasks", task)["data"])
                if assigned["studentId"] != student or assigned["mode"] != mode:
                    raise InputError("作答与布置任务的学生或帮助模式不一致。")
                labels = {k: assigned[k] for k in labels}

            def save_image(value):
                if value in (None, ""):
                    return None
                data = decode_question_image(value)
                key = hashlib.sha256(data).hexdigest()
                db.execute("INSERT OR IGNORE INTO assets VALUES(?,?)", (key, data))
                return key

            question = _text(body.get("question", ""), "题干", 16000)
            photo = save_image(body.get("questionImage"))
            if not question and not photo:
                raise InputError("作答须包含题干或原题图片。")
            data = {"mode": mode, "question": question, "questionImage": photo,
                    "startedAt": started, "submittedAt": submitted,
                    "finalImage": save_image(body.get("finalImage")),
                    "method": _text(body.get("method", ""), "方法说明", 16000),
                    "reflection": _text(body.get("reflection", ""), "学生自述", 16000), "events": []}
            previous_seq = 0
            for item in events:
                if not isinstance(item, dict):
                    raise InputError("作答事件无效。")
                seq, kind = item.get("seq"), item.get("kind")
                if type(seq) is not int or not previous_seq < seq <= 1000000 or kind not in tuple(EVENT_NAMES):
                    raise InputError("作答事件的顺序或类型无效。")
                complete = complete and seq == previous_seq + 1
                previous_seq = seq
                data["events"].append({"seq": seq, "kind": kind, "text": _text(item.get("text"), "事件内容", 16000, required=True),
                                       "source": _text(item.get("source", ""), "事件来源", 300),
                                       "image": save_image(item.get("image"))})
            data["helpComplete"] = complete
            db.execute("INSERT INTO attempts VALUES(?,?,?,?,?,?,?)",
                       (identity, student, task, submitted, fingerprint, _json(data), _json(labels)))
        return receipt

    def classify(self, body):
        labels = _labels(body)
        with self.lock, self.connection() as db:
            row = _get(db, "attempts", body.get("attemptId"))
            _get(db, "goals", labels["goalId"])
            db.execute("UPDATE attempts SET labels=? WHERE id=?", (_json(labels), row["id"]))
        return {"attemptId": row["id"], **labels}

    def _material(self, db, ids):
        if not isinstance(ids, list) or not 1 <= len(ids) <= 100:
            raise InputError("请选择 1～100 份同一学生、同一目标的作答。")
        ids = [_identity(i) for i in ids]
        if len(set(ids)) != len(ids):
            raise InputError("所选作答编号重复。")
        rows = sorted((_get(db, "attempts", i) for i in ids), key=lambda r: (r["submitted"], r["id"]))
        images, observed, attempts = {}, set(), []
        student = rows[0]["student"]
        goal = json.loads(rows[0]["labels"])["goalId"]
        if not goal:
            raise InputError("请先为各份作答归入学习目标。")
        for row in rows:
            labels = json.loads(row["labels"])
            if row["student"] != student or labels["goalId"] != goal:
                raise InputError("一次评估只能比较同一学生、同一学习目标的作答。")
            observed.update(labels["metrics"])
            attempts.append(_attempt_material(row["id"], json.loads(row["data"]), labels, images))
        case = {"学生": _get(db, "students", student)["name"], "目标": _get(db, "goals", goal)["name"],
                "指标": [m for m in METRICS if m in observed],
                "任务": "逐次题干见各次任务说明。按该次指定指标和实际展示机会取证，未测到或证据不足分别按评分卡判定。",
                "题目判据": "以各次教师判据和实际作答为准。未知的等值性、帮助或新题条件不得推定。",
                "作答": attempts}
        # 库中附件内容以哈希为键；生成摘要时不展开图片，记录仲裁后的原版评分卡。
        rubric = self._grading().rubric_hash()
        digest = hashlib.sha256(_json([student, goal, rubric, case, images]).encode()).hexdigest()
        return case, images, digest, student, goal

    def _images(self, db, refs):
        total = 0
        budget = 64 * 1024 * 1024
        images = {}
        for key, digest in refs.items():
            row = db.execute("SELECT jpeg FROM assets WHERE id=?", (digest,)).fetchone()
            if not row:
                raise InputError("本机有图片证据缺失，无法生成完整评测。")
            total += 4 * ((len(row[0]) + 2) // 3)
            if total > budget:
                raise InputError("所选作答的图片合计超过 64 MiB，请分批评估。")
            images[key] = base64.b64encode(row[0]).decode("ascii")
        return images

    def preview(self, body):
        with self.lock, self.connection() as db:
            case, refs, fingerprint, _, _ = self._material(db, body.get("attemptIds"))
            return {"case": case, "images": self._images(db, refs), "fingerprint": fingerprint}

    def grade(self, body):
        with self.lock, self.connection() as db:
            if self.closed:
                raise InputError("教师端正在关闭。")
            case, refs, digest, student, goal = self._material(db, body.get("attemptIds"))
            if body.get("fingerprint") != digest:
                raise InputError("作答或评分卡已变化，请重新预览后评分。")
            force = body.get("force", False)
            if type(force) is not bool:
                raise InputError("重新评分参数无效。")
            previous = db.execute("SELECT id,status FROM jobs WHERE fingerprint=? ORDER BY "
                                  "CASE WHEN status IN ('queued','running') THEN 0 WHEN status='completed' THEN 1 "
                                  "ELSE 2 END,rowid DESC LIMIT 1",
                                  (digest,)).fetchone()
            if previous and (not force or previous["status"] in ("queued", "running")):
                return dict(previous)
            job = uuid.uuid4().hex
            db.execute("INSERT INTO jobs(id,fingerprint,student,goal,created,status,material,images) "
                       "VALUES(?,?,?,?,?,'queued',?,?)", (job, digest, student, goal, _now(), _json(case), _json(refs)))
            db.commit()
            if self.worker is None:
                self.worker = threading.Thread(target=self._work, name="InkPulseAssessment", daemon=True)
                self.worker.start()
            return {"id": job, "status": "queued"}

    def _work(self):
        while True:
            with self.lock, self.connection() as db:
                row = db.execute("SELECT id,material,images FROM jobs WHERE status='queued' ORDER BY rowid LIMIT 1").fetchone()
                if self.closed or row is None:
                    self.worker = None
                    return
                db.execute("UPDATE jobs SET status='running' WHERE id=?", (row["id"],))
            try:
                with self.connection() as db:
                    images = self._images(db, json.loads(row["images"]))
                report, receipt, markdown = self._grading().grade(json.loads(row["material"]), images)
                with self.lock, self.connection() as db:
                    db.execute("UPDATE jobs SET status='completed',report=?,receipt=?,markdown=? "
                               "WHERE id=? AND status='running'", (_json(report), _json(receipt), markdown, row["id"]))
            except Exception as exc:
                with self.lock, self.connection() as db:
                    db.execute("UPDATE jobs SET status='failed',error=? WHERE id=? AND status='running'",
                               (str(exc)[:1800] or "评分未完成，请检查连接后手动重试。", row["id"]))

    def report(self, job):
        with self.lock, self.connection() as db:
            row = _get(db, "jobs", job)
            return {**_job_summary(row), "case": json.loads(row["material"]),
                    "report": json.loads(row["report"]) if row["report"] else None,
                    "receipt": json.loads(row["receipt"]) if row["receipt"] else None, "markdown": row["markdown"] or "",
                    "images": self._images(db, json.loads(row["images"]))}

    def close(self):
        with self.lock, self.connection() as db:
            self.closed = True
            db.execute("UPDATE jobs SET status='interrupted',error='教师端已关闭，请手动重试。' "
                       "WHERE status IN ('queued','running')")
            worker = self.worker
        if worker:
            self._grading().stop_all()
            worker.join(timeout=3)
