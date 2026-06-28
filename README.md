# bambu-3mf-export

A [Claude Code](https://claude.com/claude-code) / Claude **Agent Skill** that exports finished STL meshes to a real **Bambu Studio `.3mf` project** with print settings baked in. No "The 3mf is not from Bambu Lab, load geometry data only" warning, support / infill / filament / profile already set, multiple parts packed across named plates.

A plain `trimesh` or `lib3mf` `.3mf` carries geometry only, so Bambu Studio makes you re-enter every setting by hand. This skill writes the same package layout Bambu Studio itself writes, so the file opens as a real project with nothing to redial.

![Parts laid out for export](assets/viewer.png)

*A kit of parts (modeled with the companion [3d-print-modeling](https://github.com/m-esm/3d-print-modeling) skill) gets packed onto category plates and written as one multi-plate Bambu project.*

## What it does

- **Opens as a Bambu project, not raw geometry.** Starts from a validated A1 process/filament/printer profile template and overrides only the keys you care about, so there is no "not from Bambu Lab" warning.
- **Per-object overrides.** Support on for the part that needs it, denser infill for the load-bearing one, more walls for the threaded one, all in one file.
- **FINE / FAST profile splits.** Print detail parts (gears, threads) at 0.16mm and bulk parts (housings) at 0.28mm with lightning infill, in the same export.
- **Multi-plate packing.** Groups parts onto named plates and lays them out in Bambu Studio's exact `PartPlate` grid, so every part seats on its plate instead of floating off in a row.
- **Reference for `.3mf` internals.** SKILL.md documents the lib3mf gotchas (why we hand-assemble the ZIP), the two transform conventions, `negative_part` carving rules, XML-escaping and plate-name validation, and BambuStudio-CLI slicing for real time/filament measurement.

Pairs with [3d-print-modeling](https://github.com/m-esm/3d-print-modeling) for the design-and-verify loop that produces the STLs.

## Install

### Option 1: Manual (works everywhere, all projects)

```bash
git clone https://github.com/m-esm/bambu-3mf-export ~/.claude/skills/bambu-3mf-export
```

Restart Claude Code. The skill auto-loads when you ask to export a sliceable file, or run `/bambu-3mf-export`.

### Option 2: Plugin marketplace (supports updates)

```
/plugin marketplace add m-esm/bambu-3mf-export
/plugin install bambu-3mf-export@bambu-3mf-export
```

Update later with `/plugin marketplace update bambu-3mf-export`.

## Usage

> Export these STLs to a Bambu A1 .3mf with support on the bracket only and the gears at 0.16mm.

> Pack all 24 parts onto plates by category and write one sliceable project for PETG.

Or invoke it explicitly with `/bambu-3mf-export`.

## The writer

`scripts/bambu3mf.py` exposes one function:

```python
from bambu3mf import write_bambu_3mf

write_bambu_3mf(
    "out.3mf",
    plates,        # list of {"name": str, "parts": [{name, mesh, pos, obj_settings}]}
    overrides,     # project_settings.config keys to override (layer height, walls, ...)
)
```

A flat list of parts is treated as a single plate. `scripts/export_bambu_example.py` is a worked FINE/FAST two-profile export you adapt to your project. `scripts/bambu_profile_template.json` is the A1 profile base and must sit next to `bambu3mf.py`.

## Requirements

- Python 3.9+, `trimesh`, `numpy`. No lib3mf needed (the ZIP is hand-assembled, which is the whole point, lib3mf silently drops Bambu's sidecar configs).
- Profiles target the Bambu Lab A1 / A1 Mini by default; adapt the template for P1/X1.

## Security

Skills can run code. This one ships Python that Claude executes to assemble a `.3mf` ZIP from your meshes plus a JSON profile template. No network calls, no credential access. Read `SKILL.md` and `scripts/` before installing.

## License

MIT. See [LICENSE](LICENSE).
