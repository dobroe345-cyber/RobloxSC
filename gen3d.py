"""3D Agent: очередь задач генерации 3D-моделей (/3d/...).

Движки:
  - ИИ-3D: Meshy (MESHY_API_KEY) — текст/фото → 3D, текстуры, ремеш, риг+анимация;
           Tripo (TRIPO_API_KEY) — текст/фото → 3D.
  - Blender (BLENDER_BIN, ставится в Docker-образе) — выполнение bpy-скриптов (их пишет ИИ из чата),
           ремеш (Decimate), подгонка размера, экспорт в FBX / OBJ / STL / USDZ / blend.

Протокол для docs/3d.html:
  GET  /3d/health                -> {"ok":true,"ai":"meshy|tripo|null","blender":"4.2.3|null"}
  POST /3d/generate              -> {"id":"..."}
  GET  /3d/jobs/<id>             -> {"status":"queued|running|done|error","progress":0-100,"stage":"...",
                                     "result_url":"/3d/files/<id>.glb","download_url":"/3d/files/<id>.fbx"}
  POST /3d/jobs/<id>/cancel
  GET  /3d/files/<name>
"""
import base64
import json
import os
import shutil
import subprocess
import tempfile
import threading
import time
import uuid

import requests
from flask import Blueprint, Response, request, send_from_directory

bp3d = Blueprint("gen3d", __name__)

TOKEN = os.environ.get("PROXY_TOKEN", "")
MESHY_KEY = os.environ.get("MESHY_API_KEY", "").strip()
TRIPO_KEY = os.environ.get("TRIPO_API_KEY", "").strip()
BLENDER = os.environ.get("BLENDER_BIN", "") or shutil.which("blender") or ""
FILES_DIR = os.path.join(tempfile.gettempdir(), "files3d")
HERE = os.path.dirname(os.path.abspath(__file__))
os.makedirs(FILES_DIR, exist_ok=True)

JOBS = {}
BLENDER_LOCK = threading.Semaphore(1)  # на бесплатном Render памяти хватит только на один Blender
_blender_version = None

STYLE_HINT = {
    "realistic": "realistic, physically based materials, high detail",
    "stylized": "stylized game asset, hand-painted look",
    "cartoon": "cartoon style, bright colors, smooth simple shapes",
    "lowpoly": "low poly game asset, flat shading, simple shapes",
    "voxel": "voxel style, made of cubes",
    "sculpt": "digital sculpture, clay material",
    "roblox": "Roblox style game asset, blocky, simple bright materials",
}
EXTRA_FMT = ("fbx", "obj", "stl", "usdz", "blend")


class Cancelled(Exception):
    pass


# ---------- общее ----------
def cors(resp):
    resp.headers["Access-Control-Allow-Origin"] = "*"
    resp.headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
    resp.headers["Access-Control-Allow-Headers"] = request.headers.get("Access-Control-Request-Headers", "*")
    resp.headers["Access-Control-Max-Age"] = "86400"
    return resp


def jresp(obj, code=200):
    return cors(Response(json.dumps(obj, ensure_ascii=False), status=code, mimetype="application/json"))


def auth_error():
    if not TOKEN:
        return None
    h = request.headers.get("Authorization", "")
    got = h[7:].strip() if h.lower().startswith("bearer ") else request.args.get("t", "")
    if got != TOKEN:
        return jresp({"error": "Неверный токен: в 3D Agent → ⚙ укажите PROXY_TOKEN (параметр t из адреса прокси)"}, 401)
    return None


def blender_version():
    global _blender_version
    if _blender_version is None:
        _blender_version = ""
        if BLENDER:
            try:
                out = subprocess.run([BLENDER, "-b", "--factory-startup", "-v"], capture_output=True, text=True, timeout=60).stdout
                line = next((l for l in out.splitlines() if l.startswith("Blender ")), "")
                _blender_version = line.split()[1] if line else "есть"
            except Exception as e:
                print("[3d] blender -v:", e, flush=True)
    return _blender_version or None


def ai_name():
    return "meshy" if MESHY_KEY else "tripo" if TRIPO_KEY else None


def upd(job, **kw):
    if job.get("cancel"):
        raise Cancelled()
    job.update(kw)


def download(url, path):
    with requests.get(url, stream=True, timeout=(20, 300)) as r:
        r.raise_for_status()
        with open(path, "wb") as f:
            for ch in r.iter_content(1 << 16):
                f.write(ch)


def save_result(job, jid, glb_url=None, glb_path=None, extra_url=None, extra_path=None, fmt=None):
    out = os.path.join(FILES_DIR, jid + ".glb")
    if glb_url:
        upd(job, stage="Скачиваю модель", progress=max(job.get("progress", 0), 92))
        download(glb_url, out)
    elif glb_path and glb_path != out:
        shutil.move(glb_path, out)
    job["result_url"] = "/3d/files/%s.glb" % jid
    if fmt and fmt != "glb":
        dst = os.path.join(FILES_DIR, "%s.%s" % (jid, fmt))
        try:
            if extra_url:
                download(extra_url, dst)
            elif extra_path and os.path.exists(extra_path):
                shutil.move(extra_path, dst)
            if os.path.exists(dst):
                job["download_url"] = "/3d/files/%s.%s" % (jid, fmt)
        except Exception as e:
            job["note"] = "Файл .%s не получился: %s" % (fmt, str(e)[:200])


# ---------- Meshy ----------
MESHY = os.environ.get("MESHY_BASE", "https://api.meshy.ai/openapi/v2")


def meshy_req(method, path, body=None, params=None):
    r = requests.request(method, MESHY + path, json=body, params=params, timeout=(20, 120),
                         headers={"Authorization": "Bearer " + MESHY_KEY})
    if r.status_code >= 400:
        try:
            msg = r.json().get("message") or r.text
        except Exception:
            msg = r.text
        raise RuntimeError("Meshy %s: %s" % (r.status_code, str(msg)[:400]))
    return r.json() if r.content else {}


def meshy_task(job, path, body, label, lo, hi):
    tid = meshy_req("POST", path, body).get("id") or ""
    if not tid:
        raise RuntimeError("Meshy не вернул id задачи")
    upd(job, stage=label + " (Meshy)", progress=lo)
    while True:
        time.sleep(4)
        if job.get("cancel"):
            try:
                meshy_req("DELETE", "/tasks/" + tid)
            except Exception:
                pass
            raise Cancelled()
        t = meshy_req("GET", "/tasks/" + tid)
        st = t.get("status")
        upd(job, progress=lo + (hi - lo) * (t.get("progress") or 0) / 100.0, stage=label + " (Meshy)")
        if st == "SUCCEEDED":
            return tid, t.get("output") or {}
        if st in ("FAILED", "CANCELED", "EXPIRED"):
            err = t.get("task_error") or {}
            raise RuntimeError("Meshy: " + str((err.get("message") if isinstance(err, dict) else err) or st))


def glb_data_uri(b64):
    return "data:model/gltf-binary;base64," + b64


def meshy_anim_id(name):
    j = meshy_req("GET", "/animations/library", params={"search": name})
    items = j if isinstance(j, list) else (j.get("data") or j.get("items") or j.get("result") or [])
    for it in items:
        if str(it.get("rig_type", "biped")).lower() == "biped" and it.get("action_id") is not None:
            return it["action_id"]
    raise RuntimeError("В библиотеке анимаций Meshy не нашлось «%s»" % name)


def run_meshy(job, jid, s):
    mode, fmt = s.get("mode"), s.get("format") or "glb"
    fmts = ["glb"] + ([fmt] if fmt in ("fbx", "obj", "stl", "usdz") else [])
    poly = max(100, min(300000, int(s.get("target_polycount") or 30000)))
    topo = "quad" if s.get("topology") == "quad" else "triangle"
    prompt = (s.get("prompt") or "").strip()
    style = STYLE_HINT.get(s.get("style") or "", "")
    if mode in ("text", "image"):
        body = {"should_texture": True, "texture_model": "meshy-7", "enable_pbr": bool(s.get("pbr")),
                "should_remesh": True, "topology": topo, "target_polycount": poly, "target_formats": fmts, "origin_at": "bottom"}
        if mode == "text":
            if not prompt:
                raise RuntimeError("Пустой промпт")
            body["prompt"] = (prompt + (", " + style if style else ""))[:800]
            if s.get("negative_prompt"):
                body["texture_prompt"] = ("avoid: " + s["negative_prompt"])[:800]
            path, label = "/text-to-3d", "Генерация по тексту"
        else:
            if not s.get("image"):
                raise RuntimeError("Нет картинки")
            body["image_url"] = s["image"]
            if prompt:
                body["texture_prompt"] = prompt[:800]
            path, label = "/image-to-3d", "Генерация по фото"
        _, out = meshy_task(job, path, body, label, 5, 90)
        urls = out.get("model_urls") or {}
        save_result(job, jid, glb_url=urls.get("glb"), extra_url=urls.get(fmt), fmt=fmt)
        return
    src = s.get("source_glb")
    if not src:
        raise RuntimeError("Нет исходной модели: откройте модель во вьюпорте")
    if mode == "texture":
        body = {"model_url": glb_data_uri(src), "texture_model": "meshy-7", "texture_prompt": (prompt or style or "realistic materials")[:800],
                "enable_pbr": bool(s.get("pbr")), "target_formats": fmts}
        _, out = meshy_task(job, "/retexture", body, "Текстуры", 5, 90)
        urls = out.get("model_urls") or {}
        save_result(job, jid, glb_url=urls.get("glb"), extra_url=urls.get(fmt), fmt=fmt)
    elif mode == "remesh":
        body = {"model_url": glb_data_uri(src), "topology": topo, "target_polycount": poly,
                "target_formats": fmts if topo == "triangle" else ["glb", fmt if fmt in ("fbx", "obj") else "fbx"]}
        _, out = meshy_task(job, "/remesh", body, "Ремеш", 5, 90)
        urls = out.get("model_urls") or {}
        save_result(job, jid, glb_url=urls.get("glb"), extra_url=urls.get(fmt), fmt=fmt)
    elif mode == "rig":
        body = {"model_url": glb_data_uri(src)}
        if s.get("height_m"):
            body["height_meters"] = float(s["height_m"])
        rig_id, out = meshy_task(job, "/rigging", body, "Скелет и скиннинг", 5, 60)
        anim = s.get("animation") or "idle"
        basic = out.get("basic_animations") or {}
        if anim == "walk" and basic.get("walking_glb_url"):
            glb, fbx = basic.get("walking_glb_url"), basic.get("walking_fbx_url")
        elif anim == "run" and basic.get("running_glb_url"):
            glb, fbx = basic.get("running_glb_url"), basic.get("running_fbx_url")
        elif anim == "idle":
            glb, fbx = out.get("rigged_character_glb_url"), out.get("rigged_character_fbx_url")
        else:
            upd(job, stage="Ищу анимацию «%s»" % anim, progress=62)
            aid = meshy_anim_id({"jump": "jump", "attack": "punch", "dance": "dance", "walk": "walk", "run": "run"}.get(anim, anim))
            _, ao = meshy_task(job, "/animations", {"rig_task_id": rig_id, "action_id": aid}, "Анимация", 65, 90)
            glb, fbx = ao.get("animation_glb_url"), ao.get("animation_fbx_url")
        save_result(job, jid, glb_url=glb, extra_url=fbx if fmt == "fbx" else None, fmt="fbx" if fmt == "fbx" else None)
    else:
        raise RuntimeError("Режим «%s» не поддерживается Meshy" % mode)


# ---------- Tripo (только текст/фото → 3D) ----------
TRIPO = "https://api.tripo3d.ai/v2/openapi"


def tripo_req(method, path, **kw):
    r = requests.request(method, TRIPO + path, timeout=(20, 120), headers={"Authorization": "Bearer " + TRIPO_KEY}, **kw)
    j = {}
    try:
        j = r.json()
    except Exception:
        pass
    if r.status_code >= 400 or (isinstance(j, dict) and j.get("code") not in (0, None)):
        raise RuntimeError("Tripo %s: %s" % (r.status_code, str(j.get("message") or r.text)[:400]))
    return j.get("data") or {}


def run_tripo(job, jid, s):
    mode = s.get("mode")
    body = {"texture": True, "pbr": bool(s.get("pbr")), "quad": s.get("topology") == "quad",
            "face_limit": max(500, min(300000, int(s.get("target_polycount") or 30000)))}
    if mode == "text":
        style = STYLE_HINT.get(s.get("style") or "", "")
        body.update(type="text_to_model", prompt=((s.get("prompt") or "") + (", " + style if style else ""))[:1000])
        if s.get("negative_prompt"):
            body["negative_prompt"] = s["negative_prompt"][:1000]
    elif mode == "image":
        head, b64 = (s.get("image") or ",").split(",", 1)
        ext = "png" if "png" in head else "webp" if "webp" in head else "jpg"
        up = tripo_req("POST", "/upload", files={"file": ("ref." + ext, base64.b64decode(b64), "image/" + ("jpeg" if ext == "jpg" else ext))})
        body.update(type="image_to_model", file={"type": ext, "file_token": up.get("image_token") or up.get("file_token")})
    else:
        raise RuntimeError("Tripo умеет только «Текст → 3D» и «Фото → 3D». Для этого режима нужен MESHY_API_KEY или Blender.")
    tid = tripo_req("POST", "/task", json=body).get("task_id")
    if not tid:
        raise RuntimeError("Tripo не вернул task_id")
    while True:
        time.sleep(4)
        if job.get("cancel"):
            raise Cancelled()
        t = tripo_req("GET", "/task/" + tid)
        st = t.get("status")
        upd(job, progress=5 + 85 * (t.get("progress") or 0) / 100.0, stage="Генерация (Tripo)")
        if st == "success":
            o = t.get("output") or {}
            url = o.get("pbr_model") or o.get("model") or o.get("base_model")
            if isinstance(url, dict):
                url = url.get("url")
            save_result(job, jid, glb_url=url)
            return
        if st in ("failed", "cancelled", "banned", "expired", "unknown"):
            raise RuntimeError("Tripo: задача завершилась со статусом " + str(st))


# ---------- Blender ----------
def run_blender(job, op, limit=600, **kw):
    if not BLENDER:
        raise RuntimeError("Blender на этом сервере не установлен (нужен Docker-сервис robloxsc-3d)")
    d = tempfile.mkdtemp(prefix="bjob_")
    spec = dict(op=op, out_glb=os.path.join(d, "out.glb"), report=os.path.join(d, "report.json"), **kw)
    if spec.get("pack"):  # ZIP: все форматы сразу
        spec["out_glb"] = os.path.join(d, "model.glb")
        spec["out_extras"] = [os.path.join(d, "model." + e) for e in ("fbx", "obj", "blend")]
    elif spec.get("fmt") in EXTRA_FMT:
        spec["out_extra"] = os.path.join(d, "out." + spec["fmt"])
    with open(os.path.join(d, "job.json"), "w", encoding="utf-8") as f:
        json.dump(spec, f, ensure_ascii=False)
    upd(job, stage="Жду свободный Blender")
    with BLENDER_LOCK:
        upd(job, stage="Blender работает", progress=max(job.get("progress", 0), 30))
        p = subprocess.Popen([BLENDER, "-b", "--factory-startup", "--python", os.path.join(HERE, "blender_job.py"), "--",
                              os.path.join(d, "job.json")], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        t0 = time.time()
        while p.poll() is None:
            time.sleep(1)
            if job.get("cancel") or time.time() - t0 > limit:
                p.kill()
                if job.get("cancel"):
                    raise Cancelled()
                raise RuntimeError("Blender работал дольше %d с и был остановлен" % limit)
            job["progress"] = min(88, job.get("progress", 30) + 1)
        log = p.stdout.read()[-3000:]
    rep = {}
    try:
        rep = json.load(open(spec["report"], encoding="utf-8"))
    except Exception:
        pass
    if not rep.get("ok"):
        tail = "\n".join(log.strip().splitlines()[-12:])
        raise RuntimeError("Ошибка в Blender: " + (rep.get("error") or "процесс упал") + ("\n" + tail if tail else ""))
    return spec, rep, d


def ap1_run(job, s, fmt, pack, h, lod, limit=240):
    """Один запуск Blender для модели AP1 на заданном LOD: сначала цельная сетка, при неудаче — склейка деталей.
    Возвращает (spec, rep, d, заметка о цельности)."""
    kw = dict(model=s["ap1"], fmt=fmt, pack=pack, height_m=h, detail=s.get("detail"), lod=lod)
    note = ""
    parts = s["ap1"].get("parts") or []
    meshes_only = bool(parts) and all(isinstance(p, dict) and p.get("type") == "mesh" for p in parts)
    if meshes_only:
        note = "Выученная сетка: форма повторена как в примере, без слияния деталей."
    if s.get("solid", True) and len(parts) > 1 and not meshes_only:
        try:  # сначала пробуем одну цельную сетку; если не вышло или завис — собираем из деталей
            spec, rep, d = run_blender(job, "ap1", limit=limit, solid=True, **kw)
        except Cancelled:
            raise
        except Exception as e:
            note = "Цельная сетка не получилась (%s) — отдал склейку деталей." % str(e).split("\n")[0][:120]
            spec, rep, d = run_blender(job, "ap1", solid=False, **kw)
    else:
        spec, rep, d = run_blender(job, "ap1", solid=False, **kw)
    if not note and rep.get("solid"):
        note = ("Цельная сетка: все детали слиты в один объект без внутренних поверхностей."
                if rep["solid"] == "ok" else "Цельная сетка не получилась: %s — отдал склейку деталей." % rep["solid"])
    return spec, rep, d, note


def blender_job(job, jid, s):
    fmt = s.get("format") or "glb"
    pack = bool(s.get("pack"))
    lods = []
    if isinstance(s.get("ap1"), dict):  # модель ai-pro-1: геометрия из JSON, без скрипта
        h = s.get("height_m") if s.get("fit_height") else None
        spec, rep, d, solid_note = ap1_run(job, s, fmt, pack, h, 0)
        if solid_note:
            job["note"] = solid_note
        if pack and s.get("lods"):  # LOD1..3: те же детали, меньше сегментов, на дальних уровнях без мелочей
            lods = [{"lod": 0, "triangles": rep.get("triangles")}]
            shutil.copy(spec["out_glb"], os.path.join(d, "model_LOD0.glb"))
            if os.path.exists(os.path.join(d, "model.fbx")):
                shutil.copy(os.path.join(d, "model.fbx"), os.path.join(d, "model_LOD0.fbx"))
            for lod in (1, 2, 3):
                upd(job, stage="Собираю LOD%d" % lod, progress=min(90, 60 + lod * 8))
                try:
                    sp2, rp2, d2, _ = ap1_run(job, s, "fbx", False, h, lod, limit=150)
                    shutil.copy(sp2["out_glb"], os.path.join(d, "model_LOD%d.glb" % lod))
                    if sp2.get("out_extra") and os.path.exists(sp2["out_extra"]):
                        shutil.copy(sp2["out_extra"], os.path.join(d, "model_LOD%d.fbx" % lod))
                    shutil.rmtree(d2, ignore_errors=True)
                    lods.append({"lod": lod, "triangles": rp2.get("triangles")})
                except Cancelled:
                    raise
                except Exception as e:
                    job["note"] = (job.get("note", "") + "\n" if job.get("note") else "") + \
                        "LOD%d не собрался: %s" % (lod, str(e).split("\n")[0][:120])
                    break
    elif s.get("script"):
        spec, rep, d = run_blender(job, "script", script=s["script"], fmt=fmt, pack=pack,
                                   height_m=s.get("height_m") if s.get("fit_height") else None)
    else:
        src = s.get("source_glb")
        if not src:
            raise RuntimeError("Нет исходной модели: откройте модель во вьюпорте")
        d0 = tempfile.mkdtemp(prefix="bin_")
        inp = os.path.join(d0, "in.glb")
        with open(inp, "wb") as f:
            f.write(base64.b64decode(src))
        spec, rep, d = run_blender(job, "process", input=inp, fmt=fmt, height_m=s.get("height_m"),
                                   target_polycount=s.get("target_polycount"), quads=s.get("topology") == "quad")
    if pack:
        upd(job, stage="Упаковываю ZIP", progress=92)
        import zipfile
        if isinstance(s.get("ap1"), dict):
            with open(os.path.join(d, "model.ap1.json"), "w", encoding="utf-8") as f:
                json.dump(s["ap1"], f, ensure_ascii=False, indent=1)
        elif s.get("script"):
            with open(os.path.join(d, "script.py"), "w", encoding="utf-8") as f:
                f.write(s["script"])
        with open(os.path.join(d, "README.txt"), "w", encoding="utf-8") as f:
            f.write("3D Agent%s\n%s\n\nmodel.glb — для игры/просмотра, model.fbx — Unity/Roblox Studio, model.obj — универсальный,\n"
                    "model.blend — открыть в Blender, %s%s\n" % (" · ai-pro-1" if s.get("ap1") else "", s.get("prompt") or "",
                    "model.ap1.json — описание модели в формате AP1 (ai-pro-1)." if s.get("ap1") else
                    "script.py — скрипт, по которому собрана модель.",
                    ("\nLOD (для игр, чем дальше — тем меньше полигонов): " + ", ".join(
                        "model_LOD%d — %s треуг." % (x["lod"], x.get("triangles")) for x in lods)) if lods else ""))
        zp = os.path.join(FILES_DIR, jid + ".zip")
        with zipfile.ZipFile(zp, "w", zipfile.ZIP_DEFLATED) as z:
            for n in sorted(os.listdir(d)):
                if n.startswith(("model.", "model_LOD")) or n in ("script.py", "README.txt") or n.endswith((".mtl", ".png", ".jpg")):
                    z.write(os.path.join(d, n), n)
        job["zip_url"] = "/3d/files/%s.zip" % jid
        job["download_url"] = job["zip_url"]
        shutil.copy(spec["out_glb"], os.path.join(FILES_DIR, jid + ".glb"))
        job["result_url"] = "/3d/files/%s.glb" % jid
    else:
        save_result(job, jid, glb_path=spec["out_glb"], extra_path=spec.get("out_extra"), fmt=fmt)
    job["stats"] = {k: rep.get(k) for k in ("triangles", "objects", "size")}
    if lods:
        job["lods"] = lods
    if rep.get("extra_error"):
        job["note"] = (job.get("note", "") + "\n" if job.get("note") else "") + "Экспорт в .%s не удался: %s" % (fmt, rep["extra_error"])
    shutil.rmtree(d, ignore_errors=True)


# ---------- выбор движка ----------
def run_job(jid, s):
    job = JOBS[jid]
    try:
        upd(job, status="running", progress=3, stage="Задача принята")
        mode, engine = s.get("mode"), s.get("engine") or "auto"
        if s.get("ap1") or s.get("script") or mode == "blender" or engine == "blender":
            if mode in ("text", "image", "texture", "rig") and not s.get("script") and not s.get("ap1"):
                raise RuntimeError("Для Blender нужен скрипт: страница должна сначала попросить ИИ написать его")
            job["provider"] = "blender"
            blender_job(job, jid, s)
        elif mode == "remesh" and not MESHY_KEY and BLENDER:
            job["provider"] = "blender"
            blender_job(job, jid, s)
        elif MESHY_KEY and engine in ("auto", "ai", "meshy"):
            job["provider"] = "meshy"
            run_meshy(job, jid, s)
        elif TRIPO_KEY and engine in ("auto", "ai", "tripo"):
            job["provider"] = "tripo"
            run_tripo(job, jid, s)
        else:
            raise RuntimeError("На сервере нет ключа ИИ-3D (MESHY_API_KEY или TRIPO_API_KEY в Render → Environment)."
                               + (" Выберите движок «Blender + ИИ-скрипт» — он бесплатный." if BLENDER else ""))
        job.update(status="done", progress=100, stage="Готово")
    except Cancelled:
        job.update(status="error", error="Отменено")
    except Exception as e:
        print("[3d] job %s failed: %s" % (jid, e), flush=True)
        job.update(status="error", error=str(e)[:3000])


def cleanup():
    now = time.time()
    for k in [k for k, v in JOBS.items() if now - v["t"] > 6 * 3600]:
        JOBS.pop(k, None)
    for n in os.listdir(FILES_DIR):
        p = os.path.join(FILES_DIR, n)
        try:
            if now - os.path.getmtime(p) > 24 * 3600:
                os.remove(p)
        except OSError:
            pass


# ---------- маршруты ----------
@bp3d.route("/3d", methods=["GET", "OPTIONS"])
@bp3d.route("/3d/health", methods=["GET", "OPTIONS"])
def health():
    if request.method == "OPTIONS":
        return cors(Response(status=204))
    return jresp({"ok": True, "ai": ai_name(), "blender": blender_version(), "jobs": len(JOBS)})


@bp3d.route("/3d/generate", methods=["POST", "OPTIONS"])
def generate():
    if request.method == "OPTIONS":
        return cors(Response(status=204))
    bad = auth_error()
    if bad:
        return bad
    s = request.get_json(silent=True) or {}
    cleanup()
    jid = uuid.uuid4().hex[:12]
    JOBS[jid] = {"status": "queued", "progress": 0, "stage": "В очереди", "t": time.time(), "mode": s.get("mode")}
    threading.Thread(target=run_job, args=(jid, s), daemon=True).start()
    return jresp({"id": jid})


@bp3d.route("/3d/jobs/<jid>", methods=["GET", "OPTIONS"])
def job_status(jid):
    if request.method == "OPTIONS":
        return cors(Response(status=204))
    job = JOBS.get(jid)
    if not job:
        return jresp({"status": "error", "error": "Задача не найдена (сервер мог перезапуститься)"}, 404)
    return jresp({k: v for k, v in job.items() if k not in ("t", "cancel")})


@bp3d.route("/3d/jobs/<jid>/cancel", methods=["POST", "OPTIONS"])
def job_cancel(jid):
    if request.method == "OPTIONS":
        return cors(Response(status=204))
    if jid in JOBS:
        JOBS[jid]["cancel"] = True
    return jresp({"ok": True})


@bp3d.route("/3d/files/<path:name>", methods=["GET", "OPTIONS"])
def files(name):
    if request.method == "OPTIONS":
        return cors(Response(status=204))
    return cors(send_from_directory(FILES_DIR, name, as_attachment=bool(request.args.get("dl")) or not name.endswith(".glb")))
