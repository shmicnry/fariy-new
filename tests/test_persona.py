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
