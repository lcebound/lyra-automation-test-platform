from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from LyraTestAgent.tools.build_lyra_symbols_index import (
    SYMBOL_INDEX_SCHEMA_VERSION,
    build_symbol_index,
    ensure_symbol_indexes_fresh,
)


class LyraSymbolIndexTests(unittest.TestCase):
    def test_comments_and_mixed_plain_types_do_not_hide_api_owners(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            header = root / "Source/LyraGame/Mixed.h"
            header.parent.mkdir(parents=True)
            header.write_text(
                """
                struct FView { public: void Blend(); };
                UCLASS() class UTeams {
                    // The actor's team. Ignore } and an unmatched quote: "
                    /* Another } and ' must not terminate the class. */
                    public: bool CanCauseDamage();
                };
            """,
                encoding="utf-8",
            )
            entries, _ = build_symbol_index(root)
        by_name = {item["symbol"]: item for item in entries}
        self.assertEqual(set(by_name), {"FView", "UTeams"})
        self.assertEqual(by_name["UTeams"]["callable_functions"], ["CanCauseDamage"])

    def test_plugin_headers_and_modules_are_indexed_and_invalidate_on_change(self) -> None:
        from LyraTestAgent.tools.build_lyra_symbols_index import write_jsonl, _symbol_index_rebuild_reason
        import os

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "Plugins" / "Utilities" / "Source" / "TestUtilities"
            source.mkdir(parents=True)
            header = source / "Helper.h"
            header.write_text("class FHelper { public: int32 Read() const; };", encoding="utf8")
            (source / "TestUtilities.Build.cs").write_text(
                'PublicDependencyModuleNames.AddRange(new string[] { "Core" });', encoding="utf8"
            )
            rows, dependencies = build_symbol_index(root)
            self.assertEqual(rows[0]["symbol"], "FHelper")
            self.assertEqual(rows[0]["module"], "TestUtilities")
            self.assertEqual(dependencies[0]["module"], "TestUtilities")
            symbols, modules = root / "symbols.jsonl", root / "modules.jsonl"
            write_jsonl(rows, symbols)
            write_jsonl(dependencies, modules)
            changed = max(symbols.stat().st_mtime, modules.stat().st_mtime) + 10
            os.utime(header, (changed, changed))
            self.assertEqual(_symbol_index_rebuild_reason(root, symbols, modules), "lyra_source_newer_than_index")

    def test_public_overloads_keep_real_parameters_and_exclude_private_overload(self) -> None:
        from LyraTestAgent.tools.build_lyra_symbols_index import _extract_type_function_details

        details = _extract_type_function_details(
            """public:
            int32 ReadValue() const;
            int32 ReadValue(const FName& Key) const;
            void Execute(int32 Count, bool bEnabled = true);
        private:
            void ReadValue(int32 Hidden);
        """,
            "USensor",
            "class",
        )
        read = next(item for item in details if item["name"] == "ReadValue")
        self.assertEqual(read["access"], "public")
        self.assertEqual(read["declarations"], ["int32 ReadValue() const", "int32 ReadValue(const FName& Key) const"])
        self.assertNotIn("Hidden", str(read))
        execute = next(item for item in details if item["name"] == "Execute")
        self.assertIn("bool bEnabled = true", execute["declarations"][0])

    def test_stale_schema_is_rebuilt_once_and_then_reported_fresh(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            header = root / "Source" / "LyraGame" / "Public" / "FreshType.h"
            header.parent.mkdir(parents=True)
            header.write_text(
                "USTRUCT() struct FFreshType { GENERATED_BODY() public: bool IsFresh() const; };",
                encoding="utf-8",
            )
            build_file = root / "Source" / "LyraGame" / "LyraGame.Build.cs"
            build_file.write_text(
                'PublicDependencyModuleNames.AddRange(new string[] { "Core" });',
                encoding="utf-8",
            )
            symbols_path = root / "indexes" / "symbols.jsonl"
            dependencies_path = root / "indexes" / "dependencies.jsonl"
            symbols_path.parent.mkdir(parents=True)
            symbols_path.write_text('{"schema_version": 1}\n', encoding="utf-8")
            dependencies_path.write_text("{}\n", encoding="utf-8")

            rebuilt = ensure_symbol_indexes_fresh(root, symbols_path, dependencies_path)
            fresh = ensure_symbol_indexes_fresh(root, symbols_path, dependencies_path)

        self.assertTrue(rebuilt["rebuilt"])
        self.assertEqual(rebuilt["reason"], "symbol_index_schema_changed")
        self.assertFalse(fresh["rebuilt"])
        self.assertEqual(fresh["schema_version"], SYMBOL_INDEX_SCHEMA_VERSION)

    def test_unreal_macros_are_scoped_to_the_following_type_body(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            header = root / "Source" / "LyraGame" / "Character" / "LyraCharacter.h"
            header.parent.mkdir(parents=True)
            header.write_text(
                r"""
USTRUCT()
struct FAcceleration
{
    GENERATED_BODY()
    bool FillForCharacter(ACharacter* Character);
};

USTRUCT()
struct FSharedMovement
{
    GENERATED_BODY()
    bool NetSerialize(FArchive& Ar);
};

/** The base character pawn class used by this project. */
UCLASS(MinimalAPI, Meta = (ShortTooltip = "The base character pawn class used by this project."))
class ALyraCharacter : public AModularCharacter, public IAbilitySystemInterface
{
    GENERATED_BODY()
public:
    UE_API ALyraCharacter(const FObjectInitializer& ObjectInitializer);
    // Called for the character (this comment is not a function declaration).
    UE_API void ToggleCrouch();
    UE_API bool CanJumpInternal_Implementation() const;
protected:
    UE_API void Input_Crouch();
private:
    UE_API void InternalReset();
};
""",
                encoding="utf-8",
            )
            symbols, _ = build_symbol_index(root)

        by_name = {str(item["symbol"]): item for item in symbols}
        self.assertEqual(set(by_name), {"FAcceleration", "FSharedMovement", "ALyraCharacter"})
        self.assertEqual(by_name["ALyraCharacter"]["parent"], "AModularCharacter")
        self.assertIn("ToggleCrouch", by_name["ALyraCharacter"]["functions"])
        self.assertNotIn("ALyraCharacter", by_name["ALyraCharacter"]["functions"])
        self.assertNotIn("FillForCharacter", by_name["ALyraCharacter"]["functions"])
        self.assertNotIn("character", by_name["ALyraCharacter"]["functions"])
        self.assertEqual(by_name["FAcceleration"]["functions"], ["FillForCharacter"])
        self.assertIn("Input_Crouch", by_name["ALyraCharacter"]["functions"])
        self.assertEqual(
            by_name["ALyraCharacter"]["callable_functions"],
            ["CanJumpInternal_Implementation", "ToggleCrouch"],
        )
        details = {item["name"]: item["access"] for item in by_name["ALyraCharacter"]["function_details"]}
        self.assertEqual(details["Input_Crouch"], "protected")
        self.assertEqual(details["InternalReset"], "private")
        self.assertEqual(by_name["FAcceleration"]["callable_functions"], ["FillForCharacter"])


if __name__ == "__main__":
    unittest.main()
