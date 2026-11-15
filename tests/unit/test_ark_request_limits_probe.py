from copy import deepcopy

from jsonschema import Draft202012Validator

from scripts.probe_ark_request_limits import typed_enums


def test_explicit_string_enum_types_are_equivalent_and_do_not_mutate_source() -> None:
    original = {
        "type": "object",
        "properties": {
            "mode": {"enum": ["short", "long"]},
            "steps": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {"action": {"enum": ["wait"]}},
                },
            },
        },
    }
    snapshot = deepcopy(original)
    translated = typed_enums(original)
    assert original == snapshot
    assert translated["properties"]["mode"]["type"] == "string"
    assert translated["properties"]["steps"]["items"]["properties"]["action"]["type"] == "string"
    for value in [
        None,
        False,
        [],
        {},
        {"mode": "short"},
        {"mode": "bad"},
        {"mode": 12},
        {"steps": [{"action": "wait"}]},
        {"steps": [{"action": 1}]},
    ]:
        assert Draft202012Validator(original).is_valid(value) == (
            Draft202012Validator(translated).is_valid(value)
        )


def test_diagnostic_does_not_guess_mixed_or_non_string_enum_types() -> None:
    for schema in (
        {"enum": [1, 2]},
        {"enum": ["one", 1]},
        {"enum": []},
        {"type": "integer", "enum": [1, 2]},
    ):
        assert typed_enums(schema) == schema
