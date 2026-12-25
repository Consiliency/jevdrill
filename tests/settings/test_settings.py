import pytest

from jevdrill.settings import effective_permissions, resolve_settings


def test_settings_keep_winning_sources_and_intersect_permissions():
    settings = resolve_settings(
        [("product", {"routing_deadline_ms": 5000}), ("project", {"routing_deadline_ms": 1000})]
    )
    assert settings["routing_deadline_ms"] == 1000
    assert settings["setting_sources"]["routing_deadline_ms"] == "project"
    assert effective_permissions(["route", "report"], ["report", "inspect"]) == ["report"]


def test_layer_order_is_declared_and_restrictions_cannot_be_widened():
    layers = [
        ("request", {"retain_raw_tasks": True, "excluded_paths": ["/b"]}),
        ("product", {"retain_raw_tasks": False, "excluded_paths": ["/a"]}),
    ]
    result = resolve_settings(layers)
    assert not result["retain_raw_tasks"]
    assert result["excluded_paths"] == ["/a", "/b"]
    assert result == resolve_settings(list(reversed(layers)))


@pytest.mark.parametrize("key", ["routing_deadline_ms", "max_description_utf8_bytes"])
@pytest.mark.parametrize(
    ("values", "effective", "source"),
    [
        ({"product": 1000, "request": 2000}, 1000, "product"),
        ({"product": 1000, "project": 500, "request": 700}, 500, "project"),
        ({"product": 1000, "request": 1000}, 1000, "request"),
    ],
    ids=["earlier_wins", "middle_wins", "equal_values"],
)
def test_the_source_of_a_smallest_wins_setting_is_the_layer_whose_value_won(
    key, values, effective, source
):
    layers = [(name, {key: value}) for name, value in values.items()]
    result = resolve_settings(layers)
    assert (result[key], result["setting_sources"][key]) == (effective, source)
    assert result == resolve_settings(list(reversed(layers)))


def test_a_layer_above_the_built_in_default_does_not_hide_the_layer_that_wins():
    layers = [("product", 9000), ("project", 500), ("request", 700)]
    result = resolve_settings([(name, {"routing_deadline_ms": value}) for name, value in layers])
    assert result["routing_deadline_ms"] == 500
    assert result["setting_sources"]["routing_deadline_ms"] == "project"
