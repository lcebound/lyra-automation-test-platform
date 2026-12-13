from pathlib import Path

from LyraTestAgent.tools.api_linkage import filter_linkable_sources


def source(tmp_path: Path, declaration: str):
    header = tmp_path / 'Source/Gameplay/Public/Sensor.h'
    header.parent.mkdir(parents=True, exist_ok=True)
    header.write_text(declaration, encoding='utf8')
    return {'symbol': 'USensor', 'header': 'Source/Gameplay/Public/Sensor.h',
            'functions': ['Read'], 'function_details': [{'name': 'Read', 'declarations': ['int Read() const']}],
            'capabilities': {'sample': {'assert': ['Read']}}}


def test_public_blueprint_callable_out_of_line_is_not_a_native_export(tmp_path):
    row = source(tmp_path, 'UCLASS(MinimalAPI) class USensor : public UObject { public: UFUNCTION(BlueprintCallable) int Read() const; };')
    result = filter_linkable_sources([row], tmp_path, 'Tests')[0]
    assert result['functions'] == []
    assert result['function_details'] == []
    assert result['capabilities']['sample']['assert'] == []
    assert result['native_linkage']['methods']['Read'] == 'not_exported'
    assert row['functions'] == ['Read']


def test_exported_class_method_export_and_header_definition_are_available(tmp_path):
    for declaration, status in [
        ('class GAMEPLAY_API USensor : public UObject { public: int Read() const; };', 'class_export_declared'),
        ('class UE_API USensor : public UObject { public: int Read() const; };', 'class_export_declared'),
        ('class USensor : public UObject { public: GAMEPLAY_API int Read() const; };', 'method_export_declared'),
        ('class USensor : public UObject { public: int Read() const { return 42; } };', 'header_defined'),
    ]:
        result = filter_linkable_sources([source(tmp_path, declaration)], tmp_path, 'Tests')[0]
        assert result['functions'] == ['Read']
        assert result['native_linkage']['methods']['Read'] == status


def test_same_module_does_not_require_dll_export(tmp_path):
    row = source(tmp_path, 'class USensor : public UObject { public: int Read() const; };')
    result = filter_linkable_sources([row], tmp_path, 'Gameplay')[0]
    assert result['functions'] == ['Read']
    assert result['native_linkage']['methods']['Read'] == 'same_module'


def test_unknown_header_or_class_is_not_falsely_declared_linkable(tmp_path):
    row = {'symbol': 'USensor', 'header': 'Missing.h', 'functions': ['Read']}
    assert filter_linkable_sources([row], tmp_path, 'Tests') == [row]
    row = source(tmp_path, 'class USensor; class UOther { int Read() const; };')
    assert 'native_linkage' not in filter_linkable_sources([row], tmp_path, 'Tests')[0]


def test_header_overload_and_unexported_overload_defer_signature_to_compiler(tmp_path):
    row = source(tmp_path, 'class USensor : public UObject { public: int Read() const {return Read(0);} int Read(int Index) const; };')
    assert filter_linkable_sources([row], tmp_path, 'Tests')[0]['functions'] == ['Read']


def test_virtual_dispatch_is_preserved_but_final_methods_need_native_linkage(tmp_path):
    row = source(tmp_path, 'class USensor : public UObject { public: virtual int Read() const; };')
    result = filter_linkable_sources([row], tmp_path, 'Tests')[0]
    assert result['native_linkage']['methods']['Read'] == 'virtual_dispatch_declared'
    for declaration in [
        'class USensor : public UObject { public: virtual int Read() const override final; };',
        'class USensor final : public UObject { public: virtual int Read() const; };',
    ]:
        assert filter_linkable_sources([source(tmp_path, declaration)], tmp_path, 'Tests')[0]['functions'] == []
