"""Запускается внутри Blender:  blender -b --factory-startup --python blender_job.py -- job.json

job.json:
  op:               "script"  — выполнить bpy-скрипт (его пишет ИИ) и экспортировать сцену
                    "process" — открыть input (GLB) и обработать: размер, полигоны, формат
                    "ap1"     — собрать модель из описания AP1 (формат ai-pro-1, см. ap1_geom.py)
  script:           код Python (для op=script)
  model:            JSON-модель AP1 (для op=ap1)
  input:            путь к GLB (для op=process)
  out_glb:          куда сохранить GLB для просмотра
  out_extra:        доп. файл (fbx / obj / blend / usdz / stl), необязательно
  out_extras:       список доп. файлов (для упаковки ZIP)
  height_m:         подогнать высоту модели (м), необязательно
  target_polycount: уменьшить число треугольников до этого значения (Decimate), необязательно
  quads:            после уменьшения собрать треугольники в квады
  report:           куда записать JSON со статистикой
"""
import json
import math
import os
import sys
import traceback

import bpy

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

args = json.load(open(sys.argv[sys.argv.index("--") + 1], encoding="utf-8"))
report = {"ok": False}


def meshes():
    return [o for o in bpy.context.scene.objects if o.type == "MESH"]


def tri_count():
    dg = bpy.context.evaluated_depsgraph_get()
    n = 0
    for o in meshes():
        e = o.evaluated_get(dg)
        m = e.to_mesh()
        n += sum(len(p.vertices) - 2 for p in m.polygons)
        e.to_mesh_clear()
    return n


def bbox():
    from mathutils import Vector
    lo, hi = Vector((1e18, 1e18, 1e18)), Vector((-1e18, -1e18, -1e18))
    for o in meshes():
        for c in o.bound_box:
            w = o.matrix_world @ Vector(c)
            lo = Vector(map(min, lo, w))
            hi = Vector(map(max, hi, w))
    return lo, hi


def apply_all_modifiers():
    for o in meshes():
        bpy.context.view_layer.objects.active = o
        for m in list(o.modifiers):
            try:
                with bpy.context.temp_override(object=o, active_object=o):
                    bpy.ops.object.modifier_apply(modifier=m.name)
            except Exception:
                try:
                    bpy.ops.object.modifier_apply(modifier=m.name)
                except Exception:
                    o.modifiers.remove(m)


def decimate(target, quads):
    cur = tri_count()
    if not target or cur <= target:
        return
    ratio = max(0.01, target / cur)
    for o in meshes():
        md = o.modifiers.new("AutoDecimate", "DECIMATE")
        md.ratio = ratio
    apply_all_modifiers()
    if quads:
        for o in meshes():
            bpy.ops.object.select_all(action="DESELECT")
            o.select_set(True)
            bpy.context.view_layer.objects.active = o
            bpy.ops.object.mode_set(mode="EDIT")
            bpy.ops.mesh.select_all(action="SELECT")
            bpy.ops.mesh.tris_convert_to_quads()
            bpy.ops.object.mode_set(mode="OBJECT")


def fit_height(h):
    if not h or not meshes():
        return
    lo, hi = bbox()
    cur = hi.z - lo.z
    if cur <= 1e-6:
        return
    f = h / cur
    for o in bpy.context.scene.objects:
        if o.parent is None:
            o.scale = o.scale * f
            o.location = o.location * f
    bpy.context.view_layer.update()
    lo, hi = bbox()
    for o in bpy.context.scene.objects:  # ставим на «пол» и в центр
        if o.parent is None:
            o.location.z -= lo.z
            o.location.x -= (lo.x + hi.x) / 2
            o.location.y -= (lo.y + hi.y) / 2


def export_extra(path):
    ext = path.rsplit(".", 1)[-1].lower()
    if ext == "fbx":
        bpy.ops.export_scene.fbx(filepath=path, path_mode="COPY", embed_textures=True, apply_scale_options="FBX_SCALE_ALL")
    elif ext == "obj":
        bpy.ops.wm.obj_export(filepath=path)
    elif ext == "stl":
        bpy.ops.wm.stl_export(filepath=path)
    elif ext in ("usdz", "usd", "usdc"):
        bpy.ops.wm.usd_export(filepath=path)
    elif ext == "blend":
        bpy.ops.file.pack_all()
        bpy.ops.wm.save_as_mainfile(filepath=path, compress=True)


def build_ap1(model):
    """AP1 (Y — вверх) -> объекты Blender (Z — вверх). Одна деталь/копия = один объект, затем всё объединяется."""
    import ap1_geom
    meshes, errors = ap1_geom.build(model)

    def lin(rgb):  # цвета AP1 — sRGB (#rrggbb), а Blender ждёт линейные значения
        return tuple(c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in rgb)

    mats = {}
    for mid, m in (model.get("materials") or {}).items():
        if not isinstance(m, dict):
            continue
        mat = bpy.data.materials.new(str(mid))
        mat.use_nodes = True
        bsdf = mat.node_tree.nodes.get("Principled BSDF")
        r, g, b = lin(ap1_geom.hex_rgb(m.get("color")))
        mat.diffuse_color = (r, g, b, 1)
        if bsdf:
            bsdf.inputs["Base Color"].default_value = (r, g, b, 1)
            bsdf.inputs["Metallic"].default_value = max(0.0, min(1.0, ap1_geom._num(m.get("metal"), 0)))
            bsdf.inputs["Roughness"].default_value = max(0.0, min(1.0, ap1_geom._num(m.get("rough"), 0.6)))
            if m.get("emissive"):
                er, eg, eb = lin(ap1_geom.hex_rgb(m.get("emissive"), (0, 0, 0)))
                for key in ("Emission Color", "Emission"):
                    if key in bsdf.inputs:
                        bsdf.inputs[key].default_value = (er, eg, eb, 1)
                        break
                if "Emission Strength" in bsdf.inputs:
                    bsdf.inputs["Emission Strength"].default_value = ap1_geom._num(m.get("emit_strength"), 2.0)
        mats[str(mid)] = mat
    def default_mat():
        if "__default" not in mats:
            m = bpy.data.materials.new("default")
            m.diffuse_color = (0.32, 0.32, 0.32, 1)
            mats["__default"] = m
        return mats["__default"]

    objs = []
    for mm in meshes:
        me = bpy.data.meshes.new(mm["name"])
        me.from_pydata([(x, -z, y) for x, y, z in mm["verts"]], [], mm["faces"])
        for poly, sm in zip(me.polygons, mm["smooth"]):
            poly.use_smooth = bool(sm)
        me.validate()
        if any(mm["smooth"]):
            try:
                me.set_sharp_from_angle(angle=math.radians(40))
            except Exception:
                pass
        ob = bpy.data.objects.new(mm["name"], me)
        bpy.context.scene.collection.objects.link(ob)
        me.materials.append(mats.get(str(mm.get("mat"))) or default_mat())
        if mm["bevel"] > 0:
            bv = ob.modifiers.new("Bevel", "BEVEL")
            bv.width = mm["bevel"]
            bv.segments = 2
            bv.limit_method = "ANGLE"
            bv.angle_limit = math.radians(35)
        objs.append(ob)
    apply_all_modifiers()
    joined = len(objs) == 1
    if len(objs) > 1 and model.get("join", True):  # одна модель = один объект (удобно для Roblox Studio / Unity)
        for ob in bpy.context.scene.objects:
            ob.select_set(ob in objs)
        bpy.context.view_layer.objects.active = objs[0]
        try:
            with bpy.context.temp_override(active_object=objs[0], object=objs[0], selected_objects=objs,
                                           selected_editable_objects=objs):
                bpy.ops.object.join()
            joined = True
        except Exception as e:
            report["join_error"] = str(e)[:200]
    if joined:
        ob = bpy.context.view_layer.objects.active or objs[0]
        title = str(model.get("title") or "Model")[:60]
        ob.name = title
        ob.data.name = title
    bpy.context.view_layer.update()
    lo, hi = bbox()  # поставить на пол
    for o in meshes_list():
        o.location.z -= lo.z
    report["ap1_warnings"] = errors[:10]


def meshes_list():
    return [o for o in bpy.context.scene.objects if o.type == "MESH" and o.parent is None]


try:
    bpy.ops.wm.read_factory_settings(use_empty=True)
    if args["op"] == "ap1":
        build_ap1(args["model"])
    elif args["op"] == "script":
        g = {"__name__": "__main__", "bpy": bpy}
        exec(compile(args["script"], "<скрипт ИИ>", "exec"), g)
        if bpy.context.object and bpy.context.object.mode != "OBJECT":
            bpy.ops.object.mode_set(mode="OBJECT")
    else:
        bpy.ops.import_scene.gltf(filepath=args["input"])
    if not meshes():
        raise RuntimeError("В сцене нет ни одного меша — скрипт ничего не построил")
    apply_all_modifiers()
    fit_height(args.get("height_m"))
    decimate(args.get("target_polycount"), args.get("quads"))
    bpy.ops.export_scene.gltf(filepath=args["out_glb"], export_format="GLB", export_apply=True)
    for path in ([args["out_extra"]] if args.get("out_extra") else []) + list(args.get("out_extras") or []):
        try:
            export_extra(path)
        except Exception as e:
            report.setdefault("extra_error", "")
            report["extra_error"] += "%s: %s; " % (path.rsplit(".", 1)[-1], str(e)[:200])
    lo, hi = bbox()
    report.update(ok=True, triangles=tri_count(), objects=len(meshes()),
                  size=[round(hi.x - lo.x, 3), round(hi.y - lo.y, 3), round(hi.z - lo.z, 3)])
except Exception as e:
    tb = traceback.format_exc()
    report.update(ok=False, error="%s: %s" % (type(e).__name__, e), trace=tb[-1500:])
    print(tb, file=sys.stderr)

with open(args["report"], "w", encoding="utf-8") as f:
    json.dump(report, f, ensure_ascii=False)
