from fairy.persona import read_persona


def test_profile_requires_a_single_confirmed_local_source(tmp_path, monkeypatch):
    monkeypatch.setenv("FAIRY_DATA_ROOT", str(tmp_path))
    folder = tmp_path / "identity"
    folder.mkdir()
    profile = folder / "persona.yaml"
    body = "identity:\n  relationship: 灯光师\nstyle:\n  avoid:\n      - 拖长尾音\n      - 抢台词\n"
    profile.write_text("status: proposed\n" + body)
    assert read_persona() == {}
    profile.write_text("---\nstatus: confirmed\n" + body + "private.notes:\n  tone: 私人备注\n")
    assert read_persona() == {"relationship": "灯光师", "avoid": ["拖长尾音", "抢台词"]}
    profile.write_text("status: confirmed\n---\n" + body)
    assert read_persona() == {}
    profile.unlink()
    original = tmp_path / "outside.yaml"
    original.write_text("status: confirmed\n" + body)
    profile.symlink_to(original)
    assert read_persona() == {}

def test_confirmed_expression_boundaries_remain_descriptive(tmp_path, monkeypatch):
    monkeypatch.setenv("FAIRY_DATA_ROOT", str(tmp_path))
    folder = tmp_path / "identity"
    folder.mkdir()
    (folder / "persona.yaml").write_text(
        "status: confirmed\nboundaries:\n  - 尊重别人改口\n  - 不替别人选角色\n"
        "permissions:\n  - private-privilege\n"
    )
    assert read_persona() == {"boundaries": ["尊重别人改口", "不替别人选角色"]}


def test_only_valid_local_profile_loads_original_dialogue_fields(tmp_path, monkeypatch):
    import json

    monkeypatch.setenv("FAIRY_DATA_ROOT", str(tmp_path))
    folder = tmp_path / "identity"
    folder.mkdir()
    (folder / "persona.yaml").write_text("status: confirmed\nidentity:\n  name: Fairy\n")
    path = folder / "dialogue-profile.json"
    item = {"format": 1, "source": "orchestrator/code/persona_profile.py", "source_sha256": "f" * 64,
            "expression": {"music_taste": "喜欢室内乐。", "capabilities": "private capability",
                           "temperament": ["invalid"]}}
    path.write_text(json.dumps(item))
    assert read_persona() == {"name": "Fairy", "music_taste": "喜欢室内乐。"}
    path.write_text("broken")
    assert read_persona() == {"name": "Fairy"}
    path.write_text(json.dumps(item))
    (folder / "persona.yaml").write_text("status: proposed\n")
    assert read_persona() == {}
