"""Create and re-read-validate one nominal design in a dedicated worker process."""
from __future__ import annotations

import hashlib
import json
import ezdxf

from . import output_formats
from .cad_helpers import APP, meta
from .design import (ASSEMBLY_Y, Design, OPENING_Y, REFERENCE_GAP_X,
                     REFERENCE_VIEWS, TOL, configure, hardware_records,
                     hinge_axes, hinge_heights, inverse_map, load_spec,
                     local_to_assembly, meeting_stile_centres)
from .dxf_writer import (add_assembly, add_board, add_details, add_hardware,
                         add_opening, add_part_geometry, create_document,
                         pin_build_identity)
from .rendering import (cutzone, face_note, nest_entities, render_all,
                        render_assembly, render_closeup, render_details,
                        render_nesting, render_opening)
from .reports import write_manifests, write_readme
from .validator import (ValidationError, check_assembly_dimensions,
                        check_expectations, check_exports,
                        check_joint_pairs_and_solids,
                        check_layers_units_and_labels, check_metadata,
                        check_parts_and_board, check_pockets_and_dogbones,
                        check_recorder, check_references, reference_geometry,
                        validate)

# Reproducible output. Without this, ezdxf stamps the save time into $TDCREATE
# and $TDUPDATE, issues fresh $VERSIONGUID and $FINGERPRINTGUID values, and dates
# its own written-by marker, so two builds of identical geometry hash
# differently and package_manifest.json cannot tell a rebuild from an edit. The
# option only substitutes constants for those provenance fields; no geometry,
# layer or metadata content is affected. The revision travels in document
# metadata and on the sheet instead - see pin_build_identity.
ezdxf.options.write_fixed_meta_data_for_testing = True


def build(cfg):
    spec, parts = load_spec(cfg)
    doc, positions = create_document(cfg, spec, parts)
    # Write candidates beside the outputs and swap them in only after both phases
    # pass, so a rejected build leaves the previous spec and DXF as they were
    # instead of pairing a new spec with an old drawing.
    tmp = cfg.OUT / '_validated_candidate.dxf'
    tmpspec = cfg.OUT / '_validated_candidate_spec.json'
    candidates = {fmt.filename: cfg.OUT / ('_validated_candidate_' + fmt.filename) for fmt in output_formats.FORMATS}
    try:
        tmpspec.write_bytes((json.dumps(spec, ensure_ascii=False, indent=2) + '\n').encode('utf-8'))
        # Written from the document still in memory, so both phases read one file and the
        # report lists the same checks whichever phase produced it.
        for fmt in output_formats.FORMATS:
            fmt.write(cfg, doc, candidates[fmt.filename])
        pre = validate(cfg, doc, 'IN_MEMORY_BEFORE_SAVE', tmpspec, export_paths=candidates, expected_spec=spec)
        with open(tmp, 'wt', encoding=doc.output_encoding, errors='dxfreplace', newline='\n') as fp:
            doc.write(fp)
        checkdoc = ezdxf.readfile(tmp)
        report = validate(cfg, checkdoc, 'READ_BACK_FROM_SAVED_DXF', tmpspec, export_paths=candidates, expected_spec=spec)
        tmpspec.replace(cfg.SPEC)
        tmp.replace(cfg.DXF)
        for fmt in output_formats.FORMATS:
            candidates[fmt.filename].replace(fmt.path(cfg))
    finally:
        for candidate in (tmp, tmpspec, *candidates.values()):
            candidate.unlink(missing_ok=True)
    report.update(file=cfg.DXF.name, sha256=hashlib.sha256(cfg.DXF.read_bytes()).hexdigest(),
                  pre_save_status=pre['status'], ezdxf_version=ezdxf.__version__)
    (cfg.OUT / 'validation_report.json').write_bytes((json.dumps(report, ensure_ascii=False, indent=2) + '\n').encode('utf-8'))
    write_manifests(cfg, checkdoc)
    return checkdoc, report, positions
