"""Прокси для AI Chat: принимает запрос из браузера и пересылает его на сайт с ИИ.
Браузер не может обратиться к некоторым сайтам напрямую (CORS) — серверу это можно.

Использование из приложения: https://ВАШ-СЕРВИС.onrender.com/p?t=ТОКЕН&u={url}
"""
import os
from urllib.parse import urlparse

import requests
from flask import Flask, Response, request, stream_with_context

app = Flask(__name__)
from mcp_server import bp as mcp_bp, mcp as mcp_endpoint  # MCP-сервер GitHub на /mcp (и на / для POST, если в адресе забыли /mcp)
app.register_blueprint(mcp_bp)

ALLOWED_HOSTS = {h.strip().lower() for h in os.environ.get("ALLOWED_HOSTS", "").split(",") if h.strip()}
TOKEN = os.environ.get("PROXY_TOKEN", "")
ORIGINS = [o.strip().rstrip("/") for o in os.environ.get("ALLOWED_ORIGINS", "*").split(",") if o.strip()]
ALLOW_HTTP = os.environ.get("ALLOW_HTTP") == "1"  # только для локальных тестов

PASS_REQ = {"authorization", "x-api-key", "anthropic-version", "anthropic-beta", "content-type", "accept", "openai-organization"}
DROP_RESP = {"server", "date", "content-encoding", "content-length", "transfer-encoding", "connection", "keep-alive", "access-control-allow-origin"}


def cors(resp):
    origin = request.headers.get("Origin", "")
    if "*" in ORIGINS:
        resp.headers["Access-Control-Allow-Origin"] = "*"
    elif origin.rstrip("/") in ORIGINS:
        resp.headers["Access-Control-Allow-Origin"] = origin
        resp.headers["Vary"] = "Origin"
    resp.headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
    resp.headers["Access-Control-Allow-Headers"] = request.headers.get("Access-Control-Request-Headers", "*")
    resp.headers["Access-Control-Expose-Headers"] = "*"
    resp.headers["Access-Control-Max-Age"] = "86400"
    return resp


def fail(code, text):
    return cors(Response(text, status=code, mimetype="text/plain; charset=utf-8"))


@app.after_request
def log_mcp(resp):
    """Журнал MCP-запросов (видно в Render → Logs): что прислал клиент и что мы ответили. Токен не пишем."""
    try:
        if request.path.startswith("/mcp") or (request.path == "/" and request.method != "GET"):
            j = request.get_json(silent=True)
            m = ",".join(str(x.get("method")) for x in (j if isinstance(j, list) else [j]) if isinstance(x, dict)) if j else "-"
            print("[mcp] %s %s rpc=%s -> %s %s | accept=%r ua=%r" % (request.method, request.path, m, resp.status_code, resp.content_type,
                  request.headers.get("Accept", ""), request.headers.get("User-Agent", "")[:60]), flush=True)
    except Exception:
        pass
    return resp


@app.route("/", methods=["GET", "POST", "OPTIONS"])
def health():
    if request.method in ("POST", "OPTIONS"):
        return mcp_endpoint()
    return cors(Response("AI Chat proxy: работает. Разрешённые сайты: " + (", ".join(sorted(ALLOWED_HOSTS)) or "не заданы"),
                         mimetype="text/plain; charset=utf-8"))


@app.route("/p", methods=["GET", "POST", "OPTIONS"])
def proxy():
    if request.method == "OPTIONS":
        return cors(Response(status=204))
    if TOKEN and request.args.get("t") != TOKEN:
        return fail(401, "Неверный токен прокси (параметр t)")
    target = request.args.get("u", "")
    p = urlparse(target)
    if p.scheme not in (("https", "http") if ALLOW_HTTP else ("https",)) or not p.hostname:
        return fail(400, "Нужен параметр u с адресом https://…")
    if not ALLOWED_HOSTS:
        return fail(403, "На сервере не задан ALLOWED_HOSTS")
    if p.hostname.lower() not in ALLOWED_HOSTS:
        return fail(403, "Сайт " + p.hostname + " не разрешён (ALLOWED_HOSTS)")
    headers = {k: v for k, v in request.headers.items() if k.lower() in PASS_REQ}
    # передаём сайту настоящий адрес и браузер пользователя (как обычный прокси)
    client = request.headers.get("X-Forwarded-For", "").split(",")[0].strip() or (request.remote_addr or "")
    if client:
        headers["X-Forwarded-For"] = client
        headers["X-Real-IP"] = client
    headers["User-Agent"] = request.headers.get("User-Agent") or "Mozilla/5.0 (compatible; AIChatProxy/1.0)"
    if request.headers.get("Accept-Language"):
        headers["Accept-Language"] = request.headers["Accept-Language"]
    headers["Accept-Encoding"] = "identity"
    try:
        up = requests.request(request.method, target, data=request.get_data() if request.method == "POST" else None,
                              headers=headers, stream=True, timeout=(15, 900), allow_redirects=False)
    except requests.RequestException as e:
        return fail(502, "Сайт не ответил: " + str(e)[:300])

    def gen():
        try:
            for chunk in up.iter_content(chunk_size=None):
                if chunk:
                    yield chunk
        finally:
            up.close()

    resp = Response(stream_with_context(gen()), status=up.status_code)
    for k, v in up.headers.items():
        if k.lower() not in DROP_RESP:
            resp.headers[k] = v
    resp.headers["X-Accel-Buffering"] = "no"
    resp.headers["Cache-Control"] = "no-cache"
    return cors(resp)


# ---------- 3D Agent: очередь задач генерации (/3d/...) ----------
# Протокол для docs/3d.html:
#   GET  /3d/health           -> {"ok":true,"generator":...}
#   POST /3d/generate         -> {"id":"..."}
#   GET  /3d/jobs/<id>        -> {"status":"queued|running|done|error","progress":0-100,"stage":"...","result_url":"/3d/files/<id>.glb"}
#   POST /3d/jobs/<id>/cancel
#   GET  /3d/files/<name>
# Сам генератор (Blender / ИИ-3D) подключается в run_job — пока его нет, задача честно завершается ошибкой.
import threading, time, uuid, json as _json

JOBS = {}
FILES_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "files3d")
GENERATOR = os.environ.get("GENERATOR_3D", "")  # имя подключённого генератора; пусто — не подключён


def _auth3d():
    if not TOKEN:
        return None
    h = request.headers.get("Authorization", "")
    got = h[7:].strip() if h.lower().startswith("bearer ") else request.args.get("t", "")
    if got != TOKEN:
        return fail(401, "Неверный токен: в 3D Agent → ⚙ укажите PROXY_TOKEN (тот же, что в адресе прокси, параметр t)")
    return None


def _j(obj, code=200):
    return cors(Response(_json.dumps(obj, ensure_ascii=False), status=code, mimetype="application/json"))


def run_job(job_id, spec):
    job = JOBS[job_id]
    job.update(status="running", progress=5, stage="Задача принята сервером")
    time.sleep(1)
    if job.get("cancel"):
        job.update(status="error", error="Отменено")
        return
    if not GENERATOR:
        job.update(status="error", progress=0,
                   error="Сервер на связи, но генератор 3D-моделей на нём ещё не установлен (нет Blender / ИИ-3D). "
                         "Запрос дошёл: режим «%s», промпт «%s». Следующий шаг — подключить генератор." % (spec.get("mode"), (spec.get("prompt") or "")[:80]))
        return


@app.route("/3d", methods=["GET", "OPTIONS"])
@app.route("/3d/health", methods=["GET", "OPTIONS"])
def h3d():
    if request.method == "OPTIONS":
        return cors(Response(status=204))
    return _j({"ok": True, "generator": GENERATOR or None, "jobs": len(JOBS)})


@app.route("/3d/generate", methods=["POST", "OPTIONS"])
def gen3d():
    if request.method == "OPTIONS":
        return cors(Response(status=204))
    bad = _auth3d()
    if bad:
        return bad
    spec = request.get_json(silent=True) or {}
    job_id = uuid.uuid4().hex[:12]
    JOBS[job_id] = {"status": "queued", "progress": 0, "stage": "В очереди", "t": time.time(), "mode": spec.get("mode")}
    for old in [k for k, v in JOBS.items() if time.time() - v["t"] > 6 * 3600]:
        JOBS.pop(old, None)
    threading.Thread(target=run_job, args=(job_id, spec), daemon=True).start()
    return _j({"id": job_id})


@app.route("/3d/jobs/<job_id>", methods=["GET", "OPTIONS"])
def job3d(job_id):
    if request.method == "OPTIONS":
        return cors(Response(status=204))
    job = JOBS.get(job_id)
    if not job:
        return _j({"status": "error", "error": "Задача не найдена (сервер мог перезапуститься)"}, 404)
    return _j({k: v for k, v in job.items() if k not in ("t", "cancel")})


@app.route("/3d/jobs/<job_id>/cancel", methods=["POST", "OPTIONS"])
def cancel3d(job_id):
    if request.method == "OPTIONS":
        return cors(Response(status=204))
    if job_id in JOBS:
        JOBS[job_id]["cancel"] = True
    return _j({"ok": True})


@app.route("/3d/files/<path:name>", methods=["GET", "OPTIONS"])
def file3d(name):
    if request.method == "OPTIONS":
        return cors(Response(status=204))
    from flask import send_from_directory
    return cors(send_from_directory(FILES_DIR, name))


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 8000)), threaded=True)
