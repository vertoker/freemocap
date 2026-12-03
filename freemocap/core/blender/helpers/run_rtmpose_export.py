"""Build a Blender armature from RTMPose 3D trajectories using Blender's Python."""

import json
import sys
from dataclasses import dataclass
from pathlib import Path

import bpy
import numpy as np
from mathutils import Matrix, Vector


@dataclass(frozen=True)
class Segment:
    name: str
    head: str
    tail: str | None
    parent: str | None
    group: str = "Body"


def load_trajectories(options):
    tracks = {}
    frame_count = None
    for aspect, names in options["tracked_points"].items():
        coords = np.load(options["inputs"][aspect], allow_pickle=False)
        if coords.ndim != 3 or coords.shape[2] != 3 or coords.shape[1] < len(names):
            raise ValueError(f"Invalid RTMPose {aspect} trajectory shape: {coords.shape}")
        if frame_count is None:
            frame_count = coords.shape[0]
        if frame_count == 0 or coords.shape[0] != frame_count:
            raise ValueError("RTMPose trajectories are empty or have mismatched frame counts")
        for index, name in enumerate(names):
            key = f"{aspect}.{name}" if aspect.endswith("_hand") else name
            tracks[key] = coords[:, index] * 0.001  # Millimetres to Blender metres.

    tracks["hips_center"] = (tracks["left_hip"] + tracks["right_hip"]) / 2
    tracks["neck_center"] = (tracks["left_shoulder"] + tracks["right_shoulder"]) / 2
    tracks["trunk_center"] = (tracks["hips_center"] + tracks["neck_center"]) / 2
    tracks["head_center"] = (tracks["left_ear"] + tracks["right_ear"]) / 2
    return tracks, frame_count


def make_segments(face_names):
    segments = [
        Segment("hips", "hips_center", "trunk_center", None),
        Segment("spine", "trunk_center", "neck_center", "hips"),
        Segment("head", "neck_center", "head_center", "spine"),
    ]
    for side, suffix in (("left", ".L"), ("right", ".R")):
        segments += [
            Segment("clavicle" + suffix, "neck_center", f"{side}_shoulder", "spine"),
            Segment("upper_arm" + suffix, f"{side}_shoulder", f"{side}_elbow", "clavicle" + suffix),
            Segment("forearm" + suffix, f"{side}_elbow", f"{side}_wrist", "upper_arm" + suffix),
            Segment("pelvis" + suffix, "hips_center", f"{side}_hip", "hips"),
            Segment("thigh" + suffix, f"{side}_hip", f"{side}_knee", "pelvis" + suffix),
            Segment("shin" + suffix, f"{side}_knee", f"{side}_ankle", "thigh" + suffix),
            Segment("foot" + suffix, f"{side}_ankle", f"{side}_big_toe", "shin" + suffix),
        ]
        hand = f"{side}_hand."
        group = f"{side.title()} hand"
        palm = "hand" + suffix
        segments.append(Segment(palm, hand + "hand_root", hand + "middle_finger1", "forearm" + suffix, group))
        for finger in ("thumb", "forefinger", "middle_finger", "ring_finger", "pinky_finger"):
            parent = palm
            proximal_points = [hand + "hand_root", *(f"{hand}{finger}{n}" for n in range(1, 4))]
            for n, proximal in enumerate(proximal_points, 1):
                name = f"{finger}.{n:02d}{suffix}"
                segments.append(Segment(name, proximal, f"{hand}{finger}{n}", parent, group))
                parent = name

    segments.extend(Segment(name, name, None, "head", "Face") for name in face_names)
    return segments


def segment_samples(tracks, segment):
    heads = tracks[segment.head]
    if segment.tail is None:
        return heads, None, np.isfinite(heads).all(axis=1)
    axes = tracks[segment.tail] - heads
    valid = np.isfinite(heads).all(axis=1) & np.isfinite(axes).all(axis=1) & (np.linalg.norm(axes, axis=1) > 1e-6)
    return heads, axes, valid


def build_rig(tracks, segments, frame_count, recording_name):
    bpy.ops.wm.read_factory_settings(use_empty=True)
    scene = bpy.context.scene
    scene.unit_settings.system = "METRIC"
    scene.frame_start = 1
    scene.frame_end = frame_count
    armature = bpy.data.armatures.new("RTMPose")
    armature.display_type = "STICK"
    rig = bpy.data.objects.new("RTMPose", armature)
    scene.collection.objects.link(rig)
    bpy.context.view_layer.objects.active = rig
    rig.select_set(True)
    rig.show_in_front = True

    samples = {segment.name: segment_samples(tracks, segment) for segment in segments}
    coverage = np.sum([valid for _, _, valid in samples.values()], axis=0)
    best_frames = np.flatnonzero(coverage == coverage.max())
    reference = int(best_frames[len(best_frames) // 2])
    included = {}
    parents = {}
    bpy.ops.object.mode_set(mode="EDIT")
    for segment in segments:
        heads, axes, valid = samples[segment.name]
        parents[segment.name] = segment.parent
        if not valid.any():
            continue
        first = reference if valid[reference] else int(np.flatnonzero(valid)[0])
        bone = armature.edit_bones.new(segment.name)
        bone.head = Vector(heads[first])
        bone.tail = bone.head + (Vector(axes[first]) if axes is not None else Vector((0, 0, 0.006)))
        bone.inherit_scale = "NONE"
        parent = segment.parent
        while parent is not None and parent not in included:
            parent = parents[parent]
        if parent is not None:
            bone.parent = armature.edit_bones[parent]
        included[segment.name] = segment
    bpy.ops.object.mode_set(mode="OBJECT")
    if not included:
        raise ValueError("No valid RTMPose points to export")

    for group in dict.fromkeys(segment.group for segment in included.values()):
        collection = armature.collections.new(group)
        for name, segment in included.items():
            if segment.group == group:
                collection.assign(armature.bones[name])

    last_basis = {}
    last_quaternion = {}
    for frame in range(frame_count):
        poses = {}
        for name, segment in included.items():
            pose = rig.pose.bones[name]
            bone = pose.bone
            parent_args = {} if bone.parent is None else {
                "parent_matrix": poses[bone.parent.name],
                "parent_matrix_local": bone.parent.matrix_local,
            }
            heads, axes, valid = samples[name]
            if valid[frame]:
                rotation = bone.matrix_local.to_quaternion()
                scale = (1.0, 1.0, 1.0)
                if axes is not None:
                    axis = Vector(axes[frame])
                    rotation = (bone.tail_local - bone.head_local).rotation_difference(axis) @ rotation
                    scale = (1.0, axis.length / bone.length, 1.0)
                elif bone.parent is not None:
                    rotation = poses[bone.parent.name].to_quaternion() @ bone.parent.matrix_local.to_quaternion().inverted() @ rotation
                target = Matrix.LocRotScale(Vector(heads[frame]), rotation, scale)
                basis = bone.convert_local_to_pose(target, bone.matrix_local, invert=True, **parent_args)
                last_basis[name] = basis
            else:
                # With no observation, hold the last local pose relative to the parent.
                basis = last_basis.get(name, Matrix.Identity(4))
            poses[name] = bone.convert_local_to_pose(basis, bone.matrix_local, **parent_args)
            location, quaternion, scale = basis.decompose()
            if name in last_quaternion:
                quaternion.make_compatible(last_quaternion[name])
            last_quaternion[name] = quaternion.copy()
            pose.location = location
            pose.rotation_mode = "QUATERNION"
            pose.rotation_quaternion = quaternion
            pose.scale = scale
            for channel in ("location", "rotation_quaternion", "scale"):
                pose.keyframe_insert(data_path=channel, frame=frame + 1, group=name)

    rig.animation_data.action.name = f"{recording_name} RTMPose"
    rig["Recording"] = recording_name
    rig["Missing data"] = "Missing observations hold the last available local pose"
    rig["Face"] = "Animated RTMPose landmarks parented to the head"
    return scene, rig, reference + 1


def set_view(rig):
    points = [bone.head.copy() for bone in rig.pose.bones if "Body" in bone.bone.collections]
    if not points:
        return
    center = sum(points, Vector((0, 0, 0))) / len(points)
    distance = max(1.0, 2.5 * max((point - center).length for point in points))
    view = Vector((0.3, -1.0, 0.25)).to_track_quat("Z", "Y")
    for screen in bpy.data.screens:
        for area in screen.areas:
            if area.type == "VIEW_3D" and area.spaces.active.region_3d is not None:
                region = area.spaces.active.region_3d
                region.view_location = center
                region.view_distance = distance
                region.view_rotation = view


def export_scene(destination, options):
    tracks, count = load_trajectories(options)
    segments = make_segments(options["tracked_points"]["face"])
    scene, rig, reference = build_rig(tracks, segments, count, options["recording_name"])
    scene.render.fps = round(options["fps"])
    scene.render.fps_base = scene.render.fps / options["fps"]
    scene.frame_set(reference)
    set_view(rig)
    bpy.ops.wm.save_as_mainfile(filepath=str(destination))

    model_dir = destination.parent / "3d_models"
    for model_format in options["formats"]:
        model_dir.mkdir(exist_ok=True)
        filepath = str(model_dir / f"{options['recording_name']}.{model_format}")
        if model_format == "fbx":
            bpy.ops.export_scene.fbx(filepath=filepath, use_selection=True, add_leaf_bones=False,
                                     bake_anim_use_all_actions=False, bake_anim_use_nla_strips=False,
                                     bake_anim_simplify_factor=0.0)
        elif model_format == "bvh":
            bpy.ops.export_anim.bvh(filepath=filepath, frame_start=scene.frame_start, frame_end=scene.frame_end)
    print(f"Exported {len(rig.pose.bones)} animated bones across {count} frames")


if __name__ == "__main__":
    output, config = sys.argv[sys.argv.index("--") + 1:]
    export_scene(Path(output), json.loads(config))
