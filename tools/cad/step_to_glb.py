﻿﻿﻿"""把 STEP 总成转换成上位机用的分组三维资产。

链路: STEP --(FreeCAD)--> 分组三角面 --(本脚本)--> GLB --(balsam)--> Qt .mesh

为什么必须落到 .mesh: PyQt6 的 Qt 里没有 glTF 资源导入插件(plugins/assetimporters
下只有 assimp.dll), Model.source 直接指向 .glb 会报 "Mesh file invalid"; 而
balsam 烘出来的 .mesh 由内置加载器读取, 在 Qt 6.7 与 6.11 上都能正常显示。

用法(必须用 FreeCADCmd 跑, 并用 --pass 传一个作业 JSON):

  "C:\\Program Files\\FreeCAD 1.1\\bin\\FreeCADCmd.exe" tools/cad/step_to_glb.py ^
      --pass step_job.json

作业 JSON 字段: step / out / config / deflection / skip_small / list
balsam 路径可由环境变量 BALSAM_PATH 指定, 否则自动在 C:\\Qt 下找。

产物:
  <out>/meshes/housing_mesh.mesh  静止件
  <out>/meshes/rotor_mesh.mesh    转子组, 已平移到回转轴原点
  <out>/meshes/output_mesh.mesh   输出端, 已平移到回转轴原点
  <out>/model_config.json         减速比/旋向/配色/相机/地面, 供面板读取

分组规则见 config JSON: 按零件名正则归组, 先匹配先赢, 兜底组为 rotating=false
的那一组。首次转换建议先用 "list": true 打印零件名, 再写规则。
"""

import argparse
import glob
import json
import math
import os
import re
import shutil
import struct
import subprocess
import sys


def _find_balsam():
    """定位 Qt SDK 的 balsam.exe(把 glTF 烘成 Qt .mesh)。"""
    env = os.environ.get("BALSAM_PATH")
    if env and os.path.isfile(env):
        return env
    found = shutil.which("balsam")
    if found:
        return found
    for pattern in (r"C:\Qt\*\*\bin\balsam.exe", r"C:\Qt\*\bin\balsam.exe"):
        hits = sorted(glob.glob(pattern))
        if hits:
            return hits[0]
    return None

# ---------------------------------------------------------------- GLB 写入


def _smooth_normals(positions, indices):
    """按面积加权累加面法线, 得到平滑顶点法线(CAD 圆柱面需要平滑才像渲染图)。"""
    normals = [[0.0, 0.0, 0.0] for _ in range(len(positions))]
    for i in range(0, len(indices), 3):
        a, b, c = indices[i], indices[i + 1], indices[i + 2]
        pa, pb, pc = positions[a], positions[b], positions[c]
        ux, uy, uz = pb[0] - pa[0], pb[1] - pa[1], pb[2] - pa[2]
        vx, vy, vz = pc[0] - pa[0], pc[1] - pa[1], pc[2] - pa[2]
        nx = uy * vz - uz * vy
        ny = uz * vx - ux * vz
        nz = ux * vy - uy * vx
        for idx in (a, b, c):
            n = normals[idx]
            n[0] += nx
            n[1] += ny
            n[2] += nz
    out = []
    for n in normals:
        length = math.sqrt(n[0] * n[0] + n[1] * n[1] + n[2] * n[2])
        if length < 1e-12:
            out.append((0.0, 1.0, 0.0))
        else:
            out.append((n[0] / length, n[1] / length, n[2] / length))
    return out


def _hex_to_rgb(text, default=(0.62, 0.64, 0.67)):
    text = (text or "").strip().lstrip("#")
    if len(text) != 6:
        return default
    try:
        return (int(text[0:2], 16) / 255.0,
                int(text[2:4], 16) / 255.0,
                int(text[4:6], 16) / 255.0)
    except ValueError:
        return default


def write_glb(path, name, positions, indices, color, metalness, roughness):
    """写一个最小可用的 GLB: 单节点 + 单网格 + PBR 材质。"""
    normals = _smooth_normals(positions, indices)

    pos_bytes = b"".join(struct.pack("<3f", *p) for p in positions)
    nrm_bytes = b"".join(struct.pack("<3f", *n) for n in normals)
    idx_bytes = b"".join(struct.pack("<I", i) for i in indices)

    min_xyz = [min(p[k] for p in positions) for k in range(3)]
    max_xyz = [max(p[k] for p in positions) for k in range(3)]

    blob = pos_bytes + nrm_bytes + idx_bytes
    while len(blob) % 4:
        blob += b"\x00"

    gltf = {
        "asset": {"version": "2.0", "generator": "jm step_to_glb"},
        "scene": 0,
        "scenes": [{"nodes": [0]}],
        "nodes": [{"name": name, "mesh": 0}],
        "meshes": [{
            "name": name,
            "primitives": [{
                "attributes": {"POSITION": 0, "NORMAL": 1},
                "indices": 2,
                "material": 0,
            }],
        }],
        "materials": [{
            "name": name,
            "pbrMetallicRoughness": {
                "baseColorFactor": [color[0], color[1], color[2], 1.0],
                "metallicFactor": float(metalness),
                "roughnessFactor": float(roughness),
            },
        }],
        "bufferViews": [
            {"buffer": 0, "byteOffset": 0, "byteLength": len(pos_bytes), "target": 34962},
            {"buffer": 0, "byteOffset": len(pos_bytes), "byteLength": len(nrm_bytes),
             "target": 34962},
            {"buffer": 0, "byteOffset": len(pos_bytes) + len(nrm_bytes),
             "byteLength": len(idx_bytes), "target": 34963},
        ],
        "accessors": [
            {"bufferView": 0, "componentType": 5126, "count": len(positions),
             "type": "VEC3", "min": min_xyz, "max": max_xyz},
            {"bufferView": 1, "componentType": 5126, "count": len(normals), "type": "VEC3"},
            {"bufferView": 2, "componentType": 5125, "count": len(indices), "type": "SCALAR"},
        ],
        "buffers": [{"byteLength": len(blob)}],
    }

    json_bytes = json.dumps(gltf, separators=(",", ":")).encode("utf-8")
    while len(json_bytes) % 4:
        json_bytes += b" "

    total = 12 + 8 + len(json_bytes) + 8 + len(blob)
    with open(path, "wb") as f:
        f.write(b"glTF")
        f.write(struct.pack("<II", 2, total))
        f.write(struct.pack("<I", len(json_bytes)))
        f.write(b"JSON")
        f.write(json_bytes)
        f.write(struct.pack("<I", len(blob)))
        f.write(b"BIN\x00")
        f.write(blob)


# ---------------------------------------------------------------- STEP 处理


def _y_up(vec):
    """FreeCAD/STEP 是 Z 轴向上, glTF 是 Y 轴向上: (x, y, z) -> (x, z, -y)，单位 mm->m。"""
    return (vec.x / 1000.0, vec.z / 1000.0, -vec.y / 1000.0)


def collect_solids(doc, deflection, skip_small_mm):
    """遍历文档, 返回 [(零件名, 顶点列表, 三角面列表)]。"""
    out = []
    for obj in doc.Objects:
        shape = getattr(obj, "Shape", None)
        if shape is None or not shape.Faces:
            continue
        try:
            bb = shape.BoundBox
            if max(bb.XLength, bb.YLength, bb.ZLength) < skip_small_mm:
                continue
            verts, facets = shape.tessellate(deflection)
        except Exception as exc:  # 个别坏面不影响整体
            print("  [skip] %s: %s" % (obj.Name, exc))
            continue
        try:
            place = obj.getGlobalPlacement()
        except Exception:
            place = obj.Placement
        pts = [_y_up(place.multVec(v)) for v in verts]
        tris = [(f[0], f[1], f[2]) for f in facets]
        out.append((obj.Label or obj.Name, pts, tris))
    return out


def group_rule(name, groups, default_name):
    for g in groups:
        for pat in g.get("patterns") or []:
            if not pat:
                continue
            try:
                if re.search(pat, name, re.IGNORECASE):
                    return g["name"]
            except re.error:
                if pat.lower() in name.lower():
                    return g["name"]
    return default_name


def build_group_mesh(solids, pivot):
    positions = []
    indices = []
    for _name, pts, tris in solids:
        base = len(positions)
        positions.extend((p[0] - pivot[0], p[1] - pivot[1], p[2] - pivot[2]) for p in pts)
        for t in tris:
            indices.extend((base + t[0], base + t[1], base + t[2]))
    return positions, indices


def _resolve_args():
    """FreeCADCmd 的 --pass 只接一个参数, 所以正式用法是传一个作业 JSON:

      FreeCADCmd step_to_glb.py --pass job.json

    也兼容直接传命令行参数(便于调试)。
    """
    argv = [a for a in sys.argv[1:] if a and not a.lower().endswith(".py")]
    for a in argv:
        if a.lower().endswith(".json") and os.path.isfile(a):
            with open(a, encoding="utf-8-sig") as f:
                job = json.load(f)
            job.setdefault("deflection", 0.25)
            job.setdefault("skip_small", 0.6)
            job.setdefault("list", False)
            return job

    ap = argparse.ArgumentParser()
    ap.add_argument("--step", required=False, help="输入 STEP 总成路径")
    ap.add_argument("--out", required=False, help="输出资产目录")
    ap.add_argument("--config", required=False, help="分组/配色配置 JSON")
    ap.add_argument("--deflection", type=float, default=0.25, help="三角化线性公差(mm)")
    ap.add_argument("--skip-small", type=float, default=0.6, help="小于该尺寸(mm)的零件跳过")
    ap.add_argument("--list", action="store_true", help="只打印零件名清单, 不转换")
    return vars(ap.parse_args(argv))


def main():
    args = _resolve_args()
    step = args.get("step")
    out = args.get("out")
    config = args.get("config")

    try:
        import FreeCAD
        import Import
    except ImportError:
        print("必须用 FreeCADCmd 运行本脚本, 例如:")
        print('  "C:\\Program Files\\FreeCAD 1.1\\bin\\FreeCADCmd.exe" '
              'tools/cad/step_to_glb.py --pass job.json')
        return 2

    if not step or not os.path.isfile(step):
        print("缺少 step 或文件不存在: %s" % step)
        return 2

    doc = FreeCAD.newDocument("conv")
    Import.insert(step, doc.Name)
    doc.recompute()
    print("导入完成: %d 个对象" % len(doc.Objects))

    solids = collect_solids(doc, args["deflection"], args["skip_small"])
    print("可转换实体: %d" % len(solids))

    if args.get("list"):
        for name, pts, tris in sorted(solids, key=lambda s: -len(s[2])):
            print("%7d 面  %s" % (len(tris), name))
        return 0

    if not out or not config:
        print("转换需要 out 和 config")
        return 2

    with open(config, encoding="utf-8-sig") as f:
        cfg = json.load(f)

    groups = cfg.get("groups") or []
    default_name = None
    for g in groups:
        if not g.get("rotating"):
            default_name = g["name"]
            break
    if default_name is None:
        default_name = groups[0]["name"] if groups else "housing"

    buckets = {g["name"]: [] for g in groups}
    for solid in solids:
        buckets[group_rule(solid[0], groups, default_name)].append(solid)

    os.makedirs(out, exist_ok=True)
    tmp_dir = os.path.join(out, "_src")
    os.makedirs(tmp_dir, exist_ok=True)
    default_pivot = cfg.get("pivot") or [0.0, 0.0, 0.0]
    gmin = [1e9, 1e9, 1e9]
    gmax = [-1e9, -1e9, -1e9]
    total_tris = 0
    for g in groups:
        items = buckets.get(g["name"]) or []
        if not items:
            print("  [warn] 组 %s 没有零件" % g["name"])
            continue
        pivot = g.get("pivot") or ([0.0, 0.0, 0.0] if not g.get("rotating") else default_pivot)
        pivot = [float(pivot[0]) / 1000.0, float(pivot[2]) / 1000.0, -float(pivot[1]) / 1000.0]
        positions, indices = build_group_mesh(items, pivot)
        for p in positions:
            for k in range(3):
                wx = p[k] + pivot[k]
                if wx < gmin[k]:
                    gmin[k] = wx
                if wx > gmax[k]:
                    gmax[k] = wx
        tris = len(indices) // 3
        total_tris += tris
        path = os.path.join(tmp_dir, "%s.glb" % g["name"])
        write_glb(path, g["name"], positions, indices,
                  _hex_to_rgb(g.get("color")),
                  g.get("metalness", 0.85), g.get("roughness", 0.35))
        print("  %-10s %7d 面  (glb %d 个零件)" % (g["name"], tris, len(items)))

    # GLB -> Qt .mesh: PyQt6 的 Qt 不带 glTF 导入插件, Model.source 直接读 .glb 会
    # 报 "Mesh file invalid", 必须先用 balsam(Qt SDK 自带)烘成 .mesh。
    balsam = _find_balsam()
    if not balsam:
        print("[error] 找不到 balsam.exe, 请设置环境变量 BALSAM_PATH 指向 Qt SDK 的 balsam.exe")
        return 3
    print("balsam: %s" % balsam)
    env = dict(os.environ)
    env["PATH"] = os.path.dirname(balsam) + os.pathsep + env.get("PATH", "")
    for name in list(buckets.keys()):
        src = os.path.join(tmp_dir, "%s.glb" % name)
        if not os.path.isfile(src):
            continue
        r = subprocess.run([balsam, src, "-o", out], env=env,
                           capture_output=True, text=True)
        if r.returncode != 0:
            print("  [error] balsam %s: %s" % (name, (r.stderr or r.stdout).strip()[:300]))
    # balsam 顺带生成的 QML 组件不需要, 清掉
    for f in glob.glob(os.path.join(out, "*.qml")):
        try:
            os.remove(f)
        except OSError:
            pass
    shutil.rmtree(tmp_dir, ignore_errors=True)

    size = max(gmax[k] - gmin[k] for k in range(3)) if gmin[0] < 1e8 else 0.1
    dist = round(size * 2.4, 4)
    panel_cfg = {
        "ratio": cfg.get("ratio", 19.6),
        "direction": cfg.get("direction", -1),
        "z_up": False,
        "clear_color": cfg.get("clear_color", "#0B1018"),
        "camera": cfg.get("camera") or {"distance": dist, "yaw": -32, "pitch": 16},
        # 地面: Qt 内置 #Rectangle 是 100 单位见方, 缩放要按相机距离折算
        "ground": cfg.get("ground") or {
            "y": round(gmin[1] - size * 0.01, 4),
            "scale": round(dist * 4.0 / 100.0, 6)},
        "parts": {},
    }
    for g in groups:
        panel_cfg["parts"][g["name"]] = {
            "file": "meshes/%s_mesh.mesh" % g["name"],
            "color": g.get("color", "#9AA0A8"),
            "metalness": g.get("metalness", 0.85),
            "roughness": g.get("roughness", 0.35),
        }
    cfg_path = os.path.join(out, "model_config.json")
    with open(cfg_path, "w", encoding="utf-8") as f:
        json.dump(panel_cfg, f, ensure_ascii=False, indent=2)

    print("合计 %d 面, 尺寸 %.3f m, 配置写入 %s" % (total_tris, size, cfg_path))
    return 0


# FreeCADCmd 执行脚本时 __name__ 不是 "__main__", 所以这里直接调用
main()
