#!/usr/bin/env python3
"""
Write a Bambu-Studio-compatible .3mf (geometry + EMBEDDED print settings).

A plain trimesh .3mf carries geometry only, so Bambu Studio shows "The 3mf is not
from Bambu Lab, load geometry data only" and you must dial in every setting by hand.
This module instead writes the same package layout Bambu Studio itself writes, so the
file opens as a real project with the process/filament/printer + per-object support
already set, no warning, nothing to re-enter.

What makes a .3mf "a Bambu project" (reverse-engineered from a real A1 export,
door-lock-parts.3mf):
  • 3D/3dmodel.model     , core mesh + a <metadata name="Application">BambuStudio-… and
                            the production ('p') extension (p:UUID on objects/build items).
  • Metadata/project_settings.config , the 557-key process/filament/printer JSON. We start
                            from a validated "0.20mm Standard @BBL A1 / Generic PLA" template
                            (bambu_profile_template.json, lifted from that export) and override
                            only the handful of keys we care about, per plate.
  • Metadata/model_settings.config   , object names, the <plate> mapping, and per-object
                            overrides (e.g. support ON for the lid only).
  • Metadata/slice_info.config, [Content_Types].xml, _rels/.rels, package glue.

Bambu drops sidecar configs if you go through lib3mf, so we assemble the ZIP by hand.
"""
import zipfile, json, uuid, os, math
from xml.sax.saxutils import escape
import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
TEMPLATE = os.path.join(HERE, "bambu_profile_template.json")
BED = 256.0                                  # A1 bed; objects are centred on (128,128)

_MODEL_OPEN = ('<model unit="millimeter" xml:lang="en-US" '
   'xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02" '
   'xmlns:BambuStudio="http://schemas.bambulab.com/package/2021" '
   'xmlns:p="http://schemas.microsoft.com/3dmanufacturing/production/2015/06" '
   'requiredextensions="p">')

def _u():                                    # a fresh 3mf-style UUID
    return str(uuid.uuid4())

def _a(s):                                   # XML-escape an attribute value (&, <, >, ")
    return escape(str(s), {'"': "&quot;"})

def _plate_cols(n):                          # Bambu compute_colum_count(): cols for n plates
    v = math.sqrt(n); r = math.floor(v + 0.5)   # C++ round() = half away from zero
    return int(r + 1 if v > r else r)

def _mesh_xml(mesh):
    """<mesh> with vertices + triangles, fast-formatted from numpy arrays."""
    v = np.asarray(mesh.vertices, dtype=float)
    f = np.asarray(mesh.faces,    dtype=np.int64)
    vx = np.char.mod('     <vertex x="%.6f"', v[:, 0])
    vy = np.char.mod(' y="%.6f"', v[:, 1])
    vz = np.char.mod(' z="%.6f"/>', v[:, 2])
    verts = "\n".join(np.char.add(np.char.add(vx, vy), vz))
    t1 = np.char.mod('     <triangle v1="%d"', f[:, 0])
    t2 = np.char.mod(' v2="%d"', f[:, 1])
    t3 = np.char.mod(' v3="%d"/>', f[:, 2])
    tris = "\n".join(np.char.add(np.char.add(t1, t2), t3))
    return ("   <mesh>\n    <vertices>\n%s\n    </vertices>\n"
            "    <triangles>\n%s\n    </triangles>\n   </mesh>" % (verts, tris))

def _centered(mesh, pos):
    """Centre the part in XY at `pos` and drop its lowest point to z=0 (print bed)."""
    m = mesh.copy()
    b = m.bounds
    ctr = (b[0] + b[1]) / 2.0
    m.apply_translation([pos[0] - ctr[0], pos[1] - ctr[1], -b[0][2]])
    return m

def write_bambu_3mf(path, plates, overrides, plate_name=None):
    """plates: list of plate dicts {"name": str, "parts": [ {name, mesh, pos(x,y),
       obj_settings}, ...]}. Each plate is a 256x256 bed; plates are laid out in Bambu's
       own PartPlate grid (cols = round(sqrt(n)), stride = bed*1.2, rows toward -Y) and
       mapped to Bambu plater_ids 1..N, so one .3mf opens as a multi-plate project with
       every part seated on its plate. Backward compat: a flat list of part dicts is
       treated as a single plate (named via plate_name).
       obj_settings holds per-object config keys (enable_support / sparse_infill_density …).
    overrides: project_settings.config keys to override (str or list[str])."""
    proj = json.load(open(TEMPLATE))
    proj.update(overrides)

    if plates and "mesh" in plates[0]:                 # flat parts list -> one plate
        plates = [{"name": plate_name or "Plate", "parts": plates}]

    # Lay plates out EXACTLY as Bambu Studio's PartPlateList does, so each object's world
    # coords fall inside its plate's grid cell (otherwise Studio draws every part in one row
    # floating off the plates). Bambu: cols = compute_colum_count(n); stride = bed*(1+1/5);
    # plate i origin = (col*stride, -row*stride) with row,col = divmod(i, cols). (PartPlate.cpp)
    cols = _plate_cols(len(plates))
    stride = BED * (1.0 + 0.2)                          # LOGICAL_PART_PLATE_GAP = 1/5
    objs, builds, msobjs, plate_blocks = [], [], [], []
    oid = 2                                            # object ids start at 2 (Bambu convention)
    for pi, plate in enumerate(plates):
        row, col = divmod(pi, cols)
        ox, oy = col * stride, -row * stride           # plate i's bed-origin in the scene
        instances = []
        for prt in plate["parts"]:
            m = _centered(prt["mesh"], (ox + BED/2 + prt["pos"][0], oy + BED/2 + prt["pos"][1]))
            objs.append('  <object id="%d" p:UUID="%s" type="model">\n%s\n  </object>'
                        % (oid, _u(), _mesh_xml(m)))
            builds.append('  <item objectid="%d" p:UUID="%s" transform="1 0 0 0 1 0 0 0 1 0 0 0" '
                          'printable="1"/>' % (oid, _u()))
            md = ['    <metadata key="name" value="%s"/>' % _a(prt["name"]),
                  '    <metadata key="extruder" value="1"/>']
            for k, v in prt.get("obj_settings", {}).items():
                md.append('    <metadata key="%s" value="%s"/>' % (_a(k), _a(v)))
            msobjs.append('  <object id="%d">\n%s\n  </object>' % (oid, "\n".join(md)))
            instances.append('    <model_instance>\n'
                             '      <metadata key="object_id" value="%d"/>\n'
                             '      <metadata key="instance_id" value="0"/>\n'
                             '    </model_instance>' % oid)
            oid += 1
        plate_blocks.append('  <plate>\n'
                            '    <metadata key="plater_id" value="%d"/>\n'
                            '    <metadata key="plater_name" value="%s"/>\n'
                            '    <metadata key="locked" value="false"/>\n%s\n'
                            '  </plate>'
                            % (pi + 1, _a(plate.get("name", "Plate %d" % (pi + 1))),
                               "\n".join(instances)))

    model = ('<?xml version="1.0" encoding="UTF-8"?>\n%s\n'
             ' <metadata name="Application">BambuStudio-02.06.00.51</metadata>\n'
             ' <metadata name="BambuStudio:3mfVersion">1</metadata>\n'
             ' <resources>\n%s\n </resources>\n'
             ' <build p:UUID="%s">\n%s\n </build>\n</model>\n'
             % (_MODEL_OPEN, "\n".join(objs), _u(), "\n".join(builds)))

    model_settings = ('<?xml version="1.0" encoding="UTF-8"?>\n<config>\n%s\n%s\n</config>\n'
                      % ("\n".join(msobjs), "\n".join(plate_blocks)))

    proj_cfg = json.dumps(proj, indent=4)

    content_types = ('<?xml version="1.0" encoding="UTF-8"?>\n'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">\n'
        ' <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>\n'
        ' <Default Extension="model" ContentType="application/vnd.ms-package.3dmanufacturing-3dmodel+xml"/>\n'
        ' <Default Extension="png" ContentType="image/png"/>\n</Types>\n')
    rels = ('<?xml version="1.0" encoding="UTF-8"?>\n'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">\n'
        ' <Relationship Target="/3D/3dmodel.model" Id="rel-1" '
        'Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"/>\n</Relationships>\n')
    slice_info = ('<?xml version="1.0" encoding="UTF-8"?>\n<config>\n  <header>\n'
        '    <header_item key="X-BBL-Client-Type" value="slicer"/>\n'
        '    <header_item key="X-BBL-Client-Version" value="02.06.00.51"/>\n'
        '  </header>\n</config>\n')

    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", content_types)
        z.writestr("_rels/.rels", rels)
        z.writestr("3D/3dmodel.model", model)
        z.writestr("Metadata/project_settings.config", proj_cfg)
        z.writestr("Metadata/model_settings.config", model_settings)
        z.writestr("Metadata/slice_info.config", slice_info)
    return path
