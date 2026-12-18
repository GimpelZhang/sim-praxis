#!/usr/bin/env python3
"""Blender 4.5.15 渲染辅助：按参考相机与候选圆柱参数渲染掩码/RGB（compare-correct 闭环用）。

用法: blender -b --factory-startup -P blender_render_mask.py -- <params.json>
params.json: {"mode":"mask"|"rgb","out":"...png","center":[x,y,z],"radius":r,"height":h,
              "material_rgb":[r,g,b],"camera":{"R_wc":[[...]],"o":[...],"K":[[...]],"W":W,"H":H}}
"""
import json
import sys

import bpy
import numpy as np
from mathutils import Matrix

args = sys.argv[sys.argv.index("--") + 1:]
params = json.load(open(args[0]))
cam_p = params["camera"]
R_wc = np.array(cam_p["R_wc"], float)
o = np.array(cam_p["o"], float)
K = np.array(cam_p["K"], float)
W, H = int(cam_p["W"]), int(cam_p["H"])

bpy.ops.wm.read_factory_settings(use_empty=True)
bpy.ops.mesh.primitive_cylinder_add(vertices=48, radius=float(params["radius"]),
                                    depth=float(params["height"]),
                                    location=[float(v) for v in params["center"]])
obj = bpy.context.active_object
mat = bpy.data.materials.new("cand")
mat.use_nodes = True
nodes = mat.node_tree.nodes
bsdf = nodes.get("Principled BSDF")
if params["mode"] == "mask":
    bsdf.inputs["Base Color"].default_value = (0, 0, 0, 1)
    bsdf.inputs["Emission Color"].default_value = (1, 1, 1, 1)
    bsdf.inputs["Emission Strength"].default_value = 1.0
else:
    col = params.get("material_rgb", [0.5, 0.5, 0.5])
    bsdf.inputs["Base Color"].default_value = (col[0], col[1], col[2], 1)
    bsdf.inputs["Roughness"].default_value = 0.9
obj.data.materials.append(mat)

# camera from calibrated reference pose: p_cam = R_wc^T (p_world - c_w); OpenCV axes x right, y down, z fwd
c_w = -R_wc @ o
R_bw = R_wc @ np.diag([1.0, -1.0, -1.0])
cam_data = bpy.data.cameras.new("cam")
cam = bpy.data.objects.new("cam", cam_data)
bpy.context.scene.collection.objects.link(cam)
cam_data.lens = float(K[0, 0]) / W * 36.0
cam_data.sensor_width = 36.0
cam_data.sensor_fit = "HORIZONTAL"
M = Matrix(R_bw.tolist()).to_4x4()
M.translation = tuple(float(v) for v in c_w)
cam.matrix_world = M
bpy.context.scene.camera = cam

sc = bpy.context.scene
sc.render.engine = "BLENDER_EEVEE_NEXT"
sc.render.resolution_x = W
sc.render.resolution_y = H
sc.render.resolution_percentage = 100
sc.render.image_settings.file_format = "PNG"
sc.render.film_transparent = False
world = bpy.data.worlds.new("World")
world.use_nodes = True
bg = world.node_tree.nodes["Background"]
if params["mode"] == "mask":
    bg.inputs[0].default_value = (0, 0, 0, 1)
    bg.inputs[1].default_value = 0.0
else:
    bg.inputs[0].default_value = (0.5, 0.5, 0.5, 1)
    bg.inputs[1].default_value = 0.8
    light_data = bpy.data.lights.new("sun", "SUN")
    light = bpy.data.objects.new("sun", light_data)
    bpy.context.scene.collection.objects.link(light)
    light.rotation_euler = (0.7, 0.2, 0.5)
    light_data.energy = 2.0
sc.world = world
sc.render.filepath = params["out"]
bpy.ops.render.render(write_still=True)
print("RENDER_OK", params["out"])
