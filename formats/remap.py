import math
import re
from dataclasses import dataclass

from .placement import EntData, Placement, _float, _nut_calls, _split_args

BUTTON_MDL = "mdl/props/global_access_panel_button/global_access_panel_button_console_w_stand.rmdl"
LOOT_BIN_MDL = "mdl/props/loot_bin/loot_bin_01_animated.rmdl"
DOOR_SINGLE_MDL = "mdl/door/canyonlands_door_single_02.rmdl"
DOOR_VERTICAL_MDL = "mdl/door/door_canyonlands_large_01_animated.rmdl"
DOOR_HORIZONTAL_MDL = "mdl/door/door_256x256x8_elevatorstyle02_animated.rmdl"
BALLOON_BASE_MDL = "mdl/props/zipline_balloon/zipline_balloon_base.rmdl"
BALLOON_MDL = "mdl/props/zipline_balloon/zipline_balloon.rmdl"

_STRIP_RE = re.compile(r'("(?:\\.|[^"\\])*")|//[^\n]*|/\*.*?\*/', re.DOTALL)
_ASSET_RE = re.compile(r'\$\s*"([^"]+\.rmdl)"', re.IGNORECASE)
_VEC_RE = re.compile(r"<\s*(-?[\d.eE+\-]+)\s*,\s*(-?[\d.eE+\-]+)\s*,\s*(-?[\d.eE+\-]+)\s*>")
_REF_RE = re.compile(r"([A-Za-z_]\w*)\s*\.\s*Get(Origin|Angles)\s*\(\s*\)")
_NAME_RE = re.compile(r"[A-Za-z_]\w*")
_RECV_RE = re.compile(r"([A-Za-z_]\w*)\s*\.\s*$")
_ASSIGN_RE = re.compile(r"([A-Za-z_]\w*)\s*(?:<-|=)\s*$")
_VEC_DEF_RE = re.compile(r"\bvector\s+([A-Za-z_]\w*)\s*=\s*(<[^<>]*>)")
_FUNC_RE = re.compile(r"\b[\w<>]+\s+function\s+([A-Za-z_]\w*)\s*\(([^)]*)\)\s*(?::\s*\([^)]*\))?\s*\{")
_WAIT_RE = re.compile(r"\bwait\s+[A-Za-z_]\w*\s*\+\s*([\d.]+)")
_SKIP = {"PrecacheModel", "function", "if", "while", "for", "foreach", "switch", "return"}
_BUILTIN_MOVERS = {
    "MapEditor_CreateMovingProp": {"model": 0, "start": 1, "angles": 2, "offset": 3, "time": 4,
                                   "ease": (0.0, 0.0), "pause": 0.0},
}


@dataclass
class RemapText:
    title: str
    text: str
    origin: tuple
    angles: tuple
    scale: float = 1.0


@dataclass
class RemapTrigger:
    origin: tuple
    angles: tuple
    radius: float
    height: float


def _strip(text):
    return _STRIP_RE.sub(lambda m: m.group(1) or "", text)


def _string(s):
    s = s.strip()
    if len(s) >= 2 and s[0] == s[-1] == '"':
        s = s[1:-1]
    return s.replace('\\"', '"').replace("\\n", "\n").replace("\\\\", "\\")


def _block_end(text, start):
    depth, j, n, in_str = 1, start, len(text), False
    while j < n and depth:
        c = text[j]
        if in_str:
            if c == '"' and text[j - 1] != "\\":
                in_str = False
        elif c == '"':
            in_str = True
        elif c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
        j += 1
    return j


def _functions(text):
    out = {}
    for m in _FUNC_RE.finditer(text):
        params = []
        for p in m.group(2).split(","):
            words = p.split("=")[0].split()
            if len(words) >= 2:
                params.append((words[-2].lower(), words[-1]))
        out[m.group(1)] = (params, text[m.end(): _block_end(text, m.end()) - 1])
    return out


def _body_with_calls(name, funcs, depth=2, seen=None):
    seen = seen if seen is not None else set()
    if name in seen or name not in funcs:
        return ""
    seen.add(name)
    body = funcs[name][1]
    if depth:
        for _s, fn, _a in _nut_calls(body):
            if fn in funcs and fn not in seen:
                body += "\n" + _body_with_calls(fn, funcs, depth - 1, seen)
    return body


def _mover_spec(name, funcs):
    params, _body = funcs[name]
    full = _body_with_calls(name, funcs)
    if "NonPhysicsMoveTo" not in full:
        return None
    roles = {}
    for i, (ptype, pname) in enumerate(params):
        low = pname.lower()
        if ptype == "asset":
            roles.setdefault("model", i)
        elif ptype == "vector":
            if "ang" in low:
                roles.setdefault("angles", i)
            elif "offset" in low or "delta" in low:
                roles.setdefault("offset", i)
            elif any(k in low for k in ("end", "arriv", "target", "dest")):
                roles.setdefault("end", i)
            else:
                roles.setdefault("start", i)
        elif ptype in ("float", "int"):
            roles.setdefault("time", i)
    if "model" not in roles or "start" not in roles or not ("offset" in roles or "end" in roles):
        return None
    ease = (0.0, 0.0)
    for _s, fn, args in _nut_calls(full):
        if fn == "NonPhysicsMoveTo":
            parts = _split_args(args)
            if len(parts) >= 4:
                ease = (max(_float(parts[2], 0.0), 0.0), max(_float(parts[3], 0.0), 0.0))
            break
    w = _WAIT_RE.search(full)
    roles["ease"] = ease
    roles["pause"] = _float(w.group(1), 0.0) if w else 0.0
    return roles


class _Ctx:
    def __init__(self, text):
        self.vars = {m.group(1): self._lit(m.group(2)) for m in _VEC_DEF_RE.finditer(text)}
        self.ents = {}
        self.history = []

    @staticmethod
    def _lit(s):
        m = _VEC_RE.fullmatch(s.strip())
        return tuple(float(v) for v in m.groups()) if m else None

    def vec(self, s):
        total, ok = [0.0, 0.0, 0.0], False
        for term in _split_plus(s.strip()):
            sign = 1.0
            if term[:1] in "+-":
                sign = -1.0 if term[0] == "-" else 1.0
                term = term[1:].strip()
            v = self._lit(term)
            if v is None and _NAME_RE.fullmatch(term):
                v = self.vars.get(term)
            if v is None:
                return None
            total = [a + sign * b for a, b in zip(total, v)]
            ok = True
        return tuple(total) if ok else None

    def ref(self, s):
        m = _REF_RE.fullmatch(s.strip())
        return (m.group(1), m.group(2).lower()) if m else None


def _split_plus(s):
    out, depth, cur = [], 0, ""
    for i, c in enumerate(s):
        if c in "<([":
            depth += 1
        elif c in ">)]":
            depth -= 1
        if c in "+-" and depth == 0 and cur.strip() and not cur.rstrip().endswith(("e", "E")):
            out.append(cur.strip())
            cur = c
            continue
        cur += c
    if cur.strip():
        out.append(cur.strip())
    return out


def _new_ent(ctx, target, p=None, kind=""):
    rec = {"p": p, "kind": kind, "model": p.model if p else None, "origin": None, "angles": None,
           "scale": None, "hidden": False, "hl": {}}
    if target:
        ctx.ents[target] = rec
    ctx.history.append(rec)
    return rec


def _method(ctx, rec, fn, parts):
    if fn in ("MakeInvisible", "Hide"):
        rec["hidden"] = True
    elif fn == "Show":
        rec["hidden"] = False
    elif fn == "Highlight_SetFunctions" and len(parts) >= 5:
        hl = rec["hl"].setdefault(int(_float(parts[0], 0)), {})
        hl.update(fill=int(_float(parts[1], 0)), fade=parts[2].strip() == "true",
                  outline=int(_float(parts[3], 0)), radius=_float(parts[4], 0.0),
                  condition=int(_float(parts[5], 0)) if len(parts) > 5 else 0,
                  no_glow=len(parts) > 6 and parts[6].strip() == "true")
    elif fn == "Highlight_SetParam" and len(parts) >= 3:
        v = ctx.vec(parts[2])
        if v is not None:
            hl = rec["hl"].setdefault(int(_float(parts[0], 0)), {})
            hl["color"] = v
            hl["black"] = int(_float(parts[1], 0))
    elif fn == "SetValueForModelKey" and parts:
        a = _ASSET_RE.fullmatch(parts[0].strip())
        if a:
            rec["model"] = a.group(1)
    elif fn in ("SetOrigin", "SetAngles") and parts:
        key = "origin" if fn == "SetOrigin" else "angles"
        v = ctx.vec(parts[0])
        rec[key] = v if v is not None else ctx.ref(parts[0])
    elif fn == "SetModelScale" and parts:
        rec["scale"] = _float(parts[0], 1.0)


def _resolve(ctx, rec, key, depth=0):
    v = rec[key]
    if isinstance(v, tuple) and len(v) == 2 and isinstance(v[0], str):
        other = ctx.ents.get(v[0])
        if other is None or depth > 6:
            return None
        return _resolve(ctx, other, "origin" if v[1] == "origin" else "angles", depth + 1)
    return v


def _place(data, model, origin, angles, scale=1.0, cls="", extra=None):
    p = Placement(model=model, origin=tuple(origin), angles=tuple(angles),
                  scale=scale if scale and scale > 0 else 1.0, classname=cls)
    if extra:
        p.extra = dict(extra)
    data.placements.append(p)
    return p


def _yaw_right(angles):
    y = math.radians(angles[1])
    return (math.sin(y), -math.cos(y), 0.0)


def _doors(data, ctx, parts):
    o, a = ctx.vec(parts[0]), ctx.vec(parts[1])
    if o is None or a is None:
        return
    kind = parts[2].strip().split(".")[-1].lower() if len(parts) > 2 else "single"
    if kind == "double":
        r = _yaw_right(a)
        _place(data, DOOR_SINGLE_MDL, [o[i] + r[i] * 60 for i in range(3)], a, cls="MapEditor_SpawnDoor")
        b = (-a[0], a[1] + 180.0, -a[2])
        r2 = _yaw_right(b)
        _place(data, DOOR_SINGLE_MDL, [o[i] + r2[i] * 60 for i in range(3)], b, cls="MapEditor_SpawnDoor")
    elif kind == "vertical":
        _place(data, DOOR_VERTICAL_MDL, o, a, cls="MapEditor_SpawnDoor")
    elif kind == "horizontal":
        _place(data, DOOR_HORIZONTAL_MDL, o, a, cls="MapEditor_SpawnDoor")
    else:
        _place(data, DOOR_SINGLE_MDL, o, a, cls="MapEditor_SpawnDoor")


def _mover(data, ctx, fn, spec, parts):
    def arg(role):
        i = spec.get(role)
        return parts[i] if i is not None and i < len(parts) else None
    a = _ASSET_RE.fullmatch((arg("model") or "").strip())
    start = ctx.vec(arg("start") or "")
    if not a or start is None:
        return None
    angles = ctx.vec(arg("angles") or "") or (0.0, 0.0, 0.0)
    if "offset" in spec:
        off = ctx.vec(arg("offset") or "")
        end = tuple(s + d for s, d in zip(start, off)) if off else start
    else:
        end = ctx.vec(arg("end") or "") or start
    t = _float(arg("time") or "", 0.0)
    extra = None
    if t > 0 and any(abs(e - s) > 1e-3 for s, e in zip(start, end)):
        extra = {"mover": {"end": end, "time": t, "ease": spec["ease"], "pause": spec["pause"]}}
    return _place(data, a.group(1), start, angles, cls=fn, extra=extra)


def parse(text):
    text = _strip(text)
    funcs = _functions(text)
    movers = dict(_BUILTIN_MOVERS)
    for name in funcs:
        spec = _mover_spec(name, funcs)
        if spec:
            movers[name] = spec
    ctx = _Ctx(text)
    data = EntData()
    data.texts, data.triggers = [], []
    for start, fn, args in _nut_calls(text):
        if fn in _SKIP:
            continue
        before = text[max(0, start - 80): start]
        recv = _RECV_RE.search(before)
        parts = _split_args(args)
        if recv:
            rec = ctx.ents.get(recv.group(1))
            if rec is not None:
                _method(ctx, rec, fn, parts)
            continue
        if fn == "SetValueForModelKey":
            continue
        assign = _ASSIGN_RE.search(before)
        target = assign.group(1) if assign else None
        if fn in movers:
            p = _mover(data, ctx, fn, movers[fn], parts)
            if p is not None:
                _new_ent(ctx, target, p)
            continue
        if fn == "MapEditor_CreateTextInfoPanel" and len(parts) >= 4:
            o, a = ctx.vec(parts[2]), ctx.vec(parts[3])
            if o is not None and a is not None:
                data.texts.append(RemapText(_string(parts[0]), _string(parts[1]), o, a,
                                            _float(parts[5], 1.0) if len(parts) > 5 else 1.0))
            continue
        if fn == "MapEditor_CreateTrigger" and len(parts) >= 4:
            o, a = ctx.vec(parts[0]), ctx.vec(parts[1])
            if o is not None:
                data.triggers.append(RemapTrigger(o, a or (0.0, 0.0, 0.0), _float(parts[2], 0.0),
                                                  _float(parts[3], 0.0)))
            _new_ent(ctx, target, kind="trigger")
            continue
        if fn == "CreateEntity":
            _new_ent(ctx, target, kind=_string(parts[0]) if parts else "")
            continue
        if fn in ("CreateFRButton", "MapEditor_CreateButton") and len(parts) >= 2:
            o, a = ctx.vec(parts[0]), ctx.vec(parts[1])
            if o is not None and a is not None:
                _new_ent(ctx, target, _place(data, BUTTON_MDL, o, a, cls=fn))
            continue
        if fn == "MapEditor_SpawnDoor" and len(parts) >= 2:
            _doors(data, ctx, parts)
            continue
        if fn == "MapEditor_CreateLootBin" and len(parts) >= 2:
            o, a = ctx.vec(parts[0]), ctx.vec(parts[1])
            if o is not None and a is not None:
                _new_ent(ctx, target, _place(data, LOOT_BIN_MDL, o, a, cls=fn))
            continue
        if fn in ("ReMapCreateJumpTower", "ReMapCreateEvacTower") and len(parts) >= 3:
            o, a = ctx.vec(parts[0]), ctx.vec(parts[1])
            if o is not None and a is not None:
                h = _float(parts[2], 0.0)
                _place(data, BALLOON_BASE_MDL, o, (0.0, a[1], 0.0), cls=fn)
                _place(data, BALLOON_MDL, (o[0], o[1], o[2] + h), (0.0, a[1], 0.0), cls=fn)
            continue
        if "zipline" in fn.lower():
            pts = [v for v in (ctx.vec(p) for p in parts) if v is not None]
            if fn == "MapEditor_CreateLinkedZipline" and parts:
                pts = [tuple(float(x) for x in m.groups()) for m in _VEC_RE.finditer(parts[0])]
                if len(pts) >= 2:
                    data.ziplines.append(pts)
            elif "FromUnity" in fn and len(pts) >= 4:
                data.ziplines.append([pts[0], pts[2]])
            elif len(pts) >= 2:
                data.ziplines.append([pts[0], pts[1]])
            continue
        if not parts:
            continue
        asset = None
        for i, p in enumerate(parts[:2]):
            asset = _ASSET_RE.fullmatch(p.strip())
            if asset:
                break
        if not asset:
            continue
        rest = parts[i + 1:]
        o = ctx.vec(rest[0]) if rest else None
        a = ctx.vec(rest[1]) if len(rest) > 1 else None
        if o is None or a is None:
            continue
        scale = 1.0
        if fn.endswith("CreateProp") and len(parts) >= 7:
            scale = _float(parts[6], 1.0)
        elif fn == "MapEditor_CreateBubbleShieldWithSettings":
            scale = _float(parts[2], 1.0)
        _new_ent(ctx, target, _place(data, asset.group(1), o, a, scale, fn))
    _finish(ctx, data)
    return data


def _finish(ctx, data):
    for rec in ctx.history:
        p = rec["p"]
        if p is None:
            if not rec["model"] or rec["hidden"] or rec["kind"] == "trigger":
                continue
            o = _resolve(ctx, rec, "origin")
            if o is None:
                continue
            a = _resolve(ctx, rec, "angles") or (0.0, 0.0, 0.0)
            p = _place(data, rec["model"], o, a, rec["scale"] or 1.0, rec["kind"] or "CreateEntity")
            rec["p"] = p
        elif rec["scale"]:
            p.scale = rec["scale"]
        extra = dict(p.extra or {})
        if rec["hidden"]:
            extra["invisible"] = True
        for _hid, hl in sorted(rec["hl"].items()):
            if "fill" not in hl:
                continue
            if hl["fill"] not in (0, 135) or (hl["outline"] and hl["radius"] > 0):
                extra["highlight"] = {"fill": hl["fill"], "outline": hl["outline"], "radius": hl["radius"],
                                      "fade": hl["fade"], "condition": hl["condition"], "no_glow": hl["no_glow"],
                                      "color": hl.get("color", (1.0, 1.0, 1.0)), "black": hl.get("black", 0)}
                break
        p.extra = extra or None

