import unreal


MAP_PATH = "/ShooterCore/Maps/L_ShooterPerf_ThreeLayer"
BASE_LAYER_NAME = "DL_Perf_Base"
CUBES_LAYER_NAME = "DL_Perf_Cubes"
CUBE_MESH_PATH = "/Engine/BasicShapes/Cube.Cube"


def layer_name(layer):
    return str(layer.get_data_layer_short_name())


level_subsystem = unreal.get_editor_subsystem(unreal.LevelEditorSubsystem)
if not level_subsystem.load_level(MAP_PATH):
    raise RuntimeError(f"Could not load {MAP_PATH}")

data_layers = unreal.get_editor_subsystem(unreal.DataLayerEditorSubsystem)
layers = {layer_name(layer): layer for layer in data_layers.get_all_data_layers()}
base_layer = layers.get(BASE_LAYER_NAME)
cubes_layer = layers.get(CUBES_LAYER_NAME)
if not base_layer or not cubes_layer:
    raise RuntimeError(f"Required Data Layers not found: {sorted(layers)}")

for layer in layers.values():
    data_layers.set_data_layer_is_loaded_in_editor(layer, True, False)
    data_layers.set_data_layer_visibility(layer, True)
data_layers.update_all_actors_visibility(False, False)

world_partition = unreal.get_editor_subsystem(unreal.WorldPartitionEditorSubsystem)
if hasattr(world_partition, "load_all_regions"):
    world_partition.load_all_regions()
else:
    world_partition.load_region(
        unreal.Box(
            min=unreal.Vector(-10_000_000.0, -10_000_000.0, -10_000_000.0),
            max=unreal.Vector(10_000_000.0, 10_000_000.0, 10_000_000.0),
            is_valid=True,
        )
    )

actors = unreal.get_editor_subsystem(unreal.EditorActorSubsystem).get_all_level_actors()
moved = []
for actor in actors:
    if not isinstance(actor, unreal.StaticMeshActor):
        continue
    mesh_components = actor.get_components_by_class(unreal.StaticMeshComponent)
    if not any(
        component.get_editor_property("static_mesh")
        and component.get_editor_property("static_mesh").get_path_name() == CUBE_MESH_PATH
        for component in mesh_components
    ):
        continue
    actor_layers = list(data_layers.get_data_layers_from_actor(actor))
    if base_layer not in actor_layers:
        continue
    data_layers.remove_actor_from_data_layer(actor, base_layer)
    if cubes_layer not in actor_layers:
        data_layers.add_actor_to_data_layer(actor, cubes_layer)
    moved.append(actor.get_actor_label())

if not moved:
    raise RuntimeError("No BasicShapes/Cube actors were found in DL_Perf_Base")

remaining = []
for actor in actors:
    if not isinstance(actor, unreal.StaticMeshActor):
        continue
    mesh_components = actor.get_components_by_class(unreal.StaticMeshComponent)
    is_cube = any(
        component.get_editor_property("static_mesh")
        and component.get_editor_property("static_mesh").get_path_name() == CUBE_MESH_PATH
        for component in mesh_components
    )
    if is_cube and base_layer in list(data_layers.get_data_layers_from_actor(actor)):
        remaining.append(actor.get_actor_label())

if remaining:
    raise RuntimeError(f"Cube actors still remain in Base before save: {remaining[:10]}")

if not unreal.EditorLoadingAndSavingUtils.save_dirty_packages(True, True):
    raise RuntimeError("Failed to save the corrected World Partition actor packages")

unreal.log(f"SCENE_LAYER_MAP_FIXED moved={len(moved)} remaining_base_cubes=0")
