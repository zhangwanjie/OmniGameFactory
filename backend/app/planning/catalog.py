import copy
import hashlib
import json
from functools import lru_cache
from pathlib import Path

from jsonschema import Draft202012Validator

DATA = Path(__file__).parent / "resources"


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def digest(value):
    return hashlib.sha256(canonical(value).encode("utf-8")).hexdigest()


class PlanningError(ValueError):
    def __init__(self, message, status=422):
        super().__init__(message)
        self.status = status


@lru_cache(maxsize=1)
def _catalog():
    def read(name):
        return json.loads((DATA / name).read_text(encoding="utf-8"))
    registry, policy = read("genres.json"), read("policy.json")
    Draft202012Validator(read("genre_registry_schema.json")).validate(registry)
    validator = Draft202012Validator(read("questionnaire_schema.json"))
    questionnaires = {}
    for genre in registry["genres"]:
        definition = read("questionnaires/" + genre["genre_id"] + ".json")
        validator.validate(definition)
        assert definition["questionnaire_id"] == genre["questionnaire_id"]
        questionnaires[genre["genre_id"]] = definition
    return registry, policy, questionnaires


def catalog():
    return copy.deepcopy(_catalog())


def genre_list():
    registry, policy, _ = catalog()
    for genre in registry["genres"]:
        enabled = genre["genre_id"] in policy["planning_enabled"]
        genre.update(planning_enabled=enabled, production_enabled=False,
                     planning_status="available" if enabled else genre["availability_status"],
                     illustration_url="/planning-art/" + genre["genre_id"] + ".svg")
        if enabled:
            genre["template_version"] = policy["template_version"]
            genre["current_development_state"] = "策划问卷已开放 · 游戏生产未开放"
    return {"registry_id": registry["registry_id"], "policy_version": policy["policy_version"],
            "production_enabled": False, "genres": registry["genres"]}


def definition_for(genre_id):
    _, policy, definitions = catalog()
    if genre_id not in definitions:
        raise PlanningError("游戏类型不存在", 404)
    if genre_id not in policy["planning_enabled"]:
        raise PlanningError("该类型尚未开放策划；不能启动游戏生产", 403)
    definition = definitions[genre_id]
    # The approved design documents stay byte-identical, including their design-only flags.
    # Runtime authorization is explicit in this independent, host-owned envelope.
    return {"definition": definition, "questionnaire_version": policy["questionnaire_version"],
            "definition_sha256": digest(definition), "planning_enabled": True,
            "production_enabled": False, "runtime_policy": policy}
