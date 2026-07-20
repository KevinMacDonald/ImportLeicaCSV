#Author-Hans Kellner
#Description-Import X,Y,Z values from a CSV file to create points, or lines, or splines within a sketch.

import adsk.core, adsk.fusion, traceback, math, random, os, csv

from . import patterns
from . import pipe
from . import leica
from . import stitch
from enum import Enum

# CONSTANTS

class Sketch_Style(Enum):
    SKETCH_POINTS = 0
    SKETCH_LINES = 1
    SKETCH_FITTED_SPLINES = 2
    SKETCH_SOLID_BODY = 3
    LAST_STYLE = 3

UNIT_STRINGS = {
    'mm': 'Millimeter',
    'cm': 'Centimeter',
    'meter': 'Meter',
    'in': 'Inch',
    'ft': 'Foot'
}

_IMPORT_CSV_POINTS_CMD_ID = 'hanskellner_insert_csv_points_id'
_TOGGLE_LABELS_CMD_ID = 'leica_toggle_point_labels_id'
_HIDE_SKETCHES_CMD_ID = 'leica_hide_all_sketches_id'
_SHOW_BODIES_CMD_ID = 'leica_show_all_bodies_id'
_STITCH_CMD_ID = 'leica_stitch_projects_id'

_STITCH_INPUT_TOLERANCE = 'stitchToleranceInputId'
_STITCH_INPUT_SHOW_LABELS = 'stitchShowLabelsInputId'
_STITCH_INPUT_NORMALIZE = 'stitchNormalizeInputId'

# Default point-match tolerance (cm).  Overlap count is handled automatically.
_STITCH_DEFAULT_TOLERANCE_CM = 3.0

_INSERT_PANEL_ID = 'InsertPanel'

_DROPDOWN_INPUT_ID_UNIT = 'unitDropDownInputId'
_DROPDOWN_INPUT_ID_STYLE = 'styleDropDownInputId'
_SELECTION_INPUT_ID_SOLID_BODY = 'solidBodySelectionInputId'
_SELECTION_INPUT_ID_SKETCH = 'sketchSelectionInputId'
_DROPDOWN_INPUT_ID_CONSTRUCTION_PLANE = 'constructionPlaneDropDownInputId'
_BOOL_INPUT_ID_SHOW_LABELS = 'showLabelsBoolInputId'
_BOOL_INPUT_ID_NORMALIZE = 'normalizeOriginBoolInputId'


_CONSTRUCTION_PLANE_XY = "XY Plane"
_CONSTRUCTION_PLANE_XZ = "XZ Plane"
_CONSTRUCTION_PLANE_YZ = "YZ Plane"

# GLOBALS

# event handlers to keep them referenced for the duration of the command
_app = adsk.core.Application.cast(None)
_ui = adsk.core.UserInterface.cast(None)

# Global set of event handlers to keep them referenced for the duration of the command
_handlers = []

# Units to use for imported points
_unit = 'cm'

# File to load
_csvFilename = ''

# Style of sketch entities to create
_style = Sketch_Style.SKETCH_LINES

# Which solid body selected
_solidBodyToClone = None

# If a sketch is selected, this is the name
_selectedSketchName = ''

# Which construction plane to place sketch when a sketch isn't specified
_constructionPlane = _CONSTRUCTION_PLANE_XY

# Show point-number labels when importing a Leica CSV
_showLabels = True

# Translate so the lowest point is at the origin (all Z >= 0) on import
_normalizeOrigin = True

# Custom-graphics groups holding the point-number labels, so they can be toggled
# on/off independently of the saved sketch points.
_labelGroups = []

# Command Inputs
_unitDropDownInput = adsk.core.DropDownCommandInput.cast(None)
_styleDropDownInput = adsk.core.DropDownCommandInput.cast(None)
_sketchSelectionInput = adsk.core.SelectionCommandInput.cast(None)
_constructionPlaneDropDownInput = adsk.core.DropDownCommandInput.cast(None)
_solidBodySelectionInput = adsk.core.DropDownCommandInput.cast(None)
_showLabelsBoolInput = adsk.core.BoolValueCommandInput.cast(None)


# Get the selected sketch name; otherwise an empty string
def getSelectedSketchName():
    if _sketchSelectionInput.selectionCount == 1:
        theSelection = _sketchSelectionInput.selection(0)

        if theSelection.entity.objectType == adsk.fusion.Sketch.classType():
            return theSelection.entity.name
            
    # Nothing selected so no sketch name
    return ''

# Get the selected entity (body or component)
def getSelectedEntity():
    if _solidBodySelectionInput.selectionCount == 1:
        return _solidBodySelectionInput.selection(0).entity
    else:
        return None

# Get the selected entity style to create
def getSelectedStyle():
    return _styleDropDownInput.selectedItem.index


# Converts a value from the user selected unit to 'cm'
# Returns a pair (bool: True on success; otherwise false, Value)
def convertValue(value):
    global _app, _ui

    design = _app.activeProduct
    newVal = design.unitsManager.convert(value, _unit, 'cm')

    # unitsManager.convert() returns -1 AND GetLastError() returns ExpressionError in the event of an error.
    if newVal == -1:
        (errReturnValue, errDescription) = _app.getLastError()
        if errReturnValue == adsk.fusion.ExpressionError:
            return (False, 0)

    return (True, newVal)

# Returns total count of points in all lines
def totalPointsInLines(lines):
    count = 0
    if lines != None:
        for pts in lines:
            count += len(pts)
    return count

# Command/event ids and message buffer for the copyable text dialog.
_SHOW_TEXT_CMD_ID = 'leica_show_copyable_text_id'
_SHOW_TEXT_EVENT_ID = 'leica_show_copyable_text_event'
_copyableMessage = ''


# A text-box command input renders its content as HTML, so escape the text and
# turn newlines into <br> so a multi-line traceback displays correctly.
def _toHtml(text):
    text = text.replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;')
    return text.replace('\n', '<br>')


# Builds the copyable text dialog: a single read-only, selectable text box.
class ShowTextCommandCreatedHandler(adsk.core.CommandCreatedEventHandler):
    def __init__(self):
        super().__init__()
    def notify(self, args):
        try:
            cmd = adsk.core.Command.cast(args.command)
            cmd.isOKButtonVisible = True
            inputs = cmd.commandInputs
            numRows = max(5, min(35, _copyableMessage.count('\n') + 2))
            tb = inputs.addTextBoxCommandInput('leica_copyable_text', '', _toHtml(_copyableMessage), numRows, True)
            tb.isFullWidth = True
        except:
            if _ui:
                _ui.messageBox('Failed:\n{}'.format(traceback.format_exc()))


# Custom-event handler that actually shows the dialog.  It runs on the main
# thread when no other command is active -- required, because a command cannot
# be launched from inside another command's execute handler.
class ShowTextEventHandler(adsk.core.CustomEventHandler):
    def __init__(self):
        super().__init__()
    def notify(self, args):
        try:
            # Recreate the definition each time so exactly ONE commandCreated
            # handler is attached.  Re-using a surviving definition stacked a new
            # handler per run, so the results dialog built its text box multiple
            # times -- the "doubled-up" content.
            cmdDef = _ui.commandDefinitions.itemById(_SHOW_TEXT_CMD_ID)
            if cmdDef:
                cmdDef.deleteMe()
            cmdDef = _ui.commandDefinitions.addButtonDefinition(_SHOW_TEXT_CMD_ID, 'Import Leica CSV - Details', '')
            onCreated = ShowTextCommandCreatedHandler()
            cmdDef.commandCreated.add(onCreated)
            _handlers.append(onCreated)
            cmdDef.execute()
        except:
            if _ui:
                _ui.messageBox(_copyableMessage)


# Request the copyable text dialog.  Deferred via a custom event so it appears
# after the current command finishes (a command can't start one directly).
def showCopyableText(message):
    global _copyableMessage
    _copyableMessage = message
    _app.fireCustomEvent(_SHOW_TEXT_EVENT_ID)


# Shows/hides the point-number labels (custom graphics) across the WHOLE
# document, so a single click controls every project's labels at once.  If no
# labels currently exist (e.g. after reopening the document, since custom
# graphics aren't saved), it rebuilds them from the metadata saved on the
# points -- drawing each component's labels back into that component, so their
# visibility also stays controllable per component via the browser light-bulb.
class ToggleLabelsCommandCreatedHandler(adsk.core.CommandCreatedEventHandler):
    def __init__(self):
        super().__init__()
    def notify(self, args):
        try:
            cmd = adsk.core.Command.cast(args.command)
            design = adsk.fusion.Design.cast(_app.activeProduct)
            if design is None:
                return

            # Every label in the document (scanning the document, not a session
            # list, is reload-proof).  Drop handles that are no longer valid.
            groups = []
            for g in allLabelGroups(design):
                try:
                    _ = g.isVisible      # raises if no longer valid
                    groups.append(g)
                except Exception:
                    pass

            if groups:
                # Labels exist -> flip them all to a single new state.
                anyVisible = False
                for g in groups:
                    try:
                        if g.isVisible:
                            anyVisible = True
                    except Exception:
                        pass
                newState = not anyVisible
                for g in groups:
                    try:
                        g.isVisible = newState
                    except Exception:
                        pass
                _app.activeViewport.refresh()
            else:
                # No labels anywhere -> rebuild from saved points, per component.
                (count, failures, labelError) = leica.redrawAllSavedLabels(design)
                if count > 0:
                    _app.activeViewport.refresh()
                # Surface only genuine errors; the action itself is silent.
                if labelError:
                    showCopyableText('First label error:\n' + labelError)
        except:
            if _ui:
                _ui.messageBox('Failed:\n{}'.format(traceback.format_exc()))


# One-shot action: turn OFF the light bulb of every sketch in the document, across
# all components -- internal ones and those pulled in via external references.  Not
# a toggle; it always hides.  Externally linked content can be read-only, so each
# sketch is set independently and failures are skipped rather than aborting.
class HideSketchesCommandCreatedHandler(adsk.core.CommandCreatedEventHandler):
    def __init__(self):
        super().__init__()
    def notify(self, args):
        try:
            design = adsk.fusion.Design.cast(_app.activeProduct)
            if design is None:
                return
            hidden = 0
            comps = design.allComponents
            for ci in range(comps.count):
                try:
                    sketches = comps.item(ci).sketches
                except Exception:
                    continue
                for si in range(sketches.count):
                    try:
                        sk = sketches.item(si)
                        if sk.isLightBulbOn:
                            sk.isLightBulbOn = False
                            hidden += 1
                    except Exception:
                        # e.g. read-only sketch in an externally linked component.
                        pass
            if hidden > 0:
                _app.activeViewport.refresh()
        except:
            if _ui:
                _ui.messageBox('Failed:\n{}'.format(traceback.format_exc()))


# One-shot action: turn ON the light bulb of every solid/surface body in the
# document, across all components -- internal and externally linked.  Not a toggle;
# it always shows.  Failures (e.g. read-only external content) are skipped.
class ShowBodiesCommandCreatedHandler(adsk.core.CommandCreatedEventHandler):
    def __init__(self):
        super().__init__()
    def notify(self, args):
        try:
            design = adsk.fusion.Design.cast(_app.activeProduct)
            if design is None:
                return
            shown = 0
            comps = design.allComponents
            for ci in range(comps.count):
                try:
                    bodies = comps.item(ci).bRepBodies
                except Exception:
                    continue
                for bi in range(bodies.count):
                    try:
                        body = bodies.item(bi)
                        if not body.isLightBulbOn:
                            body.isLightBulbOn = True
                            shown += 1
                    except Exception:
                        # e.g. read-only body in an externally linked component.
                        pass
            if shown > 0:
                _app.activeViewport.refresh()
        except:
            if _ui:
                _ui.messageBox('Failed:\n{}'.format(traceback.format_exc()))


# Collect every custom-graphics group in the document.  The labels are the only
# custom graphics this add-in draws, so these are our label groups.  Scanning the
# document (rather than a session list) is reload-proof: a Stop/Run resets Python
# globals but leaves the graphics in the document, which would otherwise orphan
# them.
def allLabelGroups(design):
    groups = []
    if design is None:
        return groups
    try:
        comps = design.allComponents
        for ci in range(comps.count):
            cg = comps.item(ci).customGraphicsGroups
            for gi in range(cg.count):
                groups.append(cg.item(gi))
    except Exception:
        pass
    return groups


# Remove existing point-number labels.  Custom graphics are independent of the
# sketch points, so deleting points leaves the labels behind -- this clears them
# (across the whole document) before a new import.
def clearLabels(design):
    global _labelGroups
    _labelGroups = []
    try:
        comps = design.allComponents
        for ci in range(comps.count):
            cg = comps.item(ci).customGraphicsGroups
            while cg.count > 0:
                cg.item(0).deleteMe()
    except Exception:
        pass
    try:
        _app.activeViewport.refresh()
    except Exception:
        pass


# Sketch-name prefixes this add-in gives the point clouds it creates.  A re-import
# is meant to REPLACE the previous result, so these are deleted first; otherwise
# each run leaves its sketch (and the saved POINT attributes that rebuild labels)
# behind, and old labels/points pile up across runs and restarts.
_GENERATED_SKETCH_PREFIXES = ('Stitched Leica Points', 'Leica Points - ', 'CSV Points - ')


def deleteGeneratedSketches(design):
    """
    Delete sketches this add-in created in earlier runs (across all components),
    so a re-import starts from a clean slate.  Removing a sketch also removes its
    points and their POINT attributes, so stale labels can't be rebuilt later.

    Returns the number of sketches removed.
    """
    removed = 0
    if design is None:
        return removed
    try:
        comps = design.allComponents
        for ci in range(comps.count):
            sketches = comps.item(ci).sketches
            # Walk backwards: the collection re-indexes as we delete from it.
            for si in range(sketches.count - 1, -1, -1):
                try:
                    sk = sketches.item(si)
                    name = sk.name
                except Exception:
                    continue
                if any(name.startswith(p) for p in _GENERATED_SKETCH_PREFIXES):
                    try:
                        sk.deleteMe()
                        removed += 1
                    except Exception:
                        pass
    except Exception:
        pass
    return removed


# Import a Leica CSV: parse it, then create sketch points, number labels, and
# store each row's metadata as attributes on the points.
def importLeicaFile(design):
    global _ui, _csvFilename, _selectedSketchName, _constructionPlane, _showLabels, _labelGroups, _normalizeOrigin

    # Import into the component currently being edited, not always the root.
    targetComp = design.activeComponent

    (points, errMsg) = leica.parseLeicaCSV(_csvFilename)
    if errMsg is not None:
        _ui.messageBox("{}\n\nCSV file: {}".format(errMsg, _csvFilename))
        return

    if len(points) == 0:
        _ui.messageBox("No points found in CSV file: {}".format(_csvFilename))
        return

    # Optionally move the lowest point to the origin so all Z >= 0.
    if _normalizeOrigin:
        stitch.normalize_lowest_origin(points)

    # Find the target sketch (selected one) or create a new sketch on the plane.
    theSketch = None
    if _selectedSketchName != '':
        theSketch = targetComp.sketches.itemByName(_selectedSketchName)

    if theSketch is None:
        plane = targetComp.xYConstructionPlane
        if _constructionPlane == _CONSTRUCTION_PLANE_XZ:
            plane = targetComp.xZConstructionPlane
        elif _constructionPlane == _CONSTRUCTION_PLANE_YZ:
            plane = targetComp.yZConstructionPlane

        theSketch = targetComp.sketches.add(plane)
        theSketch.name = "Leica Points - " + theSketch.name
        theSketch.is3D = True   # holds true 3D survey points, not projected to the plane

    # Progress dialog over the points.
    progressDialog = _ui.createProgressDialog()
    progressDialog.isCancelButtonShown = True
    progressDialog.show('Importing Leica CSV', 'Creating %v of %m (%p)', 0, len(points), 1)

    theSketch.isComputeDeferred = True      # Speed up bulk creation
    theSketch.areProfilesShown = False

    (created, cancelled) = leica.createSketchEntities(theSketch, points, progressDialog=progressDialog)

    theSketch.isComputeDeferred = False
    theSketch.areProfilesShown = False
    progressDialog.hide()

    # Remove any leftover labels from a previous import before drawing new ones.
    clearLabels(design)

    # Draw the point-number labels as billboard custom graphics (session-only).
    labelFailures = 0
    labelError = None
    if _showLabels and not cancelled:
        (_labelCount, labelFailures, cgGroup, labelError) = leica.createPointLabels(targetComp, points)
        _labelGroups.append(cgGroup)   # remember so labels can be toggled later
        _app.activeViewport.refresh()

    if cancelled:
        msg = "Import cancelled after {} of {} point(s).".format(created, len(points))
    else:
        msg = "Imported {} point(s) into sketch '{}'.".format(created, theSketch.name)
        if _showLabels:
            msg += ("\n\nPoint-number labels are shown as 3D billboard text. "
                    "Note: these labels are not saved with the document and will "
                    "disappear when it is reopened.")
    if _showLabels and labelFailures > 0:
        msg += "\n\nNote: {} label(s) could not be created.".format(labelFailures)

    if labelError:
        # Show in a copyable text-box dialog so the traceback can be pasted.
        showCopyableText(msg + "\n\nFirst label error:\n" + labelError)
    else:
        _ui.messageBox(msg)


# ---------------------------------------------------------------------------
# Stitch Leica Projects: combine several project folders into one point cloud.
# ---------------------------------------------------------------------------

# Find each immediate subfolder's Leica CSV and parse it.  Returns
# (projects, skippedFolders) where projects = [{'name': folderPath, 'points':[...]}].
# The parent-child map decides which of these are actually used.
def loadLeicaProjects(parentFolder):
    projects = []
    skipped = []

    subdirs = []
    for entry in sorted(os.listdir(parentFolder)):   # sort => chronological by name
        full = os.path.join(parentFolder, entry)
        if os.path.isdir(full):
            subdirs.append(full)

    for folder in subdirs:
        csvPath = None
        for fname in sorted(os.listdir(folder)):
            if fname.lower().endswith('.csv'):
                candidate = os.path.join(folder, fname)
                if leica.looksLikeLeicaFile(candidate):
                    csvPath = candidate
                    break
        if csvPath is None:
            skipped.append((folder, 'no Leica CSV found'))
            continue

        (points, errMsg) = leica.parseLeicaCSV(csvPath)
        if errMsg is not None or not points:
            skipped.append((folder, errMsg or 'no points'))
            continue

        projects.append({'name': folder, 'points': points, 'csv': csvPath})

    return (projects, skipped)


# Name of the optional manual parent-child map placed in the parent folder.
_PARENT_CHILD_MAP_NAME = 'parent-child-map.txt'


def parseParentChildMap(path):
    """
    Parse the optional manual parent-child map.  Format ('//' starts a comment):

        R <root-tag>
        PC <child-tag> --> <parent-tag>   (the 'PC' prefix is optional)
        A <child-point> <parent-point>    (one per shared anchor; attaches to the
                                           most recent parent-child line)
        BAD <point> [<point> ...]         (points in the current project to omit
                                           on import -- e.g. obscured by vegetation
                                           and wildly inaccurate; a BAD point may
                                           not also be used as an anchor)

    A 'SKETCH_NAME: <text>' line names the project introduced by the most recent
    R or PC line (the human-readable layer name), e.g.
        R 56-03
        SKETCH_NAME: Origin from 41st
        PC 32-51 --> 56-03
        SKETCH_NAME: East face from 41st

    Tags are the project MM-SS tags.  Returns (spec, errors) where spec =
    {'root': tag, 'edges': [{'child','parent','anchors':[...]}], 'names': {tag: name},
     'bad': {tag: set(point-nums)}}.
    """
    root = None
    edges = []
    names = {}
    bad = {}          # {tag: set of point-num strings to omit on import}
    xz_plane = None   # {'tag','p1','p2'}: rotate that project about Z to set orientation
    errors = []
    cur = None        # current edge dict (for A lines)
    cur_tag = None    # current project tag (for SKETCH_NAME / XZ_PLANE lines)
    try:
        with open(path) as f:
            rawLines = f.readlines()
    except Exception:
        return None, ['Could not read {}'.format(os.path.basename(path))]

    for i, raw in enumerate(rawLines, 1):
        line = raw.split('//', 1)[0].strip()      # drop comments + surrounding space
        if not line:
            continue
        # Keyword lines that attach to the most recently introduced project.
        keyword, sep, rest = line.partition(':')
        if sep and keyword.strip().upper() == 'SKETCH_NAME':
            nm = rest.strip()
            if cur_tag is None:
                errors.append('line {}: SKETCH_NAME before any R/PC line'.format(i))
            elif nm:
                names[cur_tag] = nm
            else:
                errors.append('line {}: SKETCH_NAME has no text'.format(i))
            continue
        if sep and keyword.strip().upper() == 'XZ_PLANE':
            toks = rest.split()
            if cur_tag is None:
                errors.append('line {}: XZ_PLANE before any R/PC line'.format(i))
            elif len(toks) >= 2:
                xz_plane = {'tag': cur_tag, 'p1': toks[0], 'p2': toks[1]}
            else:
                errors.append('line {}: XZ_PLANE needs two point numbers'.format(i))
            continue
        parts = line.split()
        head = parts[0].upper()
        if head == 'R':
            if len(parts) >= 2:
                root = parts[1]
                cur_tag = parts[1]
            else:
                errors.append('line {}: "R" needs a project tag'.format(i))
            cur = None
        elif head == 'A':
            if cur is None:
                errors.append('line {}: anchor "A" before any parent-child line'.format(i))
            elif len(parts) >= 3:
                cur['anchors'].append((parts[1], parts[2]))
            else:
                errors.append('line {}: "A" needs <child point> <parent point>'.format(i))
        elif head == 'BAD':
            if cur_tag is None:
                errors.append('line {}: "BAD" before any R/PC line'.format(i))
            elif len(parts) >= 2:
                bad.setdefault(cur_tag, set()).update(parts[1:])
            else:
                errors.append('line {}: "BAD" needs a point number'.format(i))
        elif '-->' in line:                        # parent-child ('PC' optional)
            body = line[len(parts[0]):].strip() if head == 'PC' else line
            lhs, _, rhs = body.partition('-->')
            child, parent = lhs.strip(), rhs.strip()
            if child and parent:
                cur = {'child': child, 'parent': parent, 'anchors': []}
                edges.append(cur)
                cur_tag = child
            else:
                errors.append('line {}: malformed parent-child line: {}'.format(i, line))
                cur = None
        else:
            errors.append('line {}: unrecognized line: {}'.format(i, line))

    if root is None:
        errors.append('no root line ("R <tag>") found')

    # A BAD point must not also be used as an anchor (omitting it would break the
    # link).  A point can serve as an anchor in either role -- child or parent --
    # and XZ_PLANE points orient the root, so check all three.
    anchorsByTag = {}
    for e in edges:
        anchorsByTag.setdefault(e['child'], set())
        anchorsByTag.setdefault(e['parent'], set())
        for (cn, pn) in e['anchors']:
            anchorsByTag[e['child']].add(cn)
            anchorsByTag[e['parent']].add(pn)
    if xz_plane:
        anchorsByTag.setdefault(xz_plane['tag'], set()).update(
            (xz_plane['p1'], xz_plane['p2']))
    for tag in sorted(bad):
        for pn in sorted(bad[tag] & anchorsByTag.get(tag, set())):
            errors.append('point {} in project "{}" is marked BAD but is also used '
                          'as an anchor -- remove one'.format(pn, tag))

    return {'root': root, 'edges': edges, 'names': names, 'xz_plane': xz_plane,
            'bad': bad}, errors


def sketchNameForTag(spec, tag):
    """Sketch (layer) name for a project: the tag with its SKETCH_NAME appended
    (e.g. '56-03 Origin from 41st'), or just the tag when no name was given.
    Isolated so the map's naming syntax can change in one place."""
    nm = (spec.get('names') if spec else None) or {}
    name = nm.get(tag)
    return (tag + ' ' + name) if name else tag


# Build the merged/labelled point list from the stitch + dedupe results.
# Each merged point's 'num' is its label ("<MM-SS>_<n>"); meta carries provenance.
def buildMergedPoints(merged, tags, tagColors=None):
    mergedPoints = []
    for m in merged:
        primary = m['sources'][0]            # earliest project (folders are sorted)
        projFolder = primary['project']
        tag = tags.get(projFolder, 'proj')
        num = primary['num']
        label = (tag + '_' + num) if num else tag
        # De-duping is within-project only, so every merged point has a single
        # source project; shared cross-project points stay separate (no seam).

        meta = dict(primary['meta'])         # copy original metadata
        meta['POINT'] = label

        # Resolve the primary photo to a path inside the project folder.
        origPhoto = primary['meta'].get('File name', '')
        if origPhoto:
            meta['Photo'] = os.path.join(projFolder, os.path.basename(origPhoto))

        sourceTags = sorted(set(tags.get(s['project'], '?') for s in m['sources']))
        meta['SourceTags'] = ';'.join(sourceTags)
        meta['MergeCount'] = str(m['count'])

        point = {'num': label, 'pnum': num, 'x': m['x'], 'y': m['y'], 'z': m['z'],
                 'meta': meta, 'tag': tag}
        if tagColors is not None:
            point['color'] = tagColors.get(tag, (255, 215, 0))   # colour by project
        mergedPoints.append(point)
    return mergedPoints


# Write the merged points to a Leica-compatible CSV (coordinates in metres).
def writeMergedCSV(path, mergedPoints):
    header = ['POINT', 'X', 'Y', 'Z', 'Date', 'Time', 'Photo', 'SourceTags', 'MergeCount']
    with open(path, 'w', newline='') as f:
        writer = csv.writer(f)
        writer.writerow(header)
        for p in mergedPoints:
            meta = p['meta']
            writer.writerow([
                p['num'],
                p['x'] / 100.0, p['y'] / 100.0, p['z'] / 100.0,   # cm -> metres
                meta.get('Date', ''), meta.get('Time', ''),
                meta.get('Photo', ''), meta.get('SourceTags', ''), meta.get('MergeCount', ''),
            ])


# Main stitch routine: load projects, place via the parent-child map, de-dupe,
# write CSV, import.
def stitchLeicaProjects(design, parentFolder, tolCm, showLabels, normalize=True):
    global _labelGroups

    (allProjects, skipped) = loadLeicaProjects(parentFolder)

    if len(allProjects) < 1:
        _ui.messageBox("No project folders with Leica CSVs found under:\n{}".format(parentFolder))
        return

    # Project alignment comes from the manual parent-child map (operator-verified
    # anchors), which also decides WHICH projects are included: folders not named
    # in the map are ignored.  A single project needs no map -- it is its own root.
    mapPath = os.path.join(parentFolder, _PARENT_CHILD_MAP_NAME)
    mapMode = os.path.isfile(mapPath)
    mapErrors = []
    ignored = []

    if not mapMode:
        if len(allProjects) > 1:
            _ui.messageBox(
                "No '{}' found in:\n{}\n\nStitching multiple projects needs a parent-child "
                "map (a root, 'PC child --> parent' links, and 'A childPoint parentPoint' "
                "anchors). Add one, or keep a single project per folder.".format(
                    _PARENT_CHILD_MAP_NAME, parentFolder))
            return
        spec = None
        projects = allProjects
    else:
        spec, mapErrors = parseParentChildMap(mapPath)
        # Tags the map refers to (root + every parent/child).
        mapTags = set()
        if spec:
            if spec.get('root'):
                mapTags.add(spec['root'])
            for e in spec['edges']:
                mapTags.add(e['child'])
                mapTags.add(e['parent'])
        allTags = stitch.assign_unique_tags([p['name'] for p in allProjects], 'MMSS')
        projects = [p for p in allProjects if allTags[p['name']] in mapTags]
        ignored = [p for p in allProjects if allTags[p['name']] not in mapTags]
        # Complain about map entries with no matching folder.
        present = set(allTags[p['name']] for p in projects)
        for t in sorted(mapTags):
            if t not in present:
                mapErrors.append('map names "{}" but no matching project folder was found'.format(t))
        if not projects:
            _ui.messageBox("The parent-child map names no projects that exist under:\n{}".format(parentFolder))
            return

    folderNames = [p['name'] for p in projects]
    tags = stitch.assign_unique_tags(folderNames, 'MMSS')

    # Omit points flagged BAD in the map (e.g. obscured by vegetation).  Done
    # before stitching so they can't influence alignment or appear in the import.
    # (Re-import loads projects fresh each run, so mutating points here is safe.)
    badByTag = (spec.get('bad') if spec else None) or {}
    badOmitted = 0
    if badByTag:
        for p in projects:
            bset = badByTag.get(tags[p['name']])
            if bset:
                kept = [pt for pt in p['points'] if str(pt['num']) not in bset]
                badOmitted += len(p['points']) - len(kept)
                p['points'] = kept

    progressDialog = _ui.createProgressDialog()
    progressDialog.show('Stitching Leica Projects',
                        'Placing {} projects...'.format(len(projects)),
                        0, len(projects), 0)

    if mapMode:
        tagToIdx = {}
        for i, name in enumerate(folderNames):
            tagToIdx.setdefault(tags[name], i)
        rootIdx = tagToIdx.get(spec['root']) if spec else None
        edgeTuples = []
        for e in (spec['edges'] if spec else []):
            ci = tagToIdx.get(e['child'])
            pi = tagToIdx.get(e['parent'])
            if ci is not None and pi is not None:       # missing ones already reported
                edgeTuples.append((ci, pi, e['anchors']))
        if rootIdx is None:
            mapErrors.append('root "{}" not found among the project folders'.format(spec['root'] if spec else '?'))
        result = stitch.stitch_from_map(projects, rootIdx if rootIdx is not None else -1,
                                        edgeTuples, tolCm)
    else:
        # Single project: it is the root, nothing to align.
        result = stitch.stitch_from_map(projects, 0, [], tolCm)
    merged = stitch.dedupe(result['global_points'], tolCm)

    progressDialog.hide()
    # Stable colour per project, in capture (folder) order, so each project's
    # labels are drawn in a distinct colour.
    tagColors = {tags[f]: leica.project_label_color(i) for i, f in enumerate(folderNames)}
    mergedPoints = buildMergedPoints(merged, tags, tagColors)

    rootIdxN = result.get('root', -1)
    rootGlobal = [g for g in result['global_points'] if g.get('pindex') == rootIdxN]

    # XZ_PLANE (root only): a small yaw about the Z axis through the origin so the
    # chosen baseline sets the +X direction.  PURE rotation -- the origin is fixed,
    # so the two baseline points end up with EQUAL Y (parallel to X), not Y = 0.
    # Compute the angle from the MERGED points actually imported (one of them may
    # be a shared anchor averaged a few mm from the raw reading); using the merged
    # positions makes those two points come out exactly equal in Y.
    cosT, sinT = 1.0, 0.0
    xz = spec.get('xz_plane') if spec else None
    rootTag = stitch.project_tag(folderNames[rootIdxN], 'MMSS') if 0 <= rootIdxN < len(folderNames) else None
    if xz:
        if xz.get('tag') != rootTag:
            mapErrors.append('XZ_PLANE is only applied on the root project')
        else:
            mergedRoot = {p.get('pnum'): p for p in mergedPoints if p.get('tag') == rootTag}
            a = mergedRoot.get(str(xz['p1']))
            b = mergedRoot.get(str(xz['p2']))
            if a and b:
                # Align the vector point<p2> -> point<p1> (8 -> 7) with +X.
                theta = -math.atan2(a['y'] - b['y'], a['x'] - b['x'])
                cosT, sinT = math.cos(theta), math.sin(theta)
            else:
                mapErrors.append('XZ_PLANE points {}/{} not found in root'.format(xz['p1'], xz['p2']))

    def _rotXY(x, y):
        return (cosT * x - sinT * y, sinT * x + cosT * y)

    if (cosT, sinT) != (1.0, 0.0):
        for p in mergedPoints:
            p['x'], p['y'] = _rotXY(p['x'], p['y'])

    # Separately, 'lowest point at origin' (root-anchored) translates the model so
    # coordinates stay stable as projects are added.  Computed in the rotated
    # frame.  Turn this off if you want the origin truly untouched by the stitch.
    if normalize and rootGlobal:
        low = min(rootGlobal, key=lambda g: g['z'])
        sx, sy = _rotXY(low['x'], low['y'])
        sz = low['z']
        for p in mergedPoints:
            p['x'] -= sx
            p['y'] -= sy
            p['z'] -= sz

    # Write the merged CSV next to the projects.
    outCsv = os.path.join(parentFolder, 'stitched_points.csv')
    csvWritten = True
    try:
        writeMergedCSV(outCsv, mergedPoints)
    except Exception:
        csvWritten = False

    # Parameters this run used -- prepended to BOTH the on-disk report and the
    # results dialog so either is self-describing.
    paramLines = []
    paramLines.append("=== Run parameters ===")
    paramLines.append("   Mode:               {}".format(
        "parent-child map (manual anchors)" if mapMode else "single project (root)"))
    paramLines.append("   Match tolerance:    {:.2f} cm  (align anchors / dedupe double captures within a project)".format(tolCm))
    if badByTag:
        paramLines.append("   Bad points omitted: {} (flagged BAD in the map)".format(badOmitted))
    paramLines.append("   Show labels:        {}".format(bool(showLabels)))
    paramLines.append("   Origin at root's lowest pt: {}".format(bool(normalize)))
    if xz and (cosT, sinT) != (1.0, 0.0):
        paramLines.append("   XZ_PLANE yaw about origin: {:.3f} deg  (pt {}->{} to +X)".format(
            math.degrees(math.atan2(sinT, cosT)), xz['p2'], xz['p1']))
    paramLines.append("   Projects included ({}):".format(len(projects)))
    for p in projects:
        paramLines.append("      - {}".format(os.path.basename(p['name'])))
    if ignored:
        paramLines.append("   Ignored (not in map) ({}):".format(len(ignored)))
        for p in ignored:
            paramLines.append("      - {}".format(os.path.basename(p['name'])))
    paramLines.append("")

    # Parent-child map link quality (so weak/failed links are obvious).
    mapLines = []
    if mapMode:
        mapLines.append("=== Parent-child map links (child --> parent) ===")
        for info in result.get('map_edges', []):
            ctag = stitch.project_tag(folderNames[info['child']], 'MMSS')
            ptag = stitch.project_tag(folderNames[info['parent']], 'MMSS')
            if info['error']:
                mapLines.append("   {} --> {}: FAILED -- {}".format(ctag, ptag, info['error']))
            else:
                warn = "   <-- WEAK: 2 anchors only (unverified)" if info['n'] <= 2 else ""
                mapLines.append("   {} --> {}: {} anchor(s), {}, fit {:.2f} cm{}".format(
                    ctag, ptag, info['n'], info['mode'], info.get('rmsd') or 0.0, warn))
            for (cn, pn) in info.get('missing', []):
                mapLines.append("        ! anchor {} --> {}: point number not found".format(cn, pn))
            # Anchor-pair distance check: the spacing between two anchors is the
            # same in both projects (rigid invariant).  Each anchor is good to ~the
            # match tolerance, and a distance is the difference of two of them, so
            # noise alone can reach ~2x tolerance; beyond that, suspect a wrong
            # point.  (Non-blocking -- stitching proceeds regardless.)
            mismatchCm = 2.0 * tolCm
            for dc in info.get('dist_checks', []):
                bad = abs(dc['diff']) > mismatchCm
                mapLines.append(
                    "        {} {}#{}~#{} = {:.1f} cm  vs  {}#{}~#{} = {:.1f} cm   diff {:+.1f} cm".format(
                        "MISMATCH" if bad else "ok      ",
                        ctag, dc['child'][0], dc['child'][1], dc['child_dist'],
                        ptag, dc['parent'][0], dc['parent'][1], dc['parent_dist'],
                        dc['diff']))

        # Structural problems (cycles, multiple parents, no path to root).
        def _structMsg(kind, idx):
            t = stitch.project_tag(folderNames[idx], 'MMSS') if 0 <= idx < len(folderNames) else '?'
            return {
                'root_as_child': 'root "{}" is also listed as a child -- line ignored'.format(t),
                'multi_parent':  'project "{}" is given more than one parent -- keeping the first'.format(t),
                'cycle':         'CIRCULAR parent-child reference involving "{}"'.format(t),
                'no_path':       'project "{}" has no parent-child path back to the root'.format(t),
            }.get(kind, '{} ({})'.format(kind, t))
        structMsgs = [_structMsg(k, i) for (k, i) in result.get('structure_errors', [])]
        allWarn = structMsgs + mapErrors
        if allWarn:
            mapLines.append("")
            mapLines.append("Map warnings:")
            for e in allWarn:
                mapLines.append("   - " + e)
        mapLines.append("")

    # Write the human-readable match report next to the CSV.
    outReport = os.path.join(parentFolder, 'stitched_report.txt')
    reportWritten = True
    try:
        reportText = stitch.build_match_report(projects, tags, merged, result['unmatched'],
                                               result.get('two_point_edges'),
                                               within_dups=result.get('within_dups'))
        reportText = "\n".join(paramLines + mapLines) + "\n" + reportText
        with open(outReport, 'w') as rf:
            rf.write(reportText)
    except Exception:
        reportWritten = False

    # One COMPONENT per project (named by the abbreviation), each holding a sketch
    # (named '<tag> <SKETCH_NAME>') of that project's points, plus its labels.
    # Points and labels live in the component, so its browser light-bulb hides
    # both together.  An existing component (by name) is left untouched, so new
    # projects are added incrementally without disturbing references -- and only
    # NEW components incur Fusion's (slow) component-creation cost.
    import time
    rootComp = design.rootComponent
    identity = adsk.core.Matrix3D.create()

    # Clean up legacy artifacts only: the old single merged sketch and any labels
    # that were drawn in the root component.  Per-project component labels are left
    # in place so re-imports don't have to repaint every label.
    deleteGeneratedSketches(design)
    try:
        rcg = rootComp.customGraphicsGroups
        while rcg.count > 0:
            rcg.item(0).deleteMe()
    except Exception:
        pass

    def _componentByName(name):
        comps = design.allComponents
        for ci in range(comps.count):
            try:
                c = comps.item(ci)
                if c.name == name:
                    return c
            except Exception:
                pass
        return None

    # Group the merged points by their (primary) project tag, in capture order.
    byTag = {}
    for p in mergedPoints:
        byTag.setdefault(p.get('tag', 'proj'), []).append(p)
    orderedTags = []
    for name in folderNames:
        t = tags[name]
        if t in byTag and t not in orderedTags:
            orderedTags.append(t)
    for t in byTag:                                   # any stragglers
        if t not in orderedTags:
            orderedTags.append(t)

    importProgress = _ui.createProgressDialog()
    importProgress.show('Creating Stitched Points', 'Project %v of %m', 1, len(orderedTags), 0)

    createdSketches = []
    skippedSketches = []
    labelError = None
    cancelled = False
    t_geom = 0.0      # time spent creating components/sketches/points
    t_labels = 0.0    # time spent drawing labels
    for ti, tag in enumerate(orderedTags):
        importProgress.progressValue = ti + 1            # show 1..N, not 0..N-1
        pts = byTag[tag]
        # Component shares the sketch's name ('<tag> SKETCH_NAME'), so the
        # browser shows the same label on the component and the sketch inside it.
        compName = sketchNameForTag(spec, tag)
        comp = _componentByName(compName)
        wasCreated = comp is None
        if wasCreated:
            t0 = time.time()
            occ = rootComp.occurrences.addNewComponent(identity)   # identity => world frame
            comp = occ.component
            comp.name = compName
            sk = comp.sketches.add(comp.xYConstructionPlane)
            sk.name = compName
            sk.is3D = True
            sk.isComputeDeferred = True
            sk.areProfilesShown = False
            (_created, cancelled) = leica.createSketchEntities(sk, pts)
            sk.isComputeDeferred = False
            sk.areProfilesShown = False
            createdSketches.append(comp.name)
            t_geom += time.time() - t0
        else:
            skippedSketches.append(comp.name)           # leave it (and its references) as-is
        # Labels live in the project's component (session-only).  Only draw them
        # when the component is new or has none yet (e.g. after a reopen) -- skip
        # the repaint for components that already have their labels.
        if showLabels and (wasCreated or comp.customGraphicsGroups.count == 0):
            t0 = time.time()
            (_lc, _lf, cgGroup, le) = leica.createPointLabels(comp, pts)
            _labelGroups.append(cgGroup)
            if le and not labelError:
                labelError = le
            t_labels += time.time() - t0
        if cancelled:
            break
    importProgress.hide()
    if showLabels:
        _app.activeViewport.refresh()

    # Build the results dialog text, leading with the same run parameters.
    lines = list(paramLines + mapLines)

    rawMeasured = sum(len(p['points']) for p in projects)
    lines.append("Placed {} of {} project(s); {} point(s) ({} measured).".format(
        len(projects) - len(result['unmatched']), len(projects), len(merged), rawMeasured))
    rootIdxR = result.get('root', -1)
    if 0 <= rootIdxR < len(folderNames):
        lines.append("Root project: {}".format(stitch.project_tag(folderNames[rootIdxR], 'MMSS')))
    if createdSketches:
        lines.append("Created component(s): " + ", ".join(createdSketches))
    if skippedSketches:
        lines.append("Skipped existing component(s), left as-is: " + ", ".join(skippedSketches))
    lines.append("Timing: component+sketch creation {:.1f}s ({} new), labels {:.1f}s".format(
        t_geom, len(createdSketches), t_labels))

    # Per-link quality.  Vertical tilt should be ~0 deg if every capture was
    # leveled (shared gravity-vertical) -- a good check on that assumption.
    if result['used_edges']:
        lines.append("")
        lines.append("Links used (tilt ~0 deg expected for leveled captures):")
        for (u, v, w) in result['used_edges']:
            e = result['edges'].get((min(u, v), max(u, v)))
            if not e:
                continue
            tilt = stitch.vertical_tilt_deg(e['R'])
            lines.append("   {} <-> {}: {} shared pts, fit {:.2f} cm, tilt {:.2f} deg".format(
                stitch.project_tag(folderNames[u], 'MMSS'),
                stitch.project_tag(folderNames[v], 'MMSS'),
                e['inliers'], e['rmsd'], tilt))

    # 2-point fallback links rely on the shared-vertical (leveling) assumption
    # and have no third point to verify -- warn about them explicitly.
    if result['two_point_edges']:
        lines.append("")
        lines.append("WARNING: these links used only 2 shared points (shared-vertical "
                     "assumption, UNVERIFIED - check them):")
        for (parent, child, inl, err) in result['two_point_edges']:
            lines.append("   - {} <-- {}: 2 shared pts, fit {:.2f} cm".format(
                stitch.project_tag(folderNames[parent], 'MMSS'),
                stitch.project_tag(folderNames[child], 'MMSS'), err))

    if result['unmatched']:
        lines.append("")
        lines.append("ORPHANED projects (no match found - points NOT added to the CSV; "
                     "delete or recapture with more overlap, then retry):")
        for i in result['unmatched']:
            deg = stitch.node_degrees(len(projects), result['edges'])[i]
            lines.append("   - {}   (overlaps with {} other project(s))".format(
                os.path.basename(projects[i]['name']), deg))

    # Note disconnected sub-groups (a gap in the chain, distinct from isolated).
    bigComps = [c for c in result['components'] if len(c) > 1 and result['root'] not in c]
    if bigComps:
        lines.append("")
        lines.append("NOTE: these projects matched EACH OTHER but not the main group "
                     "(a gap in the chain):")
        for c in bigComps:
            lines.append("   - " + ", ".join(os.path.basename(projects[i]['name']) for i in c))

    if skipped:
        lines.append("")
        lines.append("Skipped folders (no usable Leica CSV):")
        for (folder, why) in skipped:
            lines.append("   - {}  ({})".format(os.path.basename(folder), why))

    lines.append("")
    lines.append("Merged CSV: " + (outCsv if csvWritten else "(failed to write)"))
    lines.append("Match report: " + (outReport if reportWritten else "(failed to write)"))
    if showLabels:
        lines.append("Labels are 3D billboard text (session-only). Use 'Toggle Leica Point "
                     "Labels' to hide/rebuild them.")
    if labelError:
        lines.append("\nFirst label error:\n" + labelError)

    showCopyableText("\n".join(lines))


# Builds the Stitch Projects dialog (tolerance, labels, origin).  Which projects
# are included is decided by the parent-child map, not the dialog.
class StitchCommandCreatedHandler(adsk.core.CommandCreatedEventHandler):
    def __init__(self):
        super().__init__()
    def notify(self, args):
        try:
            cmd = adsk.core.Command.cast(args.command)
            inputs = cmd.commandInputs

            # Match tolerance: points within this distance are treated as the same
            # point -- it collapses accidental double captures within a project and
            # merges the shared anchor points across projects.  (Project alignment
            # itself comes from the parent-child map.)
            inputs.addValueInput(
                _STITCH_INPUT_TOLERANCE, 'Match Tolerance', 'cm',
                adsk.core.ValueInput.createByReal(_STITCH_DEFAULT_TOLERANCE_CM))

            inputs.addBoolValueInput(_STITCH_INPUT_SHOW_LABELS, 'Show Point Number Labels', True, '', True)

            inputs.addBoolValueInput(_STITCH_INPUT_NORMALIZE, 'Lowest Point At Origin (Z >= 0)', True, '', True)

            inputs.addTextBoxCommandInput(
                'stitch_info', '',
                'Pick a parent folder of project subfolders. Projects are aligned using '
                "parent-child-map.txt in that folder; folders not named in the map are "
                'ignored, and a map entry with no folder is reported.', 3, True)

            onExecute = StitchCommandExecuteHandler()
            cmd.execute.add(onExecute)
            _handlers.append(onExecute)
        except:
            if _ui:
                _ui.messageBox('Failed:\n{}'.format(traceback.format_exc()))


class StitchCommandExecuteHandler(adsk.core.CommandEventHandler):
    def __init__(self):
        super().__init__()
    def notify(self, args):
        try:
            design = adsk.fusion.Design.cast(_app.activeProduct)
            if design is None:
                _ui.messageBox('No active Fusion design.')
                return

            inputs = args.command.commandInputs
            tolCm = inputs.itemById(_STITCH_INPUT_TOLERANCE).value     # internal unit is cm
            showLabels = inputs.itemById(_STITCH_INPUT_SHOW_LABELS).value
            normalize = inputs.itemById(_STITCH_INPUT_NORMALIZE).value

            folderDialog = _ui.createFolderDialog()
            folderDialog.title = 'Select parent folder containing Leica project subfolders'
            if folderDialog.showDialog() != adsk.core.DialogResults.DialogOK:
                return

            stitchLeicaProjects(design, folderDialog.folder, tolCm, showLabels, normalize)
        except:
            if _ui:
                _ui.messageBox('Failed:\n{}'.format(traceback.format_exc()))


# Event handler for the execute event.
class MyCommandExecuteHandler(adsk.core.CommandEventHandler):
    def __init__(self):
        super().__init__()
    def notify(self, args):
        eventArgs = adsk.core.CommandEventArgs.cast(args)

        global _app, _ui, _selectedSketchName, _constructionPlane, _solidBodyToClone, _csvFilename

        design = _app.activeProduct
        rootComp = design.rootComponent

        try:

            # Create file dialog to prompt for CSV file
            fileDialog = _ui.createFileDialog()
            fileDialog.isMultiSelectEnabled = False
            fileDialog.title = "Select Points CSV File"
            fileDialog.filter = 'CSV files (*.csv);;All files (*.*)'
            fileDialog.filterIndex = 0
            dialogResult = fileDialog.showOpen()
            if dialogResult != adsk.core.DialogResults.DialogOK:
                _csvFilename = ''
                return

            # This is our filename
            _csvFilename = fileDialog.filename

            # Leica CSV exports have a header row (POINT,...,X,Y,Z) and need their
            # own parser plus point-number labels and metadata attributes.
            if leica.looksLikeLeicaFile(_csvFilename):
                importLeicaFile(design)
                return

            # Set styles of progress dialog.
            progressDialog = _ui.createProgressDialog()
            progressDialog.cancelButtonText = 'Cancel'
            progressDialog.isBackgroundTranslucent = False
            progressDialog.isCancelButtonShown = True
            
            # Show progress dialog
            progressDialog.show('Importing CSV', 'Loading... %v', 0, 1000, 1)

            lineCount = 0
            skippingBlanks = False # True when skipping a set of blank lines
            
            lines = []              # list of point lists
            points3D = []           # Current Point3D list
            CirclePoints3D = []     # Circle centre point list
            CircleDiameters = []    # Circle diameter list

            cmdCreatePipes = False
            argCreatePipesOuterRadius = 1
            argCreatePipesInnerRadius = 0.5     # > 0 means hollow 
            
            # Read the csv file line by line.
            file = open(_csvFilename)
            for line in file:
                
                line = line.strip()
                
                # Is this line empty?  Note, also check for the case where the line contains the separators but no values.
                # This can occur when some apps, such as Excel, exports empty rows.
                if line == '' or line == ',,' or line == ',':
                    skippingBlanks = True

                    # A blank line indicates a break in the point sequence and to start
                    # a new set of points.  For example, for creating multiple lines.
                    if len(points3D) > 0:
                        lines.append(points3D)
                        points3D = []

                elif line[0] == '#':
                    pass # Skip comment lines
                
                else:
                    skippingBlanks = False
                
                    # Get the values from the csv file.
                    pieces = line.split(',')

                    if len(pieces) == 0:
                        progressDialog.hide()
                        _ui.messageBox("Invalid line: {}".format(lineCount) + "\nCSV file: {}".format(_csvFilename))
                        return

                    # check for a specific command in first piece
                    if pieces[0] == 'spiral':

                        # Need to end previous set?
                        if len(points3D) > 0:
                            lines.append(points3D)
                            points3D = []

                        # spiral needs 5 arguments: numArms, numPointsPerArm, armsOffset, rateExpansion, zStep
                        if len(pieces) != 6:
                            progressDialog.hide()
                            _ui.messageBox("Invalid 'spiral' at line: {}".format(lineCount) + "\nCSV file: {}".format(_csvFilename))
                            return
                        
                        linesSpiral = patterns.generateSpiral(int(pieces[1]), int(pieces[2]), float(pieces[3]), float(pieces[3]), float(pieces[3]))
                        if linesSpiral == None:
                            progressDialog.hide()
                            _ui.messageBox("Invalid parameters for 'spiral' at line: {}".format(lineCount) + "\nCSV file: {}".format(_csvFilename))
                            return
                        
                        lines.extend( linesSpiral )

                    elif pieces[0] == 'spiralcube':

                        # Need to end previous set?
                        if len(points3D) > 0:
                            lines.append(points3D)
                            points3D = []

                        # spiral cube needs 3 arguments: pointCount, rotationInRadians, lengthGrow
                        if len(pieces) != 4:
                            progressDialog.hide()
                            _ui.messageBox("Invalid 'spiralcube' line: {}".format(lineCount) + "\nCSV file: {}".format(_csvFilename))
                            return
                        
                        linesSpiralCube = patterns.generateSpiralCube(int(pieces[1]), float(pieces[2]), float(pieces[3]))
                        if linesSpiralCube == None:
                            progressDialog.hide()
                            _ui.messageBox("Invalid parameters for 'spiralcube' at line: {}".format(lineCount) + "\nCSV file: {}".format(_csvFilename))
                            return
                        
                        lines.extend( linesSpiralCube )

                    # Command to create pipes for all of the lines/splines read
                    # REVIEW: HACK: This is a hack to allow creating pipes.
                    elif pieces[0] == 'pipes':

                        # Need to end previous set?
                        if len(points3D) > 0:
                            lines.append(points3D)
                            points3D = []

                        # pipe needs 1 or 2 arguments: outer radius, [inner radius]
                        if (len(pieces) < 2 or len(pieces) > 3):
                            progressDialog.hide()
                            _ui.messageBox("Invalid 'pipes' line: {}".format(lineCount) + "\nCSV file: {}".format(_csvFilename))
                            return

                        cmdCreatePipes = True
                        (outerValid, argCreatePipesOuterRadius) = convertValue(float(pieces[1]))

                        if (len(pieces) == 3):
                            (innerValid, argCreatePipesInnerRadius) = convertValue(float(pieces[2]))
                        else:
                            (innerValid, argCreatePipesInnerRadius) = (True, 0)
                        
                        if not outerValid or not innerValid:
                            progressDialog.hide()
                            _ui.messageBox("Invalid pipes radius value at line: {}".format(lineCount) + "\nCSV file: {}".format(_csvFilename))
                            return
                            
                    # Command to create circles
                    elif pieces[0] == 'circle':

                        # Need to end previous set?
                        if len(points3D) > 0:
                            lines.append(points3D)
                            points3D = []

                        # circle needs 3 or 4 arguments: center point [x, y, z] and radius
                        if (len(pieces) < 4 or len(pieces) > 5):
                            progressDialog.hide()
                            _ui.messageBox("Invalid 'circle' line: {}".format(lineCount) + "\nCSV file: {}".format(_csvFilename))
                            return

                        (xValid, x) = convertValue(float(pieces[1]))
                        (yValid, y) = convertValue(float(pieces[2]))

                        if (len(pieces) == 4):
                            (zValid, z) = (True, 0)
                            (radiusValid, radius) = convertValue(float(pieces[3]))
                        else:
                            (zValid, z) = convertValue(float(pieces[3]))
                            (radiusValid, radius) = convertValue(float(pieces[4]))
                        
                        if not xValid or not yValid or not zValid or not radiusValid:
                            progressDialog.hide()
                            _ui.messageBox("Invalid number at line: {}".format(lineCount) + "\nCSV file: {}".format(_csvFilename))
                            return
                        
                        CirclePoints3D.append(adsk.core.Point3D.create(x,y,z))
                        CircleDiameters.append(radius)
                        
                        if len(lines) == 0: #Workaround to add at least one point to lines for the script not to stop #TODO: Remove
                            points3D.append(adsk.core.Point3D.create(0,0,0))
                            lines.append(points3D)
                            points3D = []

                    else:
                    
                        if (len(pieces) < 2 or len(pieces) > 3):
                            progressDialog.hide()
                            _ui.messageBox("No 2d or 3d point at line: {}".format(lineCount) + "\nCSV file: {}".format(_csvFilename))
                            return

                        (xValid, x) = convertValue(float(pieces[0]))
                        (yValid, y) = convertValue(float(pieces[1]))

                        if (len(pieces) == 3):
                            (zValid, z) = convertValue(float(pieces[2]))
                        else:
                            (zValid, z) = (True, 0)

                        if not xValid or not yValid or not zValid:
                            progressDialog.hide()
                            _ui.messageBox("Invalid number at line: {}".format(lineCount) + "\nCSV file: {}".format(_csvFilename))
                            return
                        
                        # Save this point
                        points3D.append(adsk.core.Point3D.create(x,y,z))
                    
                lineCount = lineCount + 1

                # If progress dialog is cancelled, stop drawing.
                if progressDialog.wasCancelled:
                    break

                # Update progress value of progress dialog
                progressDialog.progressValue = lineCount % 100

            # end line loop.  Check if a set if points waiting to be added.
            if len(points3D) > 0:
                lines.append(points3D)
            
            # Hide the progress dialog at the end.
            progressDialog.hide()

            # Empty file then just exit
            if len(lines) == 0:
                _ui.messageBox("No points found in CSV file: {}".format(_csvFilename))
                return

            # Creating solid bodies?
            isSolidBodyStyle = (Sketch_Style(_style) == Sketch_Style.SKETCH_SOLID_BODY)
            if isSolidBodyStyle:

                totalPonts = totalPointsInLines(lines)

                # Show progress dialog
                progressDialog.show('Generating Bodies', 'Creating %v of %m (%p)', 0, totalPonts, 1)

                bodyToClone = adsk.fusion.BRepBody.cast(_solidBodyToClone)

                bodyToClonePos = None

                newComp = rootComp.occurrences.addNewComponent(adsk.core.Matrix3D.create())
                newComp.component.name = 'Import CSV Points'

                # Check to see if the body is in the root component or another one.
                #target = None
                if bodyToClone.assemblyContext:
                    # It's in another component.
                    target = bodyToClone.assemblyContext    # Occurrence

                    # Where is the body located?
                    bodyToClonePos = target.transform.translation
                else:
                    # It's in the root component.
                    target = rootComp                       # Component

                for iLine in range(len(lines)):

                    if (lines[iLine] == None or len(lines[iLine]) == 0):
                        continue

                    # For each point, create a copy of the prototype body
                    linePoints = lines[iLine]
                    for iPt in range(len(linePoints)):

                        pt = linePoints[iPt]

                        # If point is not at 0 then copy body and move to location
                        # Otherwise, keep the existing object so we don't
                        if (pt.x != 0 or pt.y != 0 or pt.z != 0):

                            # Create the copy.
                            newBody = bodyToClone.copyToComponent(newComp) #target)

                            # Move the mew body (note, relative move)
                            tx = adsk.core.Matrix3D.create()
                            tx.translation = adsk.core.Vector3D.create(pt.x, pt.y, pt.z)
                            bodyColl = adsk.core.ObjectCollection.create()
                            bodyColl.add(newBody)
                            moveInput = rootComp.features.moveFeatures.createInput(bodyColl, tx)
                            moveFeat = rootComp.features.moveFeatures.add(moveInput)

                        # If progress dialog is cancelled, stop drawing.
                        if progressDialog.wasCancelled:
                            break

                        # Update progress value of progress dialog
                        progressDialog.progressValue = iLine

                    if progressDialog.wasCancelled:
                        break

            else:   # Sketch based

                # Show progress dialog
                progressDialog.show('Generating Entities', 'Creating %v of %m (%p)', 0, len(lines), 1)

                theSketch = None

                if _selectedSketchName != '':
                    theSketch = rootComp.sketches.itemByName(_selectedSketchName)
                
                if theSketch == None:
                    # Which plane if no sketch?
                    # xYConstructionPlane, xZConstructionPlane, yZConstructionPlane
                    plane = rootComp.xYConstructionPlane
                    if _constructionPlane == _CONSTRUCTION_PLANE_XZ:
                        plane = rootComp.xZConstructionPlane
                    elif _constructionPlane == _CONSTRUCTION_PLANE_YZ:
                        plane = rootComp.yZConstructionPlane

                    theSketch = rootComp.sketches.add(plane)
                    theSketch.name = "CSV Points - " + theSketch.name

                theSketch.isComputeDeferred = True  # Help to speed up import
                wereProfilesShown = theSketch.areProfilesShown # REVIEW: Still testing if this improves performace
                theSketch.areProfilesShown = False

                new_sketch_lines = []

                # Add sketch entities
                if Sketch_Style(_style) == Sketch_Style.SKETCH_FITTED_SPLINES:

                    for iLine in range(len(lines)):

                        if (lines[iLine] == None or len(lines[iLine]) == 0):
                            continue

                        # Create an object collection for the line points.
                        linePoints = adsk.core.ObjectCollection.create()

                        # Add the points the spline will fit through.
                        for pt in lines[iLine]:
                            linePoints.add(pt)

                        # Create the spline.
                        theSketchLine = theSketch.sketchCurves.sketchFittedSplines.add(linePoints)
                        new_sketch_lines.append(theSketchLine)

                        # If progress dialog is cancelled, stop drawing.
                        if progressDialog.wasCancelled:
                            break

                        # Update progress value of progress dialog
                        progressDialog.progressValue = iLine

                else:
                    sketch_points = theSketch.sketchPoints
                    sketch_lines = theSketch.sketchCurves.sketchLines

                    for iLine in range(len(lines)):

                        if (lines[iLine] == None or len(lines[iLine]) == 0):
                            continue

                        theFirstSketchLine = None

                        linePoints = lines[iLine]
                        linePointsCount = len(linePoints)
                        for iPt in range(linePointsCount):

                            if Sketch_Style(_style) == Sketch_Style.SKETCH_POINTS:
                                sketch_points.add(linePoints[iPt])
                            
                            elif Sketch_Style(_style) == Sketch_Style.SKETCH_LINES:
                                if iPt == 1:
                                    theSketchLine = sketch_lines.addByTwoPoints(linePoints[iPt-1], linePoints[iPt])
                                    new_sketch_lines.append(theSketchLine)
                                    theFirstSketchLine = theSketchLine
                                if iPt > 1:
                                    # Use previous sketch line's end point to start next line.  Otherwise they won't
                                    # be connected lines.  We also need to check if this is the last line and if it
                                    # has the same endpoint location as the first line's start point.  If so then we
                                    # need to use the starting lines point as the endpoint of this line.
                                    lineEndPoint = None
                                    if linePoints[iPt].x == linePoints[0].x and linePoints[iPt].y == linePoints[0].y and linePoints[iPt].z == linePoints[0].z:
                                        lineEndPoint = theFirstSketchLine.startSketchPoint
                                    else:
                                        lineEndPoint = linePoints[iPt]

                                    theSketchLine = sketch_lines.addByTwoPoints(theSketchLine.endSketchPoint, lineEndPoint)
                                    # REVIEW: Only pass first line and then use "isChain" when creating feature.path
                                    #new_sketch_lines.append(theSketchLine)

                        # If progress dialog is cancelled, stop drawing.
                        if progressDialog.wasCancelled:
                            break

                        # Update progress value of progress dialog
                        progressDialog.progressValue = iLine
 
                # Draw circles
                if len(CirclePoints3D) > 0:
                    sketch_circles = theSketch.sketchCurves.sketchCircles
                    for iPt in range(len(CirclePoints3D)):
                        sketch_circles.addByCenterRadius(CirclePoints3D[iPt], CircleDiameters[iPt])

                # Done creating sketch entities
                theSketch.isComputeDeferred = False
                theSketch.areProfilesShown = wereProfilesShown

                # Request to create pipes and were any skecth lines added?
                if cmdCreatePipes and len(new_sketch_lines) > 0:
                    pipe.createPipesOnLines(_app, _ui, new_sketch_lines, argCreatePipesOuterRadius, argCreatePipesInnerRadius)

            # Hide the progress dialog at the end.
            progressDialog.hide()

        except:
            _ui.messageBox('Failed:\n{}'.format(traceback.format_exc()))


# Event handler that reacts to any changes the user makes to any of the command inputs.
class MyCommandInputChangedHandler(adsk.core.InputChangedEventHandler):
    def __init__(self):
        super().__init__()
    def notify(self, args):
        try:
            global _app, _ui, _unit, _style, _constructionPlane, _selectedSketchName, _solidBodyToClone, _showLabels, _normalizeOrigin
            global _constructionPlaneDropDownInput, _unitDropDownInput, _styleDropDownInput, _showLabelsBoolInput

            des = adsk.fusion.Design.cast(_app.activeProduct)

            eventArgs = adsk.core.InputChangedEventArgs.cast(args)
            inputs = eventArgs.inputs
            changedInput = eventArgs.input

            # Need to know these anytime something changes
            _style = getSelectedStyle()
            isSolidBodyStyle = (Sketch_Style(_style) == Sketch_Style.SKETCH_SOLID_BODY)

            _solidBodyToClone = getSelectedEntity()
            isSolidBodySelected = isSolidBodyStyle and (_solidBodyToClone != None)

            if changedInput.id == _SELECTION_INPUT_ID_SOLID_BODY:
                pass

            if changedInput.id == _SELECTION_INPUT_ID_SKETCH:
                _selectedSketchName = getSelectedSketchName()

            elif changedInput.id == _DROPDOWN_INPUT_ID_CONSTRUCTION_PLANE:
                _constructionPlane = _constructionPlaneDropDownInput.selectedItem.name
            
            elif changedInput.id == _DROPDOWN_INPUT_ID_UNIT:
                unitName = _unitDropDownInput.selectedItem.name
                for keyUnit, valUnit in UNIT_STRINGS.items():
                    if valUnit == unitName:
                        _unit = keyUnit
                        break
            
            elif changedInput.id == _DROPDOWN_INPUT_ID_STYLE:
                pass

            elif changedInput.id == _BOOL_INPUT_ID_SHOW_LABELS:
                _showLabels = _showLabelsBoolInput.value

            elif changedInput.id == _BOOL_INPUT_ID_NORMALIZE:
                _normalizeOrigin = adsk.core.BoolValueCommandInput.cast(changedInput).value

            # Update visiblity/enabled

            _solidBodySelectionInput.isVisible = isSolidBodyStyle
            if isSolidBodyStyle:
                _solidBodySelectionInput.setSelectionLimits(1, 1)
            else:
                _solidBodySelectionInput.setSelectionLimits(0)

            _sketchSelectionInput.isVisible = not isSolidBodyStyle

            _constructionPlaneDropDownInput.isVisible = not isSolidBodyStyle
            _constructionPlaneDropDownInput.isEnabled = (_selectedSketchName == '')

        except:
            _ui.messageBox('Failed:\n{}'.format(traceback.format_exc()))


# Event handler that reacts to when the command is destroyed. This terminates the script.            
class MyCommandDestroyHandler(adsk.core.CommandEventHandler):
    def __init__(self):
        super().__init__()
    def notify(self, args):
        try:
            # When the command is done, terminate the script
            # This will release all globals which will remove all event handlers
            #adsk.terminate()
            pass
        except:
            _ui.messageBox('Failed:\n{}'.format(traceback.format_exc()))


# Event handler that reacts when the command definitio is executed which
# results in the command being created and this event being fired.
class MyCommandCreatedHandler(adsk.core.CommandCreatedEventHandler):
    def __init__(self):
        super().__init__()
    def notify(self, args):
        try:
            global _app, _ui, _handlers, _unit, _csvFilename
            global _unitDropDownInput, _styleDropDownInput, _sketchSelectionInput, _constructionPlaneDropDownInput, _solidBodySelectionInput, _showLabelsBoolInput

            design = _app.activeProduct
            if not design:
                _ui.messageBox('No active Fusion design', 'No Design')
                return

            # Get the command that was created.
            cmd = adsk.core.Command.cast(args.command)

            # Connect to the command destroyed event.
            onDestroy = MyCommandDestroyHandler()
            cmd.destroy.add(onDestroy)
            _handlers.append(onDestroy)

            # Connect to the input changed event.           
            onInputChanged = MyCommandInputChangedHandler()
            cmd.inputChanged.add(onInputChanged)
            _handlers.append(onInputChanged)    

            # Default the units to Meter (Leica exports are in meters).
            _unit = 'meter'

            # Get the CommandInputs collection associated with the command.
            inputs = cmd.commandInputs

            # Create image input.
            #inputs.addImageCommandInput('image', 'Image', "resources/help.png")
            
            # Dropdown for unit used in CSV file
            _unitDropDownInput = inputs.addDropDownCommandInput(_DROPDOWN_INPUT_ID_UNIT, 'Units', adsk.core.DropDownStyles.TextListDropDownStyle)
            for keyUnit, valUnit in UNIT_STRINGS.items():
                _unitDropDownInput.listItems.add(valUnit, (_unit == keyUnit))

            isSolidBodyStyle = (Sketch_Style(_style) == Sketch_Style.SKETCH_SOLID_BODY)

            # Dropdown for the type of sketch entity to create
            _styleDropDownInput = inputs.addDropDownCommandInput(_DROPDOWN_INPUT_ID_STYLE, 'Style', adsk.core.DropDownStyles.TextListDropDownStyle)
            styleInputListItems = _styleDropDownInput.listItems
            styleInputListItems.add('Points', (Sketch_Style(_style) == Sketch_Style.SKETCH_POINTS))
            styleInputListItems.add('Lines', (Sketch_Style(_style) == Sketch_Style.SKETCH_LINES))
            styleInputListItems.add('Fitted Splines', (Sketch_Style(_style) == Sketch_Style.SKETCH_FITTED_SPLINES))
            styleInputListItems.add('Solid Body', isSolidBodyStyle)

            # Selection of body to clone for each point
            _solidBodySelectionInput = inputs.addSelectionInput(_SELECTION_INPUT_ID_SOLID_BODY, 'Body to Clone', 'Select a body to clone for each point')
            _solidBodySelectionInput.addSelectionFilter('Bodies')
            _solidBodySelectionInput.setSelectionLimits(1 if isSolidBodyStyle else 0, 1)    # HACK: OK btn still checks hidden control state
            _solidBodySelectionInput.isVisible = isSolidBodyStyle

            # Optional: Selection of sketch to add entities
            _sketchSelectionInput = inputs.addSelectionInput(_SELECTION_INPUT_ID_SKETCH, 'Sketch', 'Select a sketch or none to create a new one')
            _sketchSelectionInput.addSelectionFilter('Sketches')
            _sketchSelectionInput.setSelectionLimits(0, 1)
            _sketchSelectionInput.isVisible = not isSolidBodyStyle

            _constructionPlaneDropDownInput = inputs.addDropDownCommandInput(_DROPDOWN_INPUT_ID_CONSTRUCTION_PLANE, 'Construction Plane', adsk.core.DropDownStyles.TextListDropDownStyle)
            _constructionPlaneDropDownInput.listItems.add(_CONSTRUCTION_PLANE_XY, (_constructionPlane == _CONSTRUCTION_PLANE_XY))
            _constructionPlaneDropDownInput.listItems.add(_CONSTRUCTION_PLANE_XZ, (_constructionPlane == _CONSTRUCTION_PLANE_XZ))
            _constructionPlaneDropDownInput.listItems.add(_CONSTRUCTION_PLANE_YZ, (_constructionPlane == _CONSTRUCTION_PLANE_YZ))
            _constructionPlaneDropDownInput.isVisible = not isSolidBodyStyle

            # Show point-number labels (used when importing a Leica CSV)
            _showLabelsBoolInput = inputs.addBoolValueInput(_BOOL_INPUT_ID_SHOW_LABELS, 'Show Point Number Labels', True, '', _showLabels)

            # Move the lowest point to the origin so all Z >= 0 (Leica imports)
            inputs.addBoolValueInput(_BOOL_INPUT_ID_NORMALIZE, 'Lowest Point At Origin (Z >= 0)', True, '', _normalizeOrigin)

            # Setup event handlers
            onExecute = MyCommandExecuteHandler()
            cmd.execute.add(onExecute)
            _handlers.append(onExecute)

        except:
            _ui.messageBox('Failed:\n{}'.format(traceback.format_exc()))


def run(context):
    try:
        global _app, _ui, _handlers
        _app = adsk.core.Application.get()
        _ui = _app.userInterface

        # Start from a clean handler list each run.  Re-running the add-in without
        # a Stop would otherwise leave the previous run's event handlers attached
        # AND append new ones, so every command dialog would build its inputs
        # twice (and execute handlers fire twice).
        _handlers = []

        # Register the custom event used to show the copyable text dialog after a
        # command finishes.  Unregister any stale registration first.
        try:
            _app.unregisterCustomEvent(_SHOW_TEXT_EVENT_ID)
        except:
            pass
        showTextEvent = _app.registerCustomEvent(_SHOW_TEXT_EVENT_ID)
        onShowText = ShowTextEventHandler()
        showTextEvent.add(onShowText)
        _handlers.append(onShowText)

        # The standalone "Import Leica CSV" command has been retired -- Stitch
        # Leica Projects handles a single project too.  Remove any leftover button
        # and command definition from a previous version.
        _insertPanel = _ui.allToolbarPanels.itemById(_INSERT_PANEL_ID)
        oldImportBtn = _insertPanel.controls.itemById(_IMPORT_CSV_POINTS_CMD_ID)
        if oldImportBtn:
            oldImportBtn.deleteMe()
        oldImportDef = _ui.commandDefinitions.itemById(_IMPORT_CSV_POINTS_CMD_ID)
        if oldImportDef:
            oldImportDef.deleteMe()

        # Command to stitch multiple Leica project folders into one point cloud.
        # Delete any existing definition first so we attach exactly ONE
        # commandCreated handler (re-adding to a surviving definition is what
        # makes the dialog show everything twice).
        stitchCmdDef = _ui.commandDefinitions.itemById(_STITCH_CMD_ID)
        if stitchCmdDef:
            stitchCmdDef.deleteMe()
        stitchCmdDef = _ui.commandDefinitions.addButtonDefinition(_STITCH_CMD_ID, 'Stitch Leica Projects', 'Align several Leica project folders into one point cloud by auto-matching shared points (points are kept per project, not merged across projects).')
        onStitchCreated = StitchCommandCreatedHandler()
        stitchCmdDef.commandCreated.add(onStitchCreated)
        _handlers.append(onStitchCreated)

        # Command to show/hide the point-number labels (rebuilds them from saved
        # metadata if none currently exist, e.g. after reopening the file).
        toggleCmdDef = _ui.commandDefinitions.itemById(_TOGGLE_LABELS_CMD_ID)
        if toggleCmdDef:
            toggleCmdDef.deleteMe()
        toggleCmdDef = _ui.commandDefinitions.addButtonDefinition(_TOGGLE_LABELS_CMD_ID, 'Toggle Leica Point Labels', 'Show or hide the point-number labels for the whole document (the points stay). Rebuilds them per component from saved metadata if none exist.')
        onToggleCreated = ToggleLabelsCommandCreatedHandler()
        toggleCmdDef.commandCreated.add(onToggleCreated)
        _handlers.append(onToggleCreated)

        # Command to hide every sketch in the document (all components, internal and
        # externally linked).  One-shot action, not a toggle.
        hideSketchesCmdDef = _ui.commandDefinitions.itemById(_HIDE_SKETCHES_CMD_ID)
        if hideSketchesCmdDef:
            hideSketchesCmdDef.deleteMe()
        hideSketchesCmdDef = _ui.commandDefinitions.addButtonDefinition(_HIDE_SKETCHES_CMD_ID, 'Hide All Sketches', 'Turn off every sketch in the document, across all components (including externally linked ones).')
        onHideSketchesCreated = HideSketchesCommandCreatedHandler()
        hideSketchesCmdDef.commandCreated.add(onHideSketchesCreated)
        _handlers.append(onHideSketchesCreated)

        # Command to show every body in the document (all components, internal and
        # externally linked).  One-shot action, not a toggle.
        showBodiesCmdDef = _ui.commandDefinitions.itemById(_SHOW_BODIES_CMD_ID)
        if showBodiesCmdDef:
            showBodiesCmdDef.deleteMe()
        showBodiesCmdDef = _ui.commandDefinitions.addButtonDefinition(_SHOW_BODIES_CMD_ID, 'Show All Bodies', 'Turn on every body in the document, across all components (including externally linked ones).')
        onShowBodiesCreated = ShowBodiesCommandCreatedHandler()
        showBodiesCmdDef.commandCreated.add(onShowBodiesCreated)
        _handlers.append(onShowBodiesCreated)

        # Get the INSERT panel in the MODEL workspace.
        insertPanel = _ui.allToolbarPanels.itemById(_INSERT_PANEL_ID)

        # Add the stitch button to the panel.
        stitchBtnControl = insertPanel.controls.itemById(_STITCH_CMD_ID)
        if not stitchBtnControl:
            stitchBtnControl = insertPanel.controls.addCommand(stitchCmdDef)
            stitchBtnControl.isPromotedByDefault = False
            stitchBtnControl.isPromoted = False

        # Add the toggle button to the panel.
        toggleBtnControl = insertPanel.controls.itemById(_TOGGLE_LABELS_CMD_ID)
        if not toggleBtnControl:
            toggleBtnControl = insertPanel.controls.addCommand(toggleCmdDef)
            toggleBtnControl.isPromotedByDefault = False
            toggleBtnControl.isPromoted = False

        # Add the hide-all-sketches button to the panel.
        hideSketchesBtnControl = insertPanel.controls.itemById(_HIDE_SKETCHES_CMD_ID)
        if not hideSketchesBtnControl:
            hideSketchesBtnControl = insertPanel.controls.addCommand(hideSketchesCmdDef)
            hideSketchesBtnControl.isPromotedByDefault = False
            hideSketchesBtnControl.isPromoted = False

        # Add the show-all-bodies button to the panel.
        showBodiesBtnControl = insertPanel.controls.itemById(_SHOW_BODIES_CMD_ID)
        if not showBodiesBtnControl:
            showBodiesBtnControl = insertPanel.controls.addCommand(showBodiesCmdDef)
            showBodiesBtnControl.isPromotedByDefault = False
            showBodiesBtnControl.isPromoted = False

        if context['IsApplicationStartup'] is False:
            _ui.messageBox('The "Stitch Leica Projects" command has been\nadded to the INSERT panel dropdown.')
    except:
        if _ui:
            _ui.messageBox('Failed:\n{}'.format(traceback.format_exc()))


def stop(context):
    try:
        # Unregister the copyable-text custom event.
        try:
            _app.unregisterCustomEvent(_SHOW_TEXT_EVENT_ID)
        except:
            pass

        # Delete controls and associated command definitions created by this add-ins
        insertPanel = _ui.allToolbarPanels.itemById(_INSERT_PANEL_ID)

        btnControl = insertPanel.controls.itemById(_IMPORT_CSV_POINTS_CMD_ID)
        if btnControl:
            btnControl.deleteMe()

        cmdDef = _ui.commandDefinitions.itemById(_IMPORT_CSV_POINTS_CMD_ID)
        if cmdDef:
            cmdDef.deleteMe()

        # Remove the stitch button and command definition.
        stitchBtnControl = insertPanel.controls.itemById(_STITCH_CMD_ID)
        if stitchBtnControl:
            stitchBtnControl.deleteMe()

        stitchCmdDef = _ui.commandDefinitions.itemById(_STITCH_CMD_ID)
        if stitchCmdDef:
            stitchCmdDef.deleteMe()

        # Remove the toggle-labels button and command definition.
        toggleBtnControl = insertPanel.controls.itemById(_TOGGLE_LABELS_CMD_ID)
        if toggleBtnControl:
            toggleBtnControl.deleteMe()

        toggleCmdDef = _ui.commandDefinitions.itemById(_TOGGLE_LABELS_CMD_ID)
        if toggleCmdDef:
            toggleCmdDef.deleteMe()

        # Remove the hide-all-sketches button and command definition.
        hideSketchesBtnControl = insertPanel.controls.itemById(_HIDE_SKETCHES_CMD_ID)
        if hideSketchesBtnControl:
            hideSketchesBtnControl.deleteMe()

        hideSketchesCmdDef = _ui.commandDefinitions.itemById(_HIDE_SKETCHES_CMD_ID)
        if hideSketchesCmdDef:
            hideSketchesCmdDef.deleteMe()

        # Remove the show-all-bodies button and command definition.
        showBodiesBtnControl = insertPanel.controls.itemById(_SHOW_BODIES_CMD_ID)
        if showBodiesBtnControl:
            showBodiesBtnControl.deleteMe()

        showBodiesCmdDef = _ui.commandDefinitions.itemById(_SHOW_BODIES_CMD_ID)
        if showBodiesCmdDef:
            showBodiesCmdDef.deleteMe()

        # Also remove the copyable-text helper command definition.
        showTextCmdDef = _ui.commandDefinitions.itemById(_SHOW_TEXT_CMD_ID)
        if showTextCmdDef:
            showTextCmdDef.deleteMe()
    except:
        if _ui:
            _ui.messageBox('Failed:\n{}'.format(traceback.format_exc()))