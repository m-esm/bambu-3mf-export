#!/usr/bin/env python3
"""
EXAMPLE Bambu Lab A1 export, adapt the part lists + settings to your project.

Writes real Bambu Studio *projects* (.3mf) with print settings BAKED IN (no "not from
Bambu Lab, load geometry data only" warning). Strategy that worked well: split parts into
TWO profiles so the bulk prints fast + light, and only the detail parts get fine layers.

  • FINE  (precision): gears / threads / detail, 0.16 mm, 4 walls, denser infill.
  • FAST  (the rest):  housings / enclosures / big simple parts, 0.28 mm layer
                       (~40% less TIME), 3 walls, 10% lightning infill (less material),
                       with per-object overrides bumping structural parts back to 4 walls.

Run your `build.py` first to (re)generate the STLs, then `python3 export_bambu.py`.
Requires bambu3mf.py + bambu_profile_template.json in the same dir. The .3mf files are
regenerable → gitignore them.
"""
import trimesh, numpy as np
import trimesh.transformations as tf
from bambu3mf import write_bambu_3mf

BED = 256.0
FLIP_X = tf.rotation_matrix(np.pi, [1, 0, 0])     # print a part flat-face / top-down
ROTZ   = tf.rotation_matrix(np.pi/2, [0, 0, 1])   # in-plane 90° (free, part still lies flat)

# (filename, rotation-to-print-orientation or None, per-object setting overrides)
FINE = [
    ("worm.stl",   None,   {"sparse_infill_density": "25%", "brim_type": "outer_only",
                            "brim_width": "12", "enable_support": "1", "support_type": "tree(auto)"}),
    ("wheel.stl",  None,   {"sparse_infill_density": "50%"}),   # load-bearing → dense
    ("shaft.stl",  None,   {"brim_type": "outer_only", "brim_width": "10"}),
]
FAST = [
    ("housing_base.stl", None,   {"wall_loops": "4", "sparse_infill_density": "15%"}),  # holds bearings
    ("housing_lid.stl",  FLIP_X, {"wall_loops": "4", "sparse_infill_density": "15%"}),  # flat-top-down
    ("enclosure.stl",    None,   {}),
    ("enclosure_lid.stl",FLIP_X, {}),
]

FINE_SETTINGS = {
    "layer_height": "0.16", "wall_loops": "4", "top_shell_layers": "5", "bottom_shell_layers": "4",
    "sparse_infill_density": "15%", "sparse_infill_pattern": "gyroid",
    # AUTO tree support: only builds under real overhangs; self-supporting parts get none.
    "enable_support": "1", "support_type": "tree(auto)", "support_threshold_angle": "30",
    "support_top_z_distance": "0.2", "tree_support_branch_angle": "40",
    "brim_type": "auto_brim", "brim_width": "5",
    "outer_wall_speed": ["100"], "inner_wall_speed": ["200"],
    # tall-thin-part cooling knobs (e.g. a worm): full fan, modest min-layer-time, slightly lower temp.
    "slow_down_layer_time": ["12"], "slow_down_min_speed": ["12"],
    "fan_min_speed": ["100"], "fan_max_speed": ["100"], "nozzle_temperature": ["215"],
}
FAST_SETTINGS = {
    "layer_height": "0.28",                 # coarse layer → ~40% faster (no fine features here)
    "wall_loops": "3", "top_shell_layers": "3", "bottom_shell_layers": "3",
    "sparse_infill_density": "10%", "sparse_infill_pattern": "lightning",   # least material for a shell
    "enable_support": "1", "support_type": "tree(auto)", "support_threshold_angle": "30",
    "support_top_z_distance": "0.2", "tree_support_branch_angle": "40",
    "brim_type": "auto_brim", "brim_width": "5",
    "outer_wall_speed": ["200"], "inner_wall_speed": ["300"],
}
# For PETG / water parts, override the FINE/FAST settings instead:
#   "filament": ["Generic PETG"], nozzle 240/250, bed 80 (Textured PEI), reduced cooling
#   (none for the first 3 layers), brim 8 outer, first-layer speed 20, elephant-foot 0.15,
#   6 wall loops + 8 top/8 bottom shells for watertight, 40% infill on chunky bosses.

# Bambu honors support PER-OBJECT (model_settings.config), NOT the global project flag in a
# hand-built .3mf, so stamp support onto EVERY object. tree(auto) only builds under real overhangs.
SUPPORT = {"enable_support": "1", "support_type": "tree(auto)", "support_threshold_angle": "30"}

def load(f, rot):
    m = trimesh.load(f)
    if rot is not None:
        m.apply_transform(rot)
    return m

def _brim(settings):
    """Outer-brim width that will actually print for this part (0 if brim disabled)."""
    if settings.get("brim_type") in ("no_brim", "none"):
        return 0.0
    return float(settings.get("brim_width", 0))

def shelf_pack(items, brim_default=0.0, bed=BED, gap=6.0):
    """Greedy shelf packer → list of plates; each plate = [{name, mesh, fw, fd, pos, obj_settings}].
    pos is bed-relative XY (the writer centres the bed at 128,128). Each part is turned LANDSCAPE
    (long side along X); tallest-first rows; new plate when full. PACK BRIM-AWARE: nest the brim-grown
    footprint (bbox + 2·brim per axis), not raw bounds, with a ~6 mm air gap; else neighbouring brims
    merge and the bed-check passes a part whose brim hangs off-plate. The part centre = footprint
    centre (a symmetric outer brim stays centred), so pos still lands the mesh in-bed.
    Pass brim_default = your profile's global brim_width so un-overridden parts grow too."""
    sized, seen = [], {}
    for f, rot, obj in items:
        m = load(f, rot); e = m.bounds[1] - m.bounds[0]
        if e[1] > e[0]:                               # portrait → rotate to landscape
            m.apply_transform(ROTZ); e = m.bounds[1] - m.bounds[0]
        nm = f.replace(".stl", ""); seen[nm] = seen.get(nm, 0) + 1
        if seen[nm] > 1:
            nm = f"{nm}_{seen[nm]}"                    # unique names for repeated parts
        s = {**SUPPORT, **obj}
        b = obj.get("brim_width", brim_default) if obj.get("brim_type") not in ("no_brim", "none") else 0.0
        b = float(b)
        sized.append((nm, m, e[0] + 2 * b, e[1] + 2 * b, s))   # store brim-grown footprint
    sized.sort(key=lambda s: -s[3])                   # by footprint depth (Y), tallest first
    plates, x, y, rowh = [[]], gap, gap, 0.0
    for name, m, fw, fd, obj in sized:
        if x + fw + gap > bed:                        # wrap row
            x, y, rowh = gap, y + rowh + gap, 0.0
        if y + fd + gap > bed:                        # new plate
            plates.append([]); x, y, rowh = gap, gap, 0.0
        plates[-1].append(dict(name=name, mesh=m, fw=fw, fd=fd,
                               pos=(x + fw/2 - bed/2, y + fd/2 - bed/2), obj_settings=obj))
        x += fw + gap; rowh = max(rowh, fd)
    return plates

def emit(group, settings, base):
    plates = shelf_pack(group, brim_default=float(settings.get("brim_width", 0)))
    for i, parts in enumerate(plates, 1):
        out = f"bambu_{base}{i}.3mf"
        off = []
        for p in parts:                               # confirm every part (brim included) lands on the bed
            foot = np.array([p["fw"], p["fd"]])
            c = np.array([BED/2, BED/2]) + np.array(p["pos"]); lo, hi = c - foot/2, c + foot/2
            if (lo < -0.1).any() or (hi > BED + 0.1).any():
                off.append(p["name"])
        write_bambu_3mf(out, parts, dict(settings), plate_name=f"{base.capitalize()} plate {i}")
        flag = "  ** OFF PLATE: " + ",".join(off) if off else ""
        print(f"  {out:20s} ({len(parts)} parts), {', '.join(p['name'] for p in parts)}{flag}")

if __name__ == "__main__":
    print("Bambu A1 export, fine/fast split, settings baked in:\n")
    print(" FINE  (0.16 mm · 4 walls):")
    emit(FINE, FINE_SETTINGS, "fine")
    print("\n FAST  (0.28 mm · 3 walls · 10% lightning):")
    emit(FAST, FAST_SETTINGS, "fast")
