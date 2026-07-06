#Author-Kevin MacDonald
#Description-Parse and import a Leica CSV export (POINT,...,X,Y,Z) into a Fusion sketch.

import adsk.core, adsk.fusion, csv, math, traceback

# Attribute group used to store per-point metadata on each sketch point.
ATTRIBUTE_GROUP = 'LeicaImport'

# Columns that must be present (case-insensitive) for a file to be treated as Leica.
_REQUIRED_COLS = {'POINT', 'X', 'Y', 'Z'}

# Leica coordinates are in meters.  Fusion's internal length unit is centimeters.
_METERS_TO_CM = 100.0


def _clean(value):
    """Strip whitespace and surrounding double-quotes from a CSV cell."""
    return value.strip().strip('"').strip()


def isLeicaHeader(fields):
    """Return True if the given row of cells looks like a Leica header row."""
    names = {_clean(f).upper() for f in fields}
    return _REQUIRED_COLS.issubset(names)


def looksLikeLeicaFile(filename):
    """Peek at the file and return True if the first non-empty row is a Leica header."""
    try:
        with open(filename, newline='') as f:
            for raw in csv.reader(f):
                if not raw or all(_clean(c) == '' for c in raw):
                    continue
                return isLeicaHeader(raw)
    except Exception:
        return False
    return False


def parseLeicaCSV(filename):
    """
    Parse a Leica CSV file.

    Returns a tuple (points, errorMessage).
      - On success: (list_of_point_dicts, None)
      - On failure: (None, "reason")

    Each point dict is:
      {
        'num':  <str point number, may be ''>,
        'x':    <float, cm>,  'y': <float, cm>,  'z': <float, cm>,
        'meta': { columnName: cleanedStringValue, ... }   # all original columns
        'line': <int 1-based source line for error reporting>
      }
    """
    points = []
    header = None

    try:
        with open(filename, newline='') as f:
            reader = csv.reader(f)
            for lineNum, raw in enumerate(reader, start=1):

                # Skip fully blank rows.
                if not raw or all(_clean(c) == '' for c in raw):
                    continue

                # First non-empty row must be the header.
                if header is None:
                    if not isLeicaHeader(raw):
                        return (None, "Could not find a Leica header row "
                                      "containing POINT, X, Y and Z columns.")
                    header = [_clean(c) for c in raw]
                    continue

                # Map this data row to the header columns.
                cells = [_clean(c) for c in raw]
                row = dict(zip(header, cells))

                try:
                    x = float(row['X']) * _METERS_TO_CM
                    y = float(row['Y']) * _METERS_TO_CM
                    z = float(row['Z']) * _METERS_TO_CM
                except (KeyError, ValueError):
                    return (None, "Invalid X/Y/Z value on line {}.".format(lineNum))

                points.append({
                    'num':  row.get('POINT', '').strip(),
                    'x':    x,
                    'y':    y,
                    'z':    z,
                    'meta': row,
                    'line': lineNum,
                })

    except Exception:
        return (None, "Failed to read file:\n{}".format(traceback.format_exc()))

    if header is None:
        return (None, "File is empty.")

    return (points, None)


def _cgClass(name):
    """
    Resolve a custom-graphics helper class by name.  Across Fusion versions some
    of these live in adsk.core and some in adsk.fusion, and capitalisation has
    varied (e.g. BillBoarding vs Billboarding), so check both modules and fall
    back to a case-insensitive match.
    """
    for mod in (adsk.core, adsk.fusion):
        cls = getattr(mod, name, None)
        if cls is not None:
            return cls

    lname = name.lower()
    for mod in (adsk.core, adsk.fusion):
        for attr in dir(mod):
            if attr.lower() == lname:
                return getattr(mod, attr)

    return None


def _cgCandidates(substr):
    """List attribute names in adsk.core/adsk.fusion containing substr (for diagnostics)."""
    out = []
    s = substr.lower()
    for label, mod in (('adsk.core', adsk.core), ('adsk.fusion', adsk.fusion)):
        for attr in dir(mod):
            if s in attr.lower():
                out.append(label + '.' + attr)
    return out


def _screen_style(stylesCls):
    """Resolve the 'always face the screen' billboard style enum value."""
    if stylesCls is None:
        return None
    for nm in ('ScreenBillBoardStyle', 'ScreenBillBoardingStyle'):
        v = getattr(stylesCls, nm, None)
        if v is not None:
            return v
    for nm in dir(stylesCls):
        if 'Screen' in nm:
            return getattr(stylesCls, nm)
    return None


def _set_first(obj, names, value):
    """Set the first attribute name that exists/accepts the value. Returns True on success."""
    for nm in names:
        try:
            setattr(obj, nm, value)
            return True
        except Exception:
            pass
    return False


def _autoLabelHeight(coords):
    """Pick a readable text height (cm) from the extent of a list of (x,y,z)."""
    if not coords:
        return 1.0

    xs = [c[0] for c in coords]
    ys = [c[1] for c in coords]
    zs = [c[2] for c in coords]
    diag = math.sqrt((max(xs) - min(xs)) ** 2 +
                     (max(ys) - min(ys)) ** 2 +
                     (max(zs) - min(zs)) ** 2)

    # ~0.5% of the bounding diagonal, with a sane floor for tiny / single-point
    # sets.  (Both were ~3x larger; reduced to roughly a third for less clutter.)
    return max(diag * 0.005, 0.34)


def createSketchEntities(sketch, points, progressDialog=None):
    """
    Create a sketch point for each parsed Leica point, storing that row's
    metadata as attributes on the point.

    If a progressDialog is supplied it is advanced once per point and checked for
    cancellation.  Pumping it each iteration also keeps Fusion's UI responsive.

    Returns (createdCount, cancelled).
    """
    sketchPoints = sketch.sketchPoints

    created = 0
    cancelled = False

    for i, p in enumerate(points):
        # Geometry: a 3D sketch point at the true (x, y, z) location.
        sp = sketchPoints.add(adsk.core.Point3D.create(p['x'], p['y'], p['z']))
        created += 1

        # Metadata: store every original column as an attribute on the point.
        for key, value in p['meta'].items():
            try:
                sp.attributes.add(ATTRIBUTE_GROUP, key, str(value))
            except Exception:
                pass  # Don't let one odd value abort the whole import.

        # Advance the progress bar (this also lets Fusion process UI/cancel events).
        if progressDialog is not None:
            progressDialog.progressValue = i + 1
            if progressDialog.wasCancelled:
                cancelled = True
                break

    return (created, cancelled)


# Distinct, readable label colours cycled per project when stitching.  Chosen to
# stay legible against Fusion's default background and to be easy to tell apart.
_PROJECT_PALETTE = [
    (255, 215,   0),   # gold
    ( 80, 200, 255),   # sky blue
    (120, 255, 120),   # green
    (255, 130,  80),   # orange
    (220, 120, 255),   # violet
    (255, 240, 120),   # pale yellow
    (120, 255, 220),   # teal
    (255, 110, 170),   # pink
]

def project_label_color(index):
    """Stable label colour for the project at position `index` (cycles)."""
    return _PROJECT_PALETTE[index % len(_PROJECT_PALETTE)]


def _drawLabels(component, items, labelHeight=None, color=(255, 215, 0), colors=None):
    """
    Draw billboard custom-graphics text labels.

    items: list of (text, x, y, z) tuples, with coordinates in `component` space.
    colors: optional list (one (r,g,b) per item) for per-point colouring; when
            omitted every label uses the single `color`.

    Custom graphics are session-only -- they are NOT saved with the document and
    disappear when it is reopened.

    Returns (labelCount, labelFailureCount, customGraphicsGroup, firstError).
    """
    if labelHeight is None:
        labelHeight = _autoLabelHeight([(x, y, z) for (_t, x, y, z) in items])

    cgGroup = component.customGraphicsGroups.add()

    # These helper classes may live in adsk.core or adsk.fusion and the exact
    # spelling has varied across versions -- resolve them once up front.
    billBoardCls = _cgClass('CustomGraphicsBillBoard') or _cgClass('CustomGraphicsBillBoarding')
    billBoardStyles = _cgClass('CustomGraphicsBillBoardStyles') or _cgClass('CustomGraphicsBillBoardingStyles')
    screenStyle = _screen_style(billBoardStyles)
    colorEffectCls = _cgClass('CustomGraphicsSolidColorEffect')

    count = 0
    failures = 0
    errors = []   # collect distinct sub-step errors for reporting

    for idx, (text, x, y, z) in enumerate(items):
        if text == '':
            continue

        # The text itself: if this fails, there is no label at all.
        try:
            anchor = adsk.core.Point3D.create(x, y, z)
            transform = adsk.core.Matrix3D.create()
            transform.translation = anchor.asVector()
            cgText = cgGroup.addText(text, 'Arial', labelHeight, transform)
            count += 1
        except Exception:
            failures += 1
            if ('addText: ' + traceback.format_exc()) not in errors:
                errors.append('addText: ' + traceback.format_exc())
            continue

        # Color is best-effort: a failure here must not discard the visible label.
        itemColor = colors[idx] if colors is not None else color
        try:
            cgText.color = colorEffectCls.create(
                adsk.core.Color.create(itemColor[0], itemColor[1], itemColor[2], 255))
        except Exception:
            e = 'color: ' + traceback.format_exc()
            if e not in errors:
                errors.append(e)

        # Billboarding (face the camera) is also best-effort.
        if billBoardCls is None:
            e = ('billBoarding: class not found. '
                 'Candidates containing "board": ' + (', '.join(_cgCandidates('board')) or '(none)'))
            if e not in errors:
                errors.append(e)
        else:
            try:
                billBoard = billBoardCls.create(anchor)
                if screenStyle is not None:
                    _set_first(billBoard, ['billBoardStyle', 'billBoardingStyle'], screenStyle)
                if not _set_first(cgText, ['billBoarding', 'billBoard'], billBoard):
                    raise RuntimeError('could not set billboard on text entity')
            except Exception:
                e = 'billBoarding: ' + traceback.format_exc()
                if e not in errors:
                    errors.append(e)

    firstError = '\n\n'.join(errors) if errors else None
    return (count, failures, cgGroup, firstError)


def createPointLabels(component, points, labelHeight=None, color=(255, 215, 0)):
    """
    Draw billboard point-number labels for freshly parsed Leica points.

    If a point carries a 'color' (r,g,b), it is used for that point's label (so a
    stitch can colour each project differently); otherwise `color` is used.

    Returns (labelCount, labelFailureCount, customGraphicsGroup, firstError).
    """
    items = [(p['num'], p['x'], p['y'], p['z']) for p in points]
    colors = [p['color'] for p in points] if any('color' in p for p in points) else None
    return _drawLabels(component, items, labelHeight, color, colors=colors)


def redrawSavedLabels(design, color=(255, 215, 0), component=None):
    """
    Rebuild billboard point-number labels from the metadata saved on the sketch
    points (attribute group ATTRIBUTE_GROUP).  Used to restore labels after a
    document has been reopened, since custom graphics are not saved.

    If `component` is given, only that component's points are used and the labels
    are drawn into it (so a single layer can be rebuilt); otherwise every point is
    used and the labels go into the root component.  World-space positions are
    used either way, so they line up.

    Returns (labelCount, labelFailureCount, customGraphicsGroup, firstError).
    """
    target = component if component is not None else design.rootComponent
    wantName = component.name if component is not None else None

    items = []
    for attr in design.findAttributes(ATTRIBUTE_GROUP, 'POINT'):
        try:
            sketchPoint = attr.parent
            if wantName is not None:
                # Keep only points that live in the requested component.
                if sketchPoint.parentSketch.parentComponent.name != wantName:
                    continue
            geo = sketchPoint.worldGeometry
            items.append((attr.value, geo.x, geo.y, geo.z))
        except Exception:
            pass  # Skip anything that isn't a live sketch point.

    if not items:
        return (0, 0, None, None)

    # Colour each label by its project, derived from the tag prefix of the label
    # (e.g. '56-03_12' -> '56-03'), so reopened stitched documents keep distinct
    # per-project colours.  Single (non-stitched) imports have one prefix and so
    # stay a single colour.
    tags = sorted(set(text.split('_', 1)[0] for (text, _x, _y, _z) in items))
    tagColor = {tag: project_label_color(i) for i, tag in enumerate(tags)}
    colors = [tagColor[text.split('_', 1)[0]] for (text, _x, _y, _z) in items]

    return _drawLabels(target, items, None, color, colors=colors)


def redrawAllSavedLabels(design, color=(255, 215, 0)):
    """
    Rebuild billboard point-number labels for the WHOLE document, drawing each
    component's labels back into that component (so their visibility stays
    controllable per component via the browser light-bulb).  Used by Toggle at
    the top level, so one click restores every project's labels after a reopen.

    Returns (labelCount, labelFailureCount, firstError).
    """
    # Distinct components that own saved points, keyed by name (which is also
    # how redrawSavedLabels selects a component's points, so the two stay in
    # step).
    comps = []
    seen = set()
    for attr in design.findAttributes(ATTRIBUTE_GROUP, 'POINT'):
        try:
            comp = attr.parent.parentSketch.parentComponent
        except Exception:
            continue
        if comp is None or comp.name in seen:
            continue
        seen.add(comp.name)
        comps.append(comp)

    total = 0
    failures = 0
    firstError = None
    for comp in comps:
        (c, f, _cg, err) = redrawSavedLabels(design, color=color, component=comp)
        total += c
        failures += f
        if err and not firstError:
            firstError = err
    return (total, failures, firstError)
