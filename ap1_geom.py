"""AP1 — формат 3D-моделей ai-pro-1. Чистый Python (без bpy): из JSON-описания строит сетки.

Используется в Blender (blender_job.py, op="ap1") и в проверочных рендерах. В браузере ту же модель
собирает three.js (docs/3d.html, buildAP1). Описание формата — docs/ai-pro-1/FORMAT.md.

Система координат AP1: метры, ось Y — вверх, модель стоит на y=0.
"""
import math

MAX_PARTS = 400
MAX_COPIES = 2000


# ---------- векторная мелочь ----------
def _num(v, d=0.0):
    try:
        f = float(v)
        return f if math.isfinite(f) else d
    except (TypeError, ValueError):
        return d


def _vec(v, d=(0.0, 0.0, 0.0)):
    if isinstance(v, (int, float)):
        return (float(v),) * 3
    if not isinstance(v, (list, tuple)) or len(v) < 3:
        return tuple(d)
    return (_num(v[0], d[0]), _num(v[1], d[1]), _num(v[2], d[2]))


def _sub(a, b):
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def _add(a, b):
    return (a[0] + b[0], a[1] + b[1], a[2] + b[2])


def _mul(a, k):
    return (a[0] * k, a[1] * k, a[2] * k)


def _dot(a, b):
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _cross(a, b):
    return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])


def _norm(a):
    l = math.sqrt(_dot(a, a))
    return _mul(a, 1.0 / l) if l > 1e-12 else (0.0, 1.0, 0.0)


def _euler(deg):
    """Матрица поворота как у three.js (порядок XYZ): v' = Rx·Ry·Rz·v."""
    x, y, z = (math.radians(a) for a in deg)
    a, b = math.cos(x), math.sin(x)
    c, d = math.cos(y), math.sin(y)
    e, f = math.cos(z), math.sin(z)
    ae, af, be, bf = a * e, a * f, b * e, b * f
    return ((c * e, -c * f, d),
            (af + be * d, ae - bf * d, -b * c),
            (bf - ae * d, be + af * d, a * c))


def _mv(m, v):
    return (m[0][0] * v[0] + m[0][1] * v[1] + m[0][2] * v[2],
            m[1][0] * v[0] + m[1][1] * v[1] + m[1][2] * v[2],
            m[2][0] * v[0] + m[2][1] * v[1] + m[2][2] * v[2])


# ---------- примитивы (локальные координаты, центр в 0) ----------
# Каждый возвращает (verts, faces, smooth) — smooth[i] = гладкая ли грань i.
def _ring(r, y, seg):
    return [(r * math.sin(2 * math.pi * i / seg), y, r * math.cos(2 * math.pi * i / seg)) for i in range(seg)]


def _revolve(profile, seg, smooth=True):
    """Вращение профиля [(r, y), ...] вокруг оси Y. Точки с r≈0 сворачиваются в одну вершину."""
    verts, faces, sm, rings = [], [], [], []
    for r, y in profile:
        if r <= 1e-6:
            rings.append([len(verts)])
            verts.append((0.0, y, 0.0))
        else:
            rings.append(list(range(len(verts), len(verts) + seg)))
            verts.extend(_ring(r, y, seg))
    for a, b in zip(rings, rings[1:]):
        for i in range(seg):
            j = (i + 1) % seg
            if len(a) == 1 and len(b) == 1:
                continue
            if len(a) == 1:
                faces.append([a[0], b[j], b[i]])
            elif len(b) == 1:
                faces.append([a[i], a[j], b[0]])
            else:
                faces.append([a[i], a[j], b[j], b[i]])
            sm.append(smooth)
    return verts, faces, sm, rings


def box(p):
    w, h, d = _vec(p.get("size"), (1, 1, 1))
    x, y, z = w / 2, h / 2, d / 2
    v = [(-x, -y, -z), (x, -y, -z), (x, y, -z), (-x, y, -z), (-x, -y, z), (x, -y, z), (x, y, z), (-x, y, z)]
    f = [[0, 3, 2, 1], [4, 5, 6, 7], [0, 1, 5, 4], [2, 3, 7, 6], [1, 2, 6, 5], [0, 4, 7, 3]]
    return v, f, [False] * 6


def cylinder(p, cone=False):
    seg = int(max(3, min(64, _num(p.get("seg"), 16))))
    h = _num(p.get("h"), 1.0)
    r = _num(p.get("r"), 0.5)
    rt = 0.0 if cone else _num(p.get("r_top"), r)
    rb = _num(p.get("r_bottom"), r)
    v, f, s, rings = _revolve([(rb, -h / 2), (rt, h / 2)], seg)
    if len(rings[0]) > 1:  # нижняя крышка
        f.append(list(reversed(rings[0])))
        s.append(False)
    if len(rings[1]) > 1:  # верхняя крышка
        f.append(list(rings[1]))
        s.append(False)
    return v, f, s


def sphere(p):
    seg = int(max(6, min(64, _num(p.get("seg"), 16))))
    r = _num(p.get("r"), 0.5)
    n = max(3, seg // 2)
    prof = [(r * math.sin(math.pi * i / n), -r * math.cos(math.pi * i / n)) for i in range(n + 1)]
    prof[0] = (0.0, -r)
    prof[-1] = (0.0, r)
    v, f, s, _ = _revolve(prof, seg)
    return v, f, s


def capsule(p):
    seg = int(max(6, min(64, _num(p.get("seg"), 16))))
    r = _num(p.get("r"), 0.2)
    h = max(2 * r, _num(p.get("h"), 1.0))
    q = max(2, seg // 4)
    half = h / 2 - r
    prof = [(r * math.sin(math.pi / 2 * i / q), -half - r * math.cos(math.pi / 2 * i / q)) for i in range(q + 1)]
    prof += [(r * math.cos(math.pi / 2 * i / q), half + r * math.sin(math.pi / 2 * i / q)) for i in range(q + 1)]
    prof[0] = (0.0, -h / 2)
    prof[-1] = (0.0, h / 2)
    v, f, s, _ = _revolve(prof, seg)
    return v, f, s


def lathe(p):
    seg = int(max(3, min(64, _num(p.get("seg"), 16))))
    prof = [(max(0.0, _num(a[0])), _num(a[1])) for a in (p.get("profile") or []) if isinstance(a, (list, tuple)) and len(a) >= 2]
    if len(prof) < 2:
        raise ValueError("lathe: в profile нужно минимум 2 точки [r, y]")
    # профиль, замкнутый по оси, должен идти против часовой стрелки — тогда грани смотрят наружу
    poly = prof + [(0.0, prof[-1][1]), (0.0, prof[0][1])]
    area = sum(poly[i][0] * poly[(i + 1) % len(poly)][1] - poly[(i + 1) % len(poly)][0] * poly[i][1] for i in range(len(poly)))
    if area < 0:
        prof.reverse()
    v, f, s, rings = _revolve(prof, seg)
    if p.get("caps", True):  # закрыть открытые концы, чтобы деталь была цельной
        if len(rings[0]) > 1:
            f.append(list(reversed(rings[0])))
            s.append(False)
        if len(rings[-1]) > 1:
            f.append(list(rings[-1]))
            s.append(False)
    return v, f, s


def torus(p):
    R = _num(p.get("R"), 0.5)
    r = _num(p.get("r"), 0.1)
    seg = int(max(6, min(96, _num(p.get("seg"), 24))))
    tseg = int(max(3, min(32, _num(p.get("tseg"), 8))))
    arc = max(1.0, min(360.0, _num(p.get("arc"), 360)))
    closed = arc >= 359.99
    n = seg if closed else seg + 1
    v, f, s = [], [], []
    for i in range(n):
        ph = math.radians(arc) * i / seg
        N = (math.sin(ph), 0.0, math.cos(ph))
        C = _mul(N, R)
        for k in range(tseg):
            ps = 2 * math.pi * k / tseg
            v.append(_add(C, _add(_mul(N, r * math.cos(ps)), (0.0, r * math.sin(ps), 0.0))))
    for i in range(seg):
        i2 = (i + 1) % n
        for k in range(tseg):
            k2 = (k + 1) % tseg
            f.append([i * tseg + k, i2 * tseg + k, i2 * tseg + k2, i * tseg + k2])
            s.append(True)
    return v, f, s


def _catmull(pts, per):
    if len(pts) == 2:
        return [_add(pts[0], _mul(_sub(pts[1], pts[0]), t / per)) for t in range(per + 1)]
    P = [pts[0]] + pts + [pts[-1]]
    out = []
    for i in range(1, len(P) - 2):
        p0, p1, p2, p3 = P[i - 1], P[i], P[i + 1], P[i + 2]
        for t in range(per):
            u = t / per
            u2, u3 = u * u, u * u * u
            out.append(tuple(0.5 * ((2 * p1[k]) + (-p0[k] + p2[k]) * u + (2 * p0[k] - 5 * p1[k] + 4 * p2[k] - p3[k]) * u2
                                    + (-p0[k] + 3 * p1[k] - 3 * p2[k] + p3[k]) * u3) for k in range(3)))
    out.append(pts[-1])
    return out


def tube(p):
    pts = [_vec(a) for a in (p.get("points") or []) if isinstance(a, (list, tuple)) and len(a) >= 3]
    if len(pts) < 2:
        raise ValueError("tube: в points нужно минимум 2 точки [x, y, z]")
    r = _num(p.get("r"), 0.02)
    r_end = _num(p.get("r_end"), r)
    seg = int(max(3, min(32, _num(p.get("seg"), 10))))
    per = int(max(1, min(24, _num(p.get("smooth_steps"), 8))))
    path = _catmull(pts, per) if p.get("curve", True) else pts
    # параллельный перенос рамки
    T = [_norm(_sub(path[min(i + 1, len(path) - 1)], path[max(i - 1, 0)])) for i in range(len(path))]
    up = (0.0, 1.0, 0.0) if abs(T[0][1]) < 0.9 else (1.0, 0.0, 0.0)
    Nn = _norm(_cross(up, T[0]))
    v, f, s = [], [], []
    for i, c in enumerate(path):
        if i:
            b = _cross(T[i - 1], T[i])
            if math.sqrt(_dot(b, b)) > 1e-9:
                Nn = _norm(_sub(Nn, _mul(T[i], _dot(Nn, T[i]))))
        Nn = _norm(_sub(Nn, _mul(T[i], _dot(Nn, T[i]))))
        B = _cross(T[i], Nn)
        rr = r + (r_end - r) * i / max(1, len(path) - 1)
        for k in range(seg):
            a = 2 * math.pi * k / seg
            v.append(_add(c, _add(_mul(Nn, rr * math.cos(a)), _mul(B, rr * math.sin(a)))))
    for i in range(len(path) - 1):
        for k in range(seg):
            k2 = (k + 1) % seg
            f.append([i * seg + k, i * seg + k2, (i + 1) * seg + k2, (i + 1) * seg + k])
            s.append(True)
    f.append(list(reversed(range(seg))))
    s.append(False)
    last = (len(path) - 1) * seg
    f.append([last + k for k in range(seg)])
    s.append(False)
    return v, f, s


def extrude(p):
    shape = [(_num(a[0]), _num(a[1])) for a in (p.get("shape") or []) if isinstance(a, (list, tuple)) and len(a) >= 2]
    if len(shape) > 2 and math.dist(shape[0], shape[-1]) < 1e-9:
        shape = shape[:-1]
    if len(shape) < 3:
        raise ValueError("extrude: в shape нужно минимум 3 точки [x, y]")
    area = sum(shape[i][0] * shape[(i + 1) % len(shape)][1] - shape[(i + 1) % len(shape)][0] * shape[i][1] for i in range(len(shape)))
    if area < 0:
        shape.reverse()
    d = _num(p.get("depth"), 0.1) / 2
    n = len(shape)
    v = [(x, y, d) for x, y in shape] + [(x, y, -d) for x, y in shape]
    f = [list(range(n)), list(reversed(range(n, 2 * n)))]
    for i in range(n):
        j = (i + 1) % n
        f.append([i + n, j + n, j, i])
    return v, f, [False] * len(f)


TYPES = {"box": box, "cube": box, "cylinder": cylinder, "cone": lambda p: cylinder(p, cone=True), "sphere": sphere,
         "capsule": capsule, "lathe": lathe, "torus": torus, "tube": tube, "extrude": extrude}
SMOOTH_DEFAULT = {"box": False, "cube": False, "extrude": False}


def _axis(t, ax, verts):
    """Поле "axis": развернуть деталь до масштаба и поворота.
    cylinder/cone/capsule/lathe/torus/sphere: "x" — ось детали вдоль X, "z" — вдоль Z (по умолчанию Y).
    extrude: "x" — контур рисуется сбоку (x контура → +Z, y → вверх), толщина по X;
             "y" — контур сверху (x → X, y контура → +Z), толщина по Y; по умолчанию толщина по Z."""
    ax = str(ax or "").lower()
    if t == "extrude":
        if ax == "x":
            return [(-z, y, x) for x, y, z in verts]
        if ax == "y":
            return [(x, -z, y) for x, y, z in verts]
        return verts
    if t in ("box", "cube", "tube"):
        return verts
    if ax == "x":
        return [(y, -x, z) for x, y, z in verts]
    if ax == "z":
        return [(x, -z, y) for x, y, z in verts]
    return verts


def _transform(verts, p):
    sc = _vec(p.get("scale"), (1, 1, 1))
    m = _euler(_vec(p.get("rot")))
    t = _vec(p.get("pos"))
    return [_add(_mv(m, (x * sc[0], y * sc[1], z * sc[2])), t) for x, y, z in verts]


def _rot_y(verts, ang):
    c, s = math.cos(ang), math.sin(ang)
    return [(x * c + z * s, y, -x * s + z * c) for x, y, z in verts]


def part_copies(p):
    """Все копии детали с учётом array / radial / mirror. -> список (verts, faces, smooth)."""
    t = str(p.get("type", "box")).lower()
    if t not in TYPES:
        raise ValueError("неизвестный тип детали: %s" % t)
    v, f, s = TYPES[t](p)
    sc = _vec(p.get("scale"), (1, 1, 1))
    if sc[0] * sc[1] * sc[2] < 0:  # отрицательный масштаб выворачивает грани — разворачиваем обратно
        f = [list(reversed(x)) for x in f]
    if p.get("flat"):
        s = [False] * len(s)
    elif p.get("smooth") is False or SMOOTH_DEFAULT.get(t) is False:
        s = [False] * len(s)
    base = _transform(_axis(t, p.get("axis"), v), p)
    copies = [base]
    arr = p.get("array")
    if isinstance(arr, dict):
        cnt = int(max(1, min(200, _num(arr.get("count"), 1))))
        off = _vec(arr.get("offset"))
        copies = [[_add(q, _mul(off, k)) for q in base] for k in range(cnt)]
    rad = p.get("radial")
    if isinstance(rad, dict):
        cnt = int(max(1, min(200, _num(rad.get("count"), 1))))
        total = math.radians(_num(rad.get("angle"), 360))
        step = total / cnt if abs(total - 2 * math.pi) < 1e-6 else (total / max(1, cnt - 1))
        copies = [_rot_y(c, step * k) for c in copies for k in range(cnt)]
    out = [(c, f, s) for c in copies]
    mir = str(p.get("mirror") or "").lower()
    for ax in mir:
        if ax in "xyz":
            i = "xyz".index(ax)
            out += [([tuple(-q[k] if k == i else q[k] for k in range(3)) for q in c], [list(reversed(x)) for x in ff], ss)
                    for c, ff, ss in out]
    return out[:MAX_COPIES]


def build(model):
    """model (dict AP1) -> список мешей: {name, mat, verts, faces, smooth, bevel}."""
    if not isinstance(model, dict):
        raise ValueError("AP1: ожидался JSON-объект")
    parts = model.get("parts")
    if not isinstance(parts, list) or not parts:
        raise ValueError("AP1: нет деталей (parts)")
    meshes, errors = [], []
    for n, p in enumerate(parts[:MAX_PARTS]):
        if not isinstance(p, dict):
            continue
        name = str(p.get("name") or "%s_%d" % (p.get("type", "part"), n))
        try:
            for k, (v, f, s) in enumerate(part_copies(p)):
                meshes.append({"name": name if k == 0 else "%s.%03d" % (name, k), "mat": p.get("mat"), "verts": v,
                               "faces": f, "smooth": s, "bevel": max(0.0, _num(p.get("bevel"), 0.0))})
        except Exception as e:
            errors.append("%s: %s" % (name, e))
    if not meshes:
        raise ValueError("AP1: ни одна деталь не построилась. " + "; ".join(errors[:5]))
    return meshes, errors


def hex_rgb(h, d=(0.6, 0.6, 0.6)):
    h = str(h or "").strip().lstrip("#")
    if len(h) == 3:
        h = "".join(c * 2 for c in h)
    try:
        return tuple(int(h[i:i + 2], 16) / 255.0 for i in (0, 2, 4))
    except ValueError:
        return d
