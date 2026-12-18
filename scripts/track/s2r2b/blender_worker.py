#!/usr/bin/env python3
"""RSI-S2-R2b 交互式 Blender 渲染 worker（对比-修正闭环用；一轮进程内多次渲染，避免每评估重启 Blender）。

用法: blender -b --factory-startup -P blender_worker.py
协议（stdin/stdout 逐行 JSON）：
  -> {"cmd":"init","camera":{"R_wc":...,"o":...,"K":...,"W":W,"H":H}}
  <- {"ok":true}
  -> {"cmd":"render","mode":"mask"|"rgb","out":"/path.png","center":[x,y,z],"radius":r,"height":h,
      "material_rgb":[r,g,b]}
  <- {"ok":true,"out":"/path.png"}
  -> {"cmd":"quit"}
渲染设置与 Q34 的 blender_render_mask.py 保持一致（同相机/分辨率/EEVEE/灯光/背景）。
"""
import json
import sys

import bpy
import numpy as np
from mathutils import Matrix, Vector


def main():
    cam = None
    scene = bpy.context.scene
    world = None
    sun = None
    obj = None
    mat = None

    def out(obj_):
        sys.stdout.write("##S2R2B##" + json.dumps(obj_, ensure_ascii=False) + "\n")
        sys.stdout.flush()

    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        req = json.loads(line)
        cmd = req.get("cmd")
        if cmd == "quit":
            out({"ok": True})
            break
        if cmd == "init":
            cap = req["camera"]
            R_wc = np.array(cap["R_wc"], float)
            o = np.array(cap["o"], float)
            K = np.array(cap["K"], float)
            W, H = int(cap["W"]), int(cap["H"])
            bpy.ops.wm.read_factory_settings(use_empty=True)
            scene = bpy.context.scene
            bpy.ops.mesh.primitive_cylinder_add(vertices=48, radius=0.05, depth=0.1, location=(0, 0, 0))
            obj = bpy.context.active_object
            mat = bpy.data.materials.new("cand")
            mat.use_nodes = True
            obj.data.materials.append(mat)
            c_w = -R_wc @ o
            R_bw = R_wc @ np.diag([1.0, -1.0, -1.0])
            cam_data = bpy.data.cameras.new("cam")
            cam = bpy.data.objects.new("cam", cam_data)
            scene.collection.objects.link(cam)
            cam_data.lens = float(K[0, 0]) / W * 36.0
            cam_data.sensor_width = 36.0
            cam_data.sensor_fit = "HORIZONTAL"
            M = Matrix(R_bw.tolist()).to_4x4()
            M.translation = tuple(float(v) for v in c_w)
            cam.matrix_world = M
            scene.camera = cam
            scene.render.engine = "BLENDER_EEVEE_NEXT"
            scene.render.resolution_x = W
            scene.render.resolution_y = H
            scene.render.resolution_percentage = 100
            scene.render.image_settings.file_format = "PNG"
            scene.render.film_transparent = False
            world = bpy.data.worlds.new("World")
            world.use_nodes = True
            scene.world = world
            sun_data = bpy.data.lights.new("sun", "SUN")
            sun = bpy.data.objects.new("sun", sun_data)
            scene.collection.objects.link(sun)
            sun.rotation_euler = (0.7, 0.2, 0.5)
            sun_data.energy = 2.0
            out({"ok": True})
            continue
        if cmd == "render":
            center = [float(v) for v in req["center"]]
            radius = float(req["radius"])
            height = float(req["height"])
            obj.location = tuple(center)
            obj.scale = (radius / 0.05, radius / 0.05, height / 0.1)
            axis = req.get("axis")
            if axis:
                obj.rotation_mode = "QUATERNION"
                obj.rotation_quaternion = Vector([float(v) for v in axis]).normalized().to_track_quat("Z", "Y")
            else:
                obj.rotation_mode = "XYZ"
                obj.rotation_euler = (0.0, 0.0, 0.0)
            bsdf = mat.node_tree.nodes.get("Principled BSDF")
            bg = world.node_tree.nodes["Background"]
            if req["mode"] == "mask" and req.get("engine") == "workbench":
                scene.render.engine = "BLENDER_WORKBENCH"
                sh = scene.display.shading
                sh.light = "FLAT"
                sh.color_type = "SINGLE"
                sh.single_color = (1.0, 1.0, 1.0)
                sh.background_type = "VIEWPORT"
                sh.background_color = (0.0, 0.0, 0.0)
                scene.render.filepath = req["out"]
                bpy.ops.render.render(write_still=True)
                out({"ok": True, "out": req["out"]})
                continue
            if req["mode"] == "mask":
                scene.render.engine = "BLENDER_EEVEE_NEXT"
                bsdf.inputs["Base Color"].default_value = (0, 0, 0, 1)
                bsdf.inputs["Emission Color"].default_value = (1, 1, 1, 1)
                bsdf.inputs["Emission Strength"].default_value = 1.0
                bg.inputs[0].default_value = (0, 0, 0, 1)
                bg.inputs[1].default_value = 0.0
                sun.hide_render = True
            else:
                col = req.get("material_rgb", [0.5, 0.5, 0.5])
                bsdf.inputs["Base Color"].default_value = (col[0], col[1], col[2], 1)
                bsdf.inputs["Emission Strength"].default_value = 0.0
                bsdf.inputs["Roughness"].default_value = 0.9
                bg.inputs[0].default_value = (0.5, 0.5, 0.5, 1)
                bg.inputs[1].default_value = 0.8
                sun.hide_render = False
            scene.render.filepath = req["out"]
            bpy.ops.render.render(write_still=True)
            out({"ok": True, "out": req["out"]})
            continue
        out({"ok": False, "error": f"unknown cmd {cmd}"})


if __name__ == "__main__":
    main()
