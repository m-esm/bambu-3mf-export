"""BambuStudio-CLI auto-orient + auto-arrange post-pass for a finished multi-plate .3mf.

Feeds a write_bambu_3mf() project back through BambuStudio's own orient/arrange engines
(the same code behind the GUI buttons), so plate packing quality is Bambu's, not a
hand-rolled shelf nest. Verified against BambuStudio 02.08.00.50 (2026-07-15, desk-pi:
22 naive plates -> 16 dense plates, all slicing clean).

    from bambu_autopack import autopack
    summary = autopack("exports/bambu.3mf",
                       deliberate=("*",),              # fail if ANY part gets tilted
                       categories=name_to_category)    # for content-based plate names

What it does:
  1. runs  BambuStudio --orient 1 --arrange 1 --allow-rotations
           --outputdir TMP --export-3mf out.3mf  IN.3mf
  2. ORIENTATION AUDIT: maps objects input->output by name-occurrence order (the CLI
     RENUMBERS object ids in production-extension output, ids are useless as keys) and
     compares each object's net rotation (build item x component). Pure yaw (rotation
     about Z) is packing freedom and always fine; a TILT (the object's +Z axis moved)
     changes print quality. Tilted parts matching a `deliberate` pattern (fnmatch) are
     a HARD FAIL -- deliberate print orientations (cosmetic faces down, support-free
     keels, bearing seats away from tree pillars) must never silently flip. Non-matching
     tilts are returned in the summary for the caller to report.
  3. renames plates from their contents (arrange moves parts across the input's
     category plates, so the input plate names go stale): single-category plates get
     "Cat N of M", mixed plates "CatA + CatB N".
  4. atomically replaces the input file (side gain: the CLI output carries real plate
     thumbnails, so the project previews properly in the GUI).

CLI gotchas learned the hard way (keep these):
  - --export-3mf WITHOUT --outputdir exits 0 and writes NOTHING. Always pass both.
  - The orient engine logs a cost table per candidate orientation on stdout; harmless.
  - Output is production-extension format: meshes split into 3D/Objects/object_N.model,
    object ids renumbered from 1, per-object settings + names preserved in
    Metadata/model_settings.config.
  - orient respects already-good poses: on a project whose orientations were all set
    deliberately it changed 0 of 116 (it stood a deliberately-flipped test bolt back
    upright, head-down, so the engine does act when a pose is bad).
"""
import fnmatch
import os
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile

import numpy as np

STUDIO = "/Applications/BambuStudio.app/Contents/MacOS/BambuStudio"


def _mat(nums):
    """3MF 12-number transform (row-major 3x4, columns of R then translation) -> 4x4."""
    a = np.array([float(x) for x in nums.split()])
    M = np.eye(4)
    M[:3, :3] = a[:9].reshape(3, 3).T
    M[:3, 3] = a[9:]
    return M


def _objects(path):
    """Ordered [(name, net_rotation_3x3)] + plates [(plater_name, [names])]."""
    z = zipfile.ZipFile(path)
    root = z.read("3D/3dmodel.model").decode()
    cfg = z.read("Metadata/model_settings.config").decode()

    # component transforms (production ext: root objects reference sub-model files)
    comp = {}
    for m in re.finditer(r'<object id="(\d+)"[^>]*>(.*?)</object>', root, re.S):
        c = re.search(r'<component[^>]*transform="([^"]+)"', m.group(2))
        comp[m.group(1)] = _mat(c.group(1)) if c else np.eye(4)
    # build item transforms
    item = {}
    for m in re.finditer(r'<item objectid="(\d+)"[^>]*transform="([^"]+)"', root):
        item[m.group(1)] = _mat(m.group(2))

    # names + plate membership, in document order (model_settings.config)
    id2name = {}
    order = []
    for m in re.finditer(r'<object id="(\d+)"[^>]*>(.*?)</object>', cfg, re.S):
        nm = re.search(r'key="name" value="([^"]+)"', m.group(2))
        id2name[m.group(1)] = nm.group(1) if nm else "?"
        order.append(m.group(1))
    objs = []
    for oid in order:
        R = (item.get(oid, np.eye(4)) @ comp.get(oid, np.eye(4)))[:3, :3]
        # normalize scale out (3mf rotations may carry unit scale noise)
        R = R / np.linalg.norm(R, axis=0, keepdims=True)
        objs.append((id2name[oid], R))
    plates = []
    for pm in re.finditer(r"<plate>(.*?)</plate>", cfg, re.S):
        pname = re.search(r'key="plater_name" value="([^"]*)"', pm.group(1))
        ids = re.findall(r'key="object_id" value="(\d+)"', pm.group(1))
        plates.append((pname.group(1) if pname else "", [id2name[i] for i in ids]))
    return objs, plates


def _tilt_deg(Ra, Rb):
    """Angle the object's +Z axis moved between two rotations (yaw-invariant)."""
    za, zb = Ra @ [0, 0, 1], Rb @ [0, 0, 1]
    return float(np.degrees(np.arccos(np.clip(np.dot(za, zb), -1, 1))))


def _plate_names(plates, categories):
    """Content-derived plate names: 'Cat N of M' when pure, 'CatA + CatB N' when mixed."""
    raw = []
    for _, names in plates:
        cats = sorted({categories.get(n, categories.get(re.sub(r"_\d+$", "", n), "Misc"))
                       for n in names})
        raw.append(" + ".join(cats))
    total = {b: raw.count(b) for b in raw}
    seen, out = {}, []
    for b in raw:
        seen[b] = seen.get(b, 0) + 1
        out.append(b if total[b] == 1 else "%s %d of %d" % (b, seen[b], total[b]))
    return out


def _rewrite_plate_names(path, new_names):
    """Rewrite plater_name values in Metadata/model_settings.config, preserving the zip."""
    tmp = path + ".tmp"
    with zipfile.ZipFile(path) as zin, zipfile.ZipFile(
            tmp, "w", zipfile.ZIP_DEFLATED) as zout:
        for it in zin.infolist():
            data = zin.read(it.filename)
            if it.filename == "Metadata/model_settings.config":
                cfg = data.decode()
                i = [0]

                def sub(m):
                    nm = new_names[i[0]] if i[0] < len(new_names) else m.group(1)
                    i[0] += 1
                    return 'key="plater_name" value="%s"' % nm
                cfg = re.sub(r'key="plater_name" value="([^"]*)"', sub, cfg)
                data = cfg.encode()
            zout.writestr(it, data)
    os.replace(tmp, path)


def _world_meshes(path):
    """Ordered [(name, world trimesh, plate_index)] from a Bambu-written 3mf.
    Handles the production extension (meshes split into 3D/Objects/object_N.model,
    referenced from the root via <component p:path>) and inline meshes."""
    import trimesh
    z = zipfile.ZipFile(path)
    root = z.read("3D/3dmodel.model").decode()
    cfg = z.read("Metadata/model_settings.config").decode()

    def parse_mesh(xml):
        vs = np.array(re.findall(
            r'<vertex x="([^"]+)" y="([^"]+)" z="([^"]+)"', xml), dtype=float)
        fs = np.array(re.findall(
            r'<triangle v1="(\d+)" v2="(\d+)" v3="(\d+)"', xml), dtype=np.int64)
        return trimesh.Trimesh(vertices=vs, faces=fs, process=False)

    sub_cache = {}
    meshes = {}                                   # root object id -> world mesh
    for m in re.finditer(r'<object id="(\d+)"[^>]*>(.*?)</object>', root, re.S):
        oid, body = m.group(1), m.group(2)
        c = re.search(r'<component[^>]*p:path="([^"]+)"[^>]*objectid="(\d+)"'
                      r'(?:[^>]*transform="([^"]+)")?', body)
        if c:                                     # production ext: external mesh
            p = c.group(1).lstrip("/")
            if p not in sub_cache:
                sub_cache[p] = z.read(p).decode()
            sm = re.search(r'<object id="%s".*?</object>' % c.group(2),
                           sub_cache[p], re.S)
            mesh = parse_mesh(sm.group(0))
            if c.group(3):
                mesh.apply_transform(_mat(c.group(3)))
        else:                                     # inline mesh
            mesh = parse_mesh(body)
        meshes[oid] = mesh
    for m in re.finditer(r'<item objectid="(\d+)"[^>]*transform="([^"]+)"', root):
        if m.group(1) in meshes:
            meshes[m.group(1)].apply_transform(_mat(m.group(2)))

    id2name, order = {}, []
    for m in re.finditer(r'<object id="(\d+)"[^>]*>(.*?)</object>', cfg, re.S):
        nm = re.search(r'key="name" value="([^"]+)"', m.group(2))
        id2name[m.group(1)] = nm.group(1) if nm else "?"
        order.append(m.group(1))
    plate_of = {}
    for pi, pm in enumerate(re.finditer(r"<plate>(.*?)</plate>", cfg, re.S)):
        for i in re.findall(r'key="object_id" value="(\d+)"', pm.group(1)):
            plate_of[i] = pi
    return [(id2name[i], meshes[i], plate_of.get(i, 0)) for i in order]


def _plate_cols(n):                               # Bambu compute_colum_count()
    import math
    v = math.sqrt(n)
    r = math.floor(v + 0.5)
    return int(r + 1 if v > r else r)


def _audit_tilts(objs_in, objs_out, deliberate):
    if len(objs_in) != len(objs_out) or \
            sorted(n for n, _ in objs_in) != sorted(n for n, _ in objs_out):
        raise RuntimeError("autopack object set changed: %d in vs %d out"
                           % (len(objs_in), len(objs_out)))
    by_in, by_out = {}, {}
    for n, R in objs_in:
        by_in.setdefault(n, []).append(R)
    for n, R in objs_out:
        by_out.setdefault(n, []).append(R)
    tilted = []
    for n, rots in by_in.items():
        for k, Ra in enumerate(rots):
            d = _tilt_deg(Ra, by_out[n][k])
            if d > 0.5:
                tilted.append((n, round(d, 1)))
    bad = [t for t in tilted if any(fnmatch.fnmatch(t[0], p) for p in deliberate)]
    if bad:
        sys.exit("FAIL: BambuStudio re-oriented DELIBERATELY-posed parts: %s\n"
                 "Either fix the source orientation or drop the part from the "
                 "deliberate patterns." % bad)
    return tilted


def _run_cli(path, td, studio, orient, arrange, allow_rotations):
    out = os.path.join(td, "arranged.3mf")
    cmd = [studio]
    if orient:
        cmd += ["--orient", "1"]
    if arrange:
        cmd += ["--arrange", "1"]
        if allow_rotations:
            cmd += ["--allow-rotations"]
    # --export-3mf takes a BARE filename: the CLI prefixes it with --outputdir,
    # so an absolute path here becomes <outputdir>/<abs-path> and fails to open
    cmd += ["--outputdir", td, "--export-3mf", "arranged.3mf", path]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if not os.path.exists(out):            # exit code is unreliable; the FILE is truth
        raise RuntimeError("BambuStudio autopack produced no output (rc=%d):\n%s"
                           % (r.returncode, (r.stdout + r.stderr)[-2000:]))
    return out


_PAD_H = 0.1        # sacrificial brim-pad thickness (stripped on read-back)


def _brim_pad(mesh, brim):
    """Paper-thin plate = the mesh's exact XY footprint buffered by `brim`.
    Bambu's CLI arrange is outline-aware but BRIM-BLIND (no spacing option as of
    02.08; it packs to ~1 mm gaps, so two 5 mm brims would merge into one blob).
    Concatenating this pad under the mesh makes the arrange engine space the
    BRIMS; the pad is a disconnected component stripped after read-back. The
    buffer is a Minkowski sum with a disc, so the padded bbox center coincides
    with the mesh bbox center at ANY yaw -- positions read from the padded mesh
    are valid for the bare one."""
    import trimesh
    from shapely.geometry import Polygon
    from shapely.ops import unary_union
    tris = mesh.vertices[mesh.faces][:, :, :2]
    polys = [Polygon(t) for t in tris]
    fp = unary_union([p for p in polys if p.is_valid and p.area > 1e-9])
    fp = fp.buffer(brim, resolution=8).simplify(0.3)
    geoms = getattr(fp, "geoms", [fp])
    pads = [trimesh.creation.extrude_polygon(g, height=_PAD_H) for g in geoms]
    return trimesh.util.concatenate([mesh] + pads)


def _strip_pad(mesh):
    """Drop the _brim_pad component(s) (z extent ~_PAD_H) from a read-back mesh."""
    import trimesh
    bodies = mesh.split(only_watertight=False)
    real = [b for b in bodies if (b.bounds[1][2] - b.bounds[0][2]) > 3 * _PAD_H]
    return trimesh.util.concatenate(real) if len(real) > 1 else real[0]


def packed_plates(path, studio=STUDIO, orient=False, allow_rotations=True,
                  deliberate=(), bed=256.0, brim=0.0, min_gap=1.0):
    """Arrange a (typically single-category) project and RETURN the packed layout
    instead of replacing the file: [ [ {name, mesh, pos}, ... ] per plate ] ready
    for write_bambu_3mf (mesh in world coords -- the writer re-centres by bbox at
    pos, so only shape/orientation matter). This is the per-category workflow: run
    Bambu's arrange inside each category so plates stay category-pure while the
    packing quality is Bambu's, then assemble ONE final multi-plate project
    yourself. Pass the profile's brim width as `brim` (see _brim_pad: the CLI
    packs to ~1 mm gaps and would merge neighbouring brims). Returns None when
    the CLI is unavailable."""
    if not os.path.exists(studio):
        return None
    pad = brim > 0
    src = path
    if pad:
        # rebuild the project with brim-padded meshes (same names/settings/order)
        from bambu3mf import write_bambu_3mf
        placed_in = _world_meshes(path)
        z = zipfile.ZipFile(path)
        cfg = z.read("Metadata/model_settings.config").decode()
        setts = []
        for m in re.finditer(r'<object id="\d+"[^>]*>(.*?)</object>', cfg, re.S):
            kv = dict(re.findall(r'key="([^"]+)" value="([^"]*)"', m.group(1)))
            kv.pop("extruder", None)
            setts.append({k: v for k, v in kv.items() if k != "name"})
        parts = [{"name": n, "mesh": _brim_pad(mesh, brim), "pos": (0, 0),
                  "obj_settings": s}
                 for (n, mesh, _), s in zip(placed_in, setts)]
        # naive one-per-row layout is fine: arrange replaces it anyway
        src = path + ".padded.3mf"
        row = [[]]
        x = -bed / 2
        for p in parts:
            w = p["mesh"].bounds[1][0] - p["mesh"].bounds[0][0]
            if x + w > bed / 2:
                row.append([]); x = -bed / 2
            p["pos"] = (x + w / 2, 0); x += w + 2
            row[-1].append(p)
        write_bambu_3mf(src, [{"name": "pad %d" % i, "parts": r}
                              for i, r in enumerate(row)], {})
    objs_in, _ = _objects(src)
    try:
        with tempfile.TemporaryDirectory() as td:
            out = _run_cli(src, td, studio, orient, True, allow_rotations)
            objs_out, plates_out = _objects(out)
            tilted = _audit_tilts(objs_in, objs_out, deliberate)
            placed = _world_meshes(out)
    finally:
        if pad and os.path.exists(src):
            os.remove(src)
    n = len(plates_out)
    cols, stride = _plate_cols(n), bed * 1.2      # Bambu PartPlate grid
    plates = [[] for _ in range(n)]
    for name, mesh, pi in placed:
        row_, col = divmod(pi, cols)
        ox, oy = col * stride, -row_ * stride
        c = (mesh.bounds[0] + mesh.bounds[1]) / 2.0
        pos = (c[0] - ox - bed / 2, c[1] - oy - bed / 2)
        if abs(pos[0]) > bed / 2 or abs(pos[1]) > bed / 2:
            raise RuntimeError("read-back grid mismatch: %s lands at %s off plate %d"
                               % (name, pos, pi + 1))
        plates[pi].append({"name": name,
                           "mesh": _strip_pad(mesh) if pad else mesh, "pos": pos})
    return {"plates": plates, "tilted": tilted}


def autopack(path, studio=STUDIO, orient=True, arrange=True, allow_rotations=True,
             deliberate=(), categories=None):
    """Returns a summary dict, or None when the BambuStudio CLI is unavailable
    (caller ships the naive layout). Raises RuntimeError on CLI failure and
    SystemExit on a deliberate-orientation violation."""
    if not os.path.exists(studio):
        return None
    objs_in, plates_in = _objects(path)
    with tempfile.TemporaryDirectory() as td:
        out = _run_cli(path, td, studio, orient, arrange, allow_rotations)
        objs_out, _ = _objects(out)
        tilted = _audit_tilts(objs_in, objs_out, deliberate)
        shutil.copy(out, path)
    if categories:
        _rewrite_plate_names(path, _plate_names(_objects(path)[1], categories))
    _, plates_final = _objects(path)
    return {"plates_before": len(plates_in), "plates_after": len(plates_final),
            "tilted": tilted, "plates": plates_final}
