"""Settings file handling: typed validation, minimal edits and drift detection."""

from __future__ import annotations

import pytest

from cascadeur_complete import settings_ui

EXPORT = r"""[APP]
AutosaveDir=C:/Users/someone/autosave
extra\AutosaveDir={\"SettingType\":\"0\"}

[POSTPROCESSING]
AoBias=0.0005f
AoType=0
BloomChromaticAbberation=0.005
BloomLevels=6
BloomStrength=0.1
extra\AoBias="{\"MinMaxValue\":[\"0.0\",\"0.01\"],\"SettingType\":\"3\",\"StepSize\":\"0.0001\"}"
extra\AoType="{\"DisplayType\":\"2\",\"SettingType\":\"5\",\"StringsList\":[\"SAO\",\"GTAO\"]}"
extra\BloomChromaticAbberation="{\"MinMaxValue\":[\"0.005.0\",\"1.0\"],\"SettingType\":\"3\"}"
extra\BloomLevels="{\"MinMaxValue\":[\"1\",\"6\"],\"SettingType\":\"2\",\"StepSize\":\"1\"}"
extra\BloomStrength="{\"MinMaxValue\":[\"0.0\",\"1.0\"],\"SettingType\":\"3\",\"StepSize\":\"0.1\"}"

[VIEW_STATE_SETTINGS_VIEW_MODE]
Ambient%20Occlusion=true
Shadows=true

[Visualizers]
CompositionColor=#40cfff
extra\CompositionColor={\"SettingType\":\"4\"}
""".replace('\\"', '\\"')


def test_export_is_parsed_with_types_ranges_and_choices():
    settings = settings_ui.parse_settings(EXPORT)

    assert settings["POSTPROCESSING/AoBias"].value == pytest.approx(0.0005)
    assert settings["POSTPROCESSING/AoType"].describe() == {
        "value": "SAO",
        "type": "choice",
        "choices": ["SAO", "GTAO"],
    }
    assert settings["POSTPROCESSING/BloomLevels"].describe() == {"value": 6, "type": "int", "range": [1.0, 6.0]}
    assert settings["POSTPROCESSING/BloomChromaticAbberation"].minimum is None  # malformed in Cascadeur itself
    assert settings["VIEW_STATE_SETTINGS_VIEW_MODE/Ambient Occlusion"].value is True


def test_replacing_a_setting_keeps_every_other_line():
    changed = settings_ui.replace_settings(
        EXPORT, {"VIEW_STATE_SETTINGS_VIEW_MODE/Ambient Occlusion": False, "POSTPROCESSING/AoType": "gtao"}
    )

    different = [
        (old, new) for old, new in zip(EXPORT.splitlines(), changed.splitlines(), strict=True) if old != new
    ]
    # AutosaveDir has to stay in the file: Cascadeur clears it when an import lacks it.
    assert different == [("AoType=0", "AoType=1"), ("Ambient%20Occlusion=true", "Ambient%20Occlusion=false")]
    assert settings_ui.changed_settings(EXPORT, changed) == {
        "POSTPROCESSING/AoType": ("SAO", "GTAO"),
        "VIEW_STATE_SETTINGS_VIEW_MODE/Ambient Occlusion": (True, False),
    }


@pytest.mark.parametrize(
    ("path", "value", "message"),
    [
        ("POSTPROCESSING/BloomStrength", 2, "must lie in"),
        ("POSTPROCESSING/BloomLevels", 2.5, "integer"),
        ("POSTPROCESSING/AoType", "SSAO", "one of: SAO, GTAO"),
        ("VIEW_STATE_SETTINGS_VIEW_MODE/Shadows", 1, "true or false"),
        ("Visualizers/CompositionColor", "blue", "color like"),
        ("APP/AutosaveDir", "a\nb=c", "cannot hold"),
    ],
)
def test_invalid_values_are_rejected_before_import(path, value, message):
    with pytest.raises(ValueError, match=message):
        settings_ui.replace_settings(EXPORT, {path: value})


def test_unknown_setting_names_similar_ones():
    with pytest.raises(KeyError, match="POSTPROCESSING/BloomStrength"):
        settings_ui.replace_settings(EXPORT, {"POSTPROCESSING/BloomStrengths": 0.2})


def test_apply_settings_restores_the_export_when_another_setting_moves(monkeypatch, tmp_path):
    state = {"text": EXPORT}
    monkeypatch.setattr(settings_ui, "export_settings", lambda _folder: state["text"])

    def import_with_side_effect(_folder, text):
        state["text"] = text if text == EXPORT else text.replace("C:/Users/someone/autosave", "")

    monkeypatch.setattr(settings_ui, "import_settings", import_with_side_effect)

    with pytest.raises(RuntimeError, match="APP/AutosaveDir"):
        settings_ui.apply_settings(tmp_path, {"POSTPROCESSING/BloomStrength": 0.2})
    assert state["text"] == EXPORT


def test_viewport_switch_resolves_to_one_setting():
    assert settings_ui.requested_settings({"switch": "Shadows", "enabled": False, "mode": "pointcontroller"}) == {
        "VIEW_STATE_SETTINGS_POINT_CONTROLLER_MODE/Shadows": False
    }
    with pytest.raises(ValueError, match="mode must be one of"):
        settings_ui.requested_settings({"switch": "Shadows", "enabled": True, "mode": "Everything"})


def test_environment_values_are_compared_with_the_saved_scene():
    saved = {
        "Environment": "C:/maps/a.hdr",
        "LightDirection": {"x": 0.188144, "y": -0.940721, "z": 0.282216},
        "LightColor": {"x": 1.0, "y": 0.501961, "z": 0.25098},
        "LightIntensity": 160000.0,
    }
    assert settings_ui.environment_matches("direction", [0.2, -1.0, 0.3], saved)
    assert settings_ui.environment_matches("color", "#ff8040", saved)
    assert settings_ui.environment_matches("intensity", 0.8, saved)
    assert settings_ui.environment_matches("map", "C:\\maps\\a.hdr", saved)
    assert not settings_ui.environment_matches("intensity", 0.5, saved)
