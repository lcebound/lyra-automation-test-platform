import json
import os
import traceback

import unreal


MAP_PATH = os.environ.get("CODEX_INSPECT_MAP", "/ShooterCore/Maps/L_ShooterGym")
OUTPUT_PATH = os.environ.get(
    "CODEX_INSPECT_OUTPUT",
    r"E:\miHoYo\Android自动化测试平台\artifacts\map-inspection\L_ShooterGym.json",
)
EXTERNAL_ACTOR_PATH = os.environ.get("CODEX_EXTERNAL_ACTOR_PATH", "")
LOAD_EXTERNAL_ACTORS = os.environ.get("CODEX_LOAD_EXTERNAL_ACTORS", "0") == "1"


def path_name(value):
    if value is None:
        return ""
    try:
        return value.get_path_name()
    except Exception:
        return str(value)


def read_property(value, name, default=None):
    try:
        return value.get_editor_property(name)
    except Exception:
        return default


def main():
    level_subsystem = unreal.get_editor_subsystem(unreal.LevelEditorSubsystem)
    if not level_subsystem.load_level(MAP_PATH):
        raise RuntimeError(f"Could not load map: {MAP_PATH}")

    # World Partition maps initially expose only always-loaded actors. Load a
    # deliberately large editor region so the inventory also includes actors
    # stored in ExternalActors packages.
    world_partition_methods = []
    try:
        world_partition_subsystem = unreal.get_editor_subsystem(unreal.WorldPartitionEditorSubsystem)
        world_partition_methods = [name for name in dir(world_partition_subsystem) if "load" in name.lower() or "region" in name.lower()]
        if hasattr(world_partition_subsystem, "load_all_regions"):
            world_partition_subsystem.load_all_regions()
        elif hasattr(world_partition_subsystem, "load_region"):
            world_partition_subsystem.load_region(
                unreal.Box(
                    min=unreal.Vector(-10_000_000.0, -10_000_000.0, -10_000_000.0),
                    max=unreal.Vector(10_000_000.0, 10_000_000.0, 10_000_000.0),
                    is_valid=True,
                )
            )
    except Exception as exc:
        unreal.log_warning(f"World Partition full-region load was unavailable: {exc}")

    actor_subsystem = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)
    actors = list(actor_subsystem.get_all_level_actors())

    data_layer_subsystem = None
    try:
        data_layer_subsystem = unreal.get_editor_subsystem(unreal.DataLayerEditorSubsystem)
    except Exception:
        pass

    layer_rows = []
    if data_layer_subsystem and hasattr(data_layer_subsystem, "get_all_data_layers"):
        for layer in data_layer_subsystem.get_all_data_layers():
            short_name = ""
            for method_name in ("get_data_layer_short_name", "get_data_layer_full_name", "get_name"):
                method = getattr(layer, method_name, None)
                if method:
                    try:
                        short_name = str(method())
                        if short_name:
                            break
                    except Exception:
                        pass
            layer_asset_path = path_name(read_property(layer, "data_layer_asset"))
            layer_asset_details = {}
            if layer_asset_path:
                try:
                    layer_asset = unreal.load_asset(layer_asset_path)
                    layer_asset_details["class"] = layer_asset.get_class().get_path_name()
                    layer_asset_details["methods"] = [
                        method_name for method_name in dir(layer_asset)
                        if "type" in method_name.lower() or "runtime" in method_name.lower()
                    ]
                    for property_name in ("data_layer_type", "debug_color", "supports_actor_filters"):
                        property_value = read_property(layer_asset, property_name)
                        if property_value is not None:
                            layer_asset_details[property_name] = str(property_value)
                except Exception as exc:
                    layer_asset_details["load_error"] = str(exc)
            layer_rows.append(
                {
                    "name": short_name,
                    "class": layer.get_class().get_name(),
                    "path": path_name(layer),
                    "asset": layer_asset_path,
                    "asset_details": layer_asset_details,
                    "visible": bool(read_property(layer, "is_visible", False)),
                    "loaded_in_editor": bool(read_property(layer, "is_loaded_in_editor", False)),
                }
            )

    actor_rows = []
    for actor in actors:
        components = list(actor.get_components_by_class(unreal.ActorComponent))
        component_rows = []
        for component in components:
            row = {
                "name": component.get_name(),
                "class": component.get_class().get_name(),
            }
            for property_name in ("static_mesh", "skeletal_mesh", "asset", "template"):
                asset = read_property(component, property_name)
                if asset:
                    row[property_name] = path_name(asset)
            materials = []
            if hasattr(component, "get_num_materials") and hasattr(component, "get_material"):
                try:
                    materials = [path_name(component.get_material(i)) for i in range(component.get_num_materials())]
                except Exception:
                    materials = []
            if materials:
                row["materials"] = materials
            component_rows.append(row)

        actor_layers = []
        if data_layer_subsystem and hasattr(data_layer_subsystem, "get_data_layers_from_actor"):
            try:
                actor_layers = [path_name(layer) for layer in data_layer_subsystem.get_data_layers_from_actor(actor)]
            except Exception:
                actor_layers = []
        if not actor_layers and hasattr(actor, "get_data_layer_assets"):
            try:
                actor_layers = [path_name(layer) for layer in actor.get_data_layer_assets()]
            except Exception:
                actor_layers = []

        try:
            folder = str(actor.get_folder_path())
        except Exception:
            folder = ""
        try:
            bounds_origin, bounds_extent = actor.get_actor_bounds(False)
            bounds = {
                "origin": [bounds_origin.x, bounds_origin.y, bounds_origin.z],
                "extent": [bounds_extent.x, bounds_extent.y, bounds_extent.z],
            }
        except Exception:
            bounds = {}

        actor_rows.append(
            {
                "label": actor.get_actor_label(),
                "name": actor.get_name(),
                "class": actor.get_class().get_name(),
                "class_path": actor.get_class().get_path_name(),
                "folder": folder,
                "tags": [str(tag) for tag in actor.tags],
                "data_layers": actor_layers,
                "bounds": bounds,
                "components": component_rows,
            }
        )

    external_actor_assets = []
    asset_data_methods = []
    if EXTERNAL_ACTOR_PATH:
        registry = unreal.AssetRegistryHelpers.get_asset_registry()
        assets = list(registry.get_assets_by_path(EXTERNAL_ACTOR_PATH, recursive=True))
        candidate_tags = (
            "ActorLabel",
            "ActorFolderPath",
            "ActorMetaDataClass",
            "NativeClass",
            "DataLayerInstanceNames",
            "DataLayers",
            "IsSpatiallyLoaded",
            "ActorGuid",
        )
        for asset_data in assets:
            if not asset_data_methods:
                asset_data_methods = [name for name in dir(asset_data) if "tag" in name.lower() or "asset" in name.lower()]
            tags = {}
            for tag_name in candidate_tags:
                try:
                    tag_value = asset_data.get_tag_value(tag_name)
                    if isinstance(tag_value, tuple):
                        if len(tag_value) > 1 and tag_value[0]:
                            tags[tag_name] = str(tag_value[1])
                    elif tag_value not in (None, ""):
                        tags[tag_name] = str(tag_value)
                except Exception:
                    pass
            external_row = {
                    "asset_name": str(asset_data.asset_name),
                    "asset_class_path": str(asset_data.asset_class_path),
                    "package_name": str(asset_data.package_name),
                    "package_path": str(asset_data.package_path),
                    "tags": tags,
                }
            if LOAD_EXTERNAL_ACTORS:
                try:
                    external_actor = asset_data.get_asset()
                    external_row["loaded_class"] = external_actor.get_class().get_path_name()
                    external_row["label"] = external_actor.get_actor_label()
                    external_row["folder"] = str(external_actor.get_folder_path())
                    if hasattr(external_actor, "get_data_layer_assets"):
                        external_row["data_layers"] = [
                            path_name(layer) for layer in external_actor.get_data_layer_assets()
                        ]
                    components = list(external_actor.get_components_by_class(unreal.ActorComponent))
                    external_row["components"] = []
                    for component in components:
                        component_row = {
                            "name": component.get_name(),
                            "class": component.get_class().get_path_name(),
                        }
                        for property_name in ("static_mesh", "skeletal_mesh", "asset", "template"):
                            component_asset = read_property(component, property_name)
                            if component_asset:
                                component_row[property_name] = path_name(component_asset)
                        if hasattr(component, "get_collision_enabled"):
                            try:
                                component_row["collision_enabled"] = str(component.get_collision_enabled())
                            except Exception:
                                pass
                        for property_name in ("cast_shadow", "visible", "mobility"):
                            property_value = read_property(component, property_name)
                            if property_value is not None:
                                component_row[property_name] = str(property_value)
                        if hasattr(component, "get_num_materials") and hasattr(component, "get_material"):
                            try:
                                component_row["materials"] = [
                                    path_name(component.get_material(index))
                                    for index in range(component.get_num_materials())
                                ]
                            except Exception:
                                pass
                        external_row["components"].append(component_row)
                except Exception as exc:
                    external_row["load_error"] = str(exc)
            external_actor_assets.append(external_row)

    result = {
        "map": MAP_PATH,
        "actor_count": len(actor_rows),
        "data_layers": layer_rows,
        "world_partition_methods": world_partition_methods,
        "external_actor_path": EXTERNAL_ACTOR_PATH,
        "external_actor_asset_count": len(external_actor_assets),
        "asset_data_methods": asset_data_methods,
        "external_actor_assets": external_actor_assets,
        "actors": actor_rows,
    }
    os.makedirs(os.path.dirname(OUTPUT_PATH), exist_ok=True)
    with open(OUTPUT_PATH, "w", encoding="utf-8") as output:
        json.dump(result, output, ensure_ascii=False, indent=2)
    unreal.log(f"CODEX_MAP_INSPECTION={OUTPUT_PATH}")


try:
    main()
except Exception:
    unreal.log_error(traceback.format_exc())
    raise
