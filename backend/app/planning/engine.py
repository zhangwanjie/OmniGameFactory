"""Pure host-owned state machine. Never executes questionnaire expressions."""
import copy
import math
from datetime import datetime, timezone
from uuid import uuid4

from jsonschema import Draft202012Validator

from app.planning.catalog import PlanningError, canonical, digest


def now():
    return datetime.now(timezone.utc).isoformat()


def matches(rule, answers):
    key, op, expected = rule["question_id"], rule["operator"], rule["value"]
    if op == "answered":
        return (key in answers) == expected
    if key not in answers:
        return False
    value = answers[key]
    if op == "eq":
        return canonical(value) == canonical(expected)
    if op == "not_eq":
        return canonical(value) != canonical(expected)
    if op == "in":
        return any(canonical(value) == canonical(item) for item in expected)
    raise PlanningError("不支持的条件操作符")


def path_for(definition, answers):
    questions = {q["question_id"]: q for q in definition["questions"]}
    node, path = definition["entry_question_id"], []
    effective = {q["question_id"]: q["default_value"] for q in questions.values()
                 if q["default_value"] is not None}
    effective.update(answers)
    while node not in definition["terminal_nodes"]:
        if node in path or node not in questions:
            raise PlanningError("问卷路径不合法")
        path.append(node)
        q = questions[node]
        node = next((r["next_question"] for r in q["conditional_rules"]
                     if matches(r["when"], effective)), q["next_question"])
    return path


def _json_limits(value, depth=0):
    if depth > 12:
        raise PlanningError("答案嵌套过深")
    if isinstance(value, float) and not math.isfinite(value):
        raise PlanningError("答案数值必须有限")
    if isinstance(value, dict):
        for v in value.values():
            _json_limits(v, depth + 1)
    if isinstance(value, list):
        for v in value:
            _json_limits(v, depth + 1)


def validate_answer(q, value, answers, policy):
    _json_limits(value)
    if len(canonical(value).encode("utf-8")) > 8192:
        raise PlanningError("答案过长")
    kind = q["input_type"]
    schema = q["answer_schema"]
    errors = sorted(Draft202012Validator(schema).iter_errors(value), key=lambda e: str(e.path))
    if errors:
        raise PlanningError("答案不符合题目约束：" + q["question_id"])
    if kind == "text" and (not isinstance(value, str) or not value.strip()):
        raise PlanningError("请填写有效文字")
    if kind in ("single_choice", "multiple_choice"):
        values = value if kind == "multiple_choice" else [value]
        if kind == "multiple_choice" and not isinstance(value, list):
            raise PlanningError("多选答案必须为数组")
        if len({canonical(v) for v in values}) != len(values):
            raise PlanningError("多选答案不能重复")
        options = {canonical(o["value"]) for o in q["options"]}
        for v in values:
            if canonical(v) not in options:
                if not q["allow_custom_input"] or not isinstance(v, str) or not v.strip():
                    raise PlanningError("选项不存在")
            disabled = policy.get("disabled_options", {}).get(q["question_id"], {})
            if isinstance(v, str) and v in disabled:
                raise PlanningError(disabled[v])
    if kind == "number" and (isinstance(value, bool) or not isinstance(value, (int, float))):
        raise PlanningError("请输入数值")
    if kind in ("image_reference", "asset_selection"):
        key = "reference_id" if kind == "image_reference" else "asset_id"
        items = policy.get("reference_catalog" if kind == "image_reference" else "asset_catalog", [])
        if not isinstance(value, dict) or value.get(key) not in [item[key] for item in items]:
            raise PlanningError("只能选择主机登记的参考或素材")
    max_length = q["validation_rules"].get("max_length")
    if max_length and isinstance(value, str) and len(value) > max_length:
        raise PlanningError("答案超过最大长度")
    effective = {**answers, q["question_id"]: value}
    for constraint in q["validation_rules"].get("cross_answer_constraints", []):
        if matches(constraint["when"], effective) and not matches(constraint["requires"], effective):
            raise PlanningError(constraint["error"])


def new_session(envelope):
    d = envelope["definition"]
    stamp = now()
    return {"session_id": str(uuid4()), "genre_id": d["genre_id"],
            "questionnaire_id": d["questionnaire_id"],
            "questionnaire_version": envelope["questionnaire_version"],
            "definition_sha256": envelope["definition_sha256"],
            "answers": {}, "answered_questions": [], "current_question_id": d["entry_question_id"],
            "completion_status": "in_progress", "created_at": stamp, "updated_at": stamp,
            "revision": 0, "answer_history": [], "invalidated_questions": [],
            "production_enabled": False}


def view(state, definition):
    result = copy.deepcopy(state)
    path = path_for(definition, state["answers"])
    result["active_path"] = path
    result["answered_questions"] = [key for key in path if key in state["answers"]]
    result["progress"] = {"answered": len(result["answered_questions"]), "total": len(path)}
    result["missing_required"] = [q["question_id"] for q in definition["questions"]
                                  if q["question_id"] in path and q["required"]
                                  and q["question_id"] not in state["answers"]]
    return result


def transition(state, envelope, action, question_id=None, value=None):
    d, policy = envelope["definition"], envelope["runtime_policy"]
    if state["definition_sha256"] != digest(d) or state["definition_sha256"] != envelope["definition_sha256"]:
        raise PlanningError("问卷快照摘要冲突", 409)
    s = copy.deepcopy(state)
    questions = {q["question_id"]: q for q in d["questions"]}
    path = path_for(d, s["answers"])
    s["invalidated_questions"] = []
    if action in ("answer", "navigate"):
        if question_id not in questions:
            raise PlanningError("问题不存在")
        if question_id not in path:
            raise PlanningError("问题不属于当前有效分支")
        # A user may revisit an answered question, or advance only past answered required nodes.
        previous = path[:path.index(question_id)]
        if any(questions[k]["required"] and k not in s["answers"] for k in previous):
            raise PlanningError("请先完成前面的必填问题")
    if action == "answer":
        validate_answer(questions[question_id], value, s["answers"], policy)
        changed = question_id not in s["answers"] or canonical(s["answers"][question_id]) != canonical(value)
        if changed:
            affected = {question_id}
            while True:
                more = {k for k, q in questions.items() if set(q["depends_on"]) & affected}
                if more <= affected:
                    break
                affected |= more
            s["answers"][question_id] = copy.deepcopy(value)
            reachable = path_for(d, s["answers"])
            for key in list(s["answers"]):
                if key != question_id and (key in affected or key not in reachable):
                    s["answer_history"].append({"question_id": key, "value": s["answers"].pop(key),
                                                 "reason": "dependency_or_branch_invalidated", "at": now()})
                    s["invalidated_questions"].append(key)
            # Recheck cross-answer constraints on preserved answers to a fixed point.
            for _ in range(len(questions)):
                removed = False
                for key in list(s["answers"]):
                    try:
                        validate_answer(questions[key], s["answers"][key], s["answers"], policy)
                    except PlanningError:
                        s["answer_history"].append({"question_id": key, "value": s["answers"].pop(key),
                                                     "reason": "constraint_invalidated", "at": now()})
                        s["invalidated_questions"].append(key)
                        removed = True
                if not removed:
                    break
            s["answer_history"].append({"question_id": question_id, "value": copy.deepcopy(value),
                                         "reason": "user_answer", "at": now()})
            s["completion_status"] = "in_progress"
        path = path_for(d, s["answers"])
        missing = [k for k in path if k not in s["answers"]]
        after = path[path.index(question_id) + 1:]
        s["current_question_id"] = next((k for k in after if k not in s["answers"]),
                                         missing[0] if missing else "review")
    elif action == "navigate":
        s["current_question_id"] = question_id
    elif action == "review":
        if view(s, d)["missing_required"]:
            raise PlanningError("仍有必填问题未完成")
        s["current_question_id"] = "review"
    elif action == "complete":
        if view(s, d)["missing_required"]:
            raise PlanningError("仍有必填问题未完成")
        s["completion_status"], s["current_question_id"] = "completed", "review"
    elif action != "save":
        raise PlanningError("操作不支持")
    s["revision"] += 1
    s["updated_at"] = now()
    s["answered_questions"] = view(s, d)["answered_questions"]
    return s
