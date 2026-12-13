from LyraTestAgent.tools.gameplay_tag_registry import registered_gameplay_tags, unknown_requested_tags


def test_registry_uses_project_config_native_definitions_and_implicit_parents(tmp_path):
    (tmp_path / "Config").mkdir()
    (tmp_path / "Source").mkdir()
    (tmp_path / "Config/Tags.ini").write_text('+GameplayTagList=(Tag="Status.Control.Stunned",DevComment="state")', encoding="utf8")
    (tmp_path / "Source/Tags.cpp").write_text(
        'UE_DEFINE_GAMEPLAY_TAG(TAG_Move, "Input.Move.Forward");\n'
        '// UE_DEFINE_GAMEPLAY_TAG(TAG_Fake, "Fake.Comment");', encoding="utf8")
    tags = registered_gameplay_tags(tmp_path)
    assert "Status.Control.Stunned" in tags and "Input.Move.Forward" in tags
    assert "Status.Control" in tags and "Input" in tags
    assert "Fake.Comment" not in tags
    code = 'FGameplayTag::RequestGameplayTag(FName(TEXT("Input.Move.Forward")));\n' \
           'FGameplayTag::RequestGameplayTag(TEXT("Input.Invented"), false);'
    assert unknown_requested_tags(code, tags) == ["Input.Invented"]
