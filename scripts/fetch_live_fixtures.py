"""Build the live-validation fixtures that are not part of the Cascadeur installation.

Everything is generated with the local Blender; nothing is downloaded.
"""

from __future__ import annotations

import json
import struct
import subprocess
from pathlib import Path

from cascadeur_complete.external import find_blender
from cascadeur_complete.paths import RuntimePaths

# Renders a 12-frame 160x120 H.264 clip with the local Blender (video import fixture).
VIDEO_SCRIPT = r"""
import bpy, sys
out = sys.argv[sys.argv.index("--") + 1]
scene = bpy.context.scene
scene.render.engine = "BLENDER_WORKBENCH"
scene.render.resolution_x, scene.render.resolution_y = 160, 120
scene.frame_start, scene.frame_end = 1, 12
if hasattr(scene.render.image_settings, "media_type"):
    scene.render.image_settings.media_type = "VIDEO"  # Blender 5.x
scene.render.image_settings.file_format = "FFMPEG"
scene.render.ffmpeg.format = "MPEG4"
scene.render.ffmpeg.codec = "H264"
scene.render.filepath = out
cube = bpy.data.objects.get("Cube")
if cube:
    cube.rotation_euler = (0, 0, 0)
    cube.keyframe_insert("rotation_euler", frame=1)
    cube.rotation_euler = (0, 0, 3.14)
    cube.keyframe_insert("rotation_euler", frame=12)
bpy.ops.render.render(animation=True)
"""

# A cube with one "Stretch" shape key exported as FBX (blend shape fixture).
BLEND_SHAPE_SCRIPT = r"""
import bpy, sys
out = sys.argv[sys.argv.index("--") + 1]
bpy.ops.wm.read_factory_settings(use_empty=True)
bpy.ops.mesh.primitive_cube_add(size=20)
cube = bpy.context.active_object
cube.name = "BlendCube"
cube.shape_key_add(name="Basis")
key = cube.shape_key_add(name="Stretch")
for point in key.data:
    point.co.z *= 2.0
bpy.ops.export_scene.fbx(filepath=out, use_selection=False, bake_anim=False)
"""

# A plain cube exported as USD (import fixture independent of USD export).
USD_SCRIPT = r"""
import bpy, sys
out = sys.argv[sys.argv.index("--") + 1]
bpy.ops.wm.read_factory_settings(use_empty=True)
bpy.ops.mesh.primitive_cube_add(size=2)
bpy.context.active_object.name = "UsdCube"
bpy.ops.wm.usd_export(filepath=out)
"""

# The same cube as glTF binary and glTF JSON (import fixtures independent of export).
GLTF_SCRIPT = r"""
import bpy, sys
out, fmt = sys.argv[sys.argv.index("--") + 1 :]
bpy.ops.wm.read_factory_settings(use_empty=True)
bpy.ops.mesh.primitive_cube_add(size=2)
bpy.context.active_object.name = "GltfCube"
bpy.ops.export_scene.gltf(filepath=out, export_format=fmt)
"""

# A stick humanoid with the bones VRM 1.0 requires, skinned to one mesh (VRM import fixture).
VRM_BONES = {
    "hips": (None, (0, 0, 1.0)),
    "spine": ("hips", (0, 0, 1.2)),
    "head": ("spine", (0, 0, 1.6)),
    **{
        name: (parent, position)
        for side, x in (("left", 1), ("right", -1))
        for name, parent, position in (
            (f"{side}UpperLeg", "hips", (0.1 * x, 0, 0.9)),
            (f"{side}LowerLeg", f"{side}UpperLeg", (0.1 * x, 0, 0.5)),
            (f"{side}Foot", f"{side}LowerLeg", (0.1 * x, 0, 0.1)),
            (f"{side}UpperArm", "spine", (0.2 * x, 0, 1.45)),
            (f"{side}LowerArm", f"{side}UpperArm", (0.45 * x, 0, 1.45)),
            (f"{side}Hand", f"{side}LowerArm", (0.7 * x, 0, 1.45)),
        )
    },
}
VRM_SCRIPT = r"""
import bpy, json, sys
out, bones = sys.argv[sys.argv.index("--") + 1 :]
bones = json.loads(bones)
bpy.ops.wm.read_factory_settings(use_empty=True)
rig = bpy.data.objects.new("VrmRig", bpy.data.armatures.new("VrmRig"))
bpy.context.collection.objects.link(rig)
bpy.context.view_layer.objects.active = rig
bpy.ops.object.mode_set(mode="EDIT")
for name, (parent, head) in bones.items():
    bone = rig.data.edit_bones.new(name)
    bone.head, bone.tail = head, (head[0], head[1], head[2] + 0.08)
    if parent:
        bone.parent = rig.data.edit_bones[parent]
bpy.ops.object.mode_set(mode="OBJECT")
vertices, faces, owners = [], [], []
for name, (_parent, head) in bones.items():
    start = len(vertices)
    corners = [(x, y, z) for x in (-0.03, 0.03) for y in (-0.03, 0.03) for z in (-0.03, 0.03)]
    vertices += [tuple(head[axis] + corner[axis] for axis in range(3)) for corner in corners]
    faces += [
        [start + index for index in face]
        for face in ((0, 1, 3, 2), (4, 6, 7, 5), (0, 4, 5, 1), (2, 3, 7, 6), (0, 2, 6, 4), (1, 5, 7, 3))
    ]
    owners += [name] * 8
mesh = bpy.data.meshes.new("Body")
mesh.from_pydata(vertices, [], faces)
body = bpy.data.objects.new("Body", mesh)
bpy.context.collection.objects.link(body)
for name in bones:
    group = body.vertex_groups.new(name=name)
    group.add([index for index, owner in enumerate(owners) if owner == name], 1.0, "REPLACE")
body.parent = rig
body.modifiers.new("Armature", "ARMATURE").object = rig
bpy.ops.export_scene.gltf(filepath=out, export_format="GLB")
"""


def write_vrm(glb: Path, target: Path) -> None:
    """Add the VRM 1.0 humanoid description to a GLB (a VRM file is a GLB with that extension)."""
    data = glb.read_bytes()
    length = struct.unpack_from("<I", data, 12)[0]
    document = json.loads(data[20 : 20 + length])
    nodes = {node.get("name"): index for index, node in enumerate(document["nodes"])}
    document.setdefault("extensions", {})["VRMC_vrm"] = {
        "specVersion": "1.0",
        "meta": {
            "name": "Cascadeur Complete import fixture",
            "authors": ["cascadeur-complete"],
            "licenseUrl": "https://vrm.dev/licenses/1.0/",
        },
        "humanoid": {"humanBones": {name: {"node": nodes[name]} for name in VRM_BONES}},
    }
    document["extensionsUsed"] = sorted({*document.get("extensionsUsed", []), "VRMC_vrm"})
    text = json.dumps(document, separators=(",", ":")).encode("utf-8")
    text += b" " * (-len(text) % 4)
    rest = data[20 + length :]
    header = struct.pack("<4sII", b"glTF", 2, 20 + len(text) + len(rest))
    target.write_bytes(header + struct.pack("<I4s", len(text), b"JSON") + text + rest)


def fixture_dir():
    path = RuntimePaths.discover().root / "live-fixtures"
    path.mkdir(parents=True, exist_ok=True)
    return path


def main() -> int:
    root = fixture_dir()
    video = root / "reference.mp4"
    blender = find_blender()
    if not video.is_file() and blender is not None:
        subprocess.run(
            [str(blender), "--background", "--factory-startup", "--python-expr", VIDEO_SCRIPT, "--", str(video)],
            check=True,
            capture_output=True,
            timeout=300,
        )
    if video.is_file():
        print(video.name, video.stat().st_size)
    blend_shapes = root / "blendshape_cube.fbx"
    if not blend_shapes.is_file() and blender is not None:
        subprocess.run(
            [str(blender), "--background", "--factory-startup", "--python-expr", BLEND_SHAPE_SCRIPT, "--"]
            + [str(blend_shapes)],
            check=True,
            capture_output=True,
            timeout=300,
        )
    if blend_shapes.is_file():
        print(blend_shapes.name, blend_shapes.stat().st_size)
    usd = root / "cube.usd"
    if not usd.is_file() and blender is not None:
        subprocess.run(
            [str(blender), "--background", "--factory-startup", "--python-expr", USD_SCRIPT, "--", str(usd)],
            check=True,
            capture_output=True,
            timeout=300,
        )
    if usd.is_file():
        print(usd.name, usd.stat().st_size)
    for name, fmt in (("cube.glb", "GLB"), ("cube.gltf", "GLTF_SEPARATE")):
        target = root / name
        if not target.is_file() and blender is not None:
            subprocess.run(
                [str(blender), "--background", "--factory-startup", "--python-expr", GLTF_SCRIPT, "--"]
                + [str(target), fmt],
                check=True,
                capture_output=True,
                timeout=300,
            )
        if target.is_file():
            print(target.name, target.stat().st_size)
    vrm = root / "minimal_humanoid.vrm"
    if not vrm.is_file() and blender is not None:
        source = root / "minimal_humanoid.glb"
        subprocess.run(
            [str(blender), "--background", "--factory-startup", "--python-expr", VRM_SCRIPT, "--"]
            + [str(source), json.dumps(VRM_BONES)],
            check=True,
            capture_output=True,
            timeout=300,
        )
        write_vrm(source, vrm)
        source.unlink()
    if vrm.is_file():
        print(vrm.name, vrm.stat().st_size)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
