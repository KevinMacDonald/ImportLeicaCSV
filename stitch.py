#Author-Kevin MacDonald
#Description-Stitch multiple Leica CSV projects into one coordinate frame by
#auto-matching shared (overlap) points, then de-duplicate.
#
#Pure Python (no adsk, no numpy) so the registration math is unit-testable
#outside Fusion.  Points are plain dicts: {'num','x','y','z','meta'} with x,y,z
#in a consistent linear unit (the caller decides; cm when fed from leica.py).

import math
import os
import re


# ----------------------------------------------------------------------------
# Small vector / matrix helpers (3x3 rotation as list of 3 lists; vec as tuple)
# ----------------------------------------------------------------------------

def _sub(a, b):
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])

def _dist(a, b):
    return math.sqrt((a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2 + (a[2] - b[2]) ** 2)

def _centroid(pts):
    n = len(pts)
    sx = sum(p[0] for p in pts)
    sy = sum(p[1] for p in pts)
    sz = sum(p[2] for p in pts)
    return (sx / n, sy / n, sz / n)

def _matvec(R, v):
    return (R[0][0] * v[0] + R[0][1] * v[1] + R[0][2] * v[2],
            R[1][0] * v[0] + R[1][1] * v[1] + R[1][2] * v[2],
            R[2][0] * v[0] + R[2][1] * v[1] + R[2][2] * v[2])

def apply_transform(R, t, p):
    """Apply rotation R then translation t to a point (x,y,z)."""
    rv = _matvec(R, p)
    return (rv[0] + t[0], rv[1] + t[1], rv[2] + t[2])

def _sym3x3_eigenvalues(a, d, f, b, c, e):
    """
    Eigenvalues of the symmetric 3x3 [[a,b,c],[b,d,e],[c,e,f]] via the standard
    closed-form (trigonometric) solution -- pure Python, no numpy.  Returned
    unsorted.
    """
    p1 = b * b + c * c + e * e
    if p1 == 0.0:                       # already diagonal
        return [a, d, f]
    q = (a + d + f) / 3.0
    p2 = (a - q) ** 2 + (d - q) ** 2 + (f - q) ** 2 + 2 * p1
    p = math.sqrt(p2 / 6.0)
    # B = (1/p)(A - qI); det(B) feeds the angle.
    ba, bd, bf = (a - q) / p, (d - q) / p, (f - q) / p
    bb, bc, be = b / p, c / p, e / p
    detB = (ba * (bd * bf - be * be)
            - bb * (bb * bf - be * bc)
            + bc * (bb * be - bd * bc))
    r = max(-1.0, min(1.0, detB / 2.0))
    phi = math.acos(r) / 3.0
    eig1 = q + 2 * p * math.cos(phi)
    eig3 = q + 2 * p * math.cos(phi + 2 * math.pi / 3)
    eig2 = 3 * q - eig1 - eig3          # trace = sum of eigenvalues
    return [eig1, eig2, eig3]


def principal_extents(pts):
    """
    RMS spread of `pts` along their three principal axes, descending
    (s1 >= s2 >= s3), in the same linear unit as the points.

    s2 near 0  => the points are (nearly) collinear  -- a line of control.
    s3 near 0  => the points are (nearly) coplanar    -- a single face/plane.

    A rigid alignment cannot pin down rotation about a line of control points,
    so a large s2 (well out-of-line spread) is what makes a match well posed.
    """
    n = len(pts)
    if n < 2:
        return (0.0, 0.0, 0.0)
    cx, cy, cz = _centroid(pts)
    cxx = cxy = cxz = cyy = cyz = czz = 0.0
    for p in pts:
        dx, dy, dz = p[0] - cx, p[1] - cy, p[2] - cz
        cxx += dx * dx; cxy += dx * dy; cxz += dx * dz
        cyy += dy * dy; cyz += dy * dz; czz += dz * dz
    cxx /= n; cxy /= n; cxz /= n; cyy /= n; cyz /= n; czz /= n
    evals = _sym3x3_eigenvalues(cxx, cyy, czz, cxy, cxz, cyz)
    evals = sorted((e if e > 0.0 else 0.0 for e in evals), reverse=True)
    return (math.sqrt(evals[0]), math.sqrt(evals[1]), math.sqrt(evals[2]))


def is_collinear_set(pts, tol):
    """
    True if `pts` collapse to a line: the out-of-line RMS spread (s2) is below
    `tol` (so the control is, to within measurement noise, a single line and the
    rotation about it is unconstrained).  Works for any number of points.
    """
    if len(pts) < 3:
        return True
    _s1, s2, _s3 = principal_extents(pts)
    return s2 < tol


def compose(R1, t1, R2, t2):
    """Compose two transforms: result(p) = T1(T2(p))."""
    R = [[sum(R1[i][k] * R2[k][j] for k in range(3)) for j in range(3)] for i in range(3)]
    t = (
        R1[0][0] * t2[0] + R1[0][1] * t2[1] + R1[0][2] * t2[2] + t1[0],
        R1[1][0] * t2[0] + R1[1][1] * t2[1] + R1[1][2] * t2[2] + t1[1],
        R1[2][0] * t2[0] + R1[2][1] * t2[1] + R1[2][2] * t2[2] + t1[2],
    )
    return (R, t)


# ----------------------------------------------------------------------------
# Horn's absolute-orientation method: best rigid rotation mapping src -> dst.
# ----------------------------------------------------------------------------

def _quat_to_R(q):
    w, x, y, z = q
    n = math.sqrt(w * w + x * x + y * y + z * z)
    if n == 0:
        return [[1, 0, 0], [0, 1, 0], [0, 0, 1]]
    w, x, y, z = w / n, x / n, y / n, z / n
    return [
        [1 - 2 * (y * y + z * z), 2 * (x * y - z * w),     2 * (x * z + y * w)],
        [2 * (x * y + z * w),     1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
        [2 * (x * z - y * w),     2 * (y * z + x * w),     1 - 2 * (x * x + y * y)],
    ]

def _dominant_eigenvector_4x4(N):
    """Largest-eigenvalue eigenvector of a symmetric 4x4 via shifted power iteration."""
    # Shift so all eigenvalues are positive => dominant magnitude == most positive.
    shift = 1.0 + max(sum(abs(N[i][j]) for j in range(4)) for i in range(4))
    M = [[N[i][j] + (shift if i == j else 0.0) for j in range(4)] for i in range(4)]

    v = [1.0, 0.4, 0.2, 0.1]
    for _ in range(300):
        w = [sum(M[i][j] * v[j] for j in range(4)) for i in range(4)]
        norm = math.sqrt(sum(c * c for c in w))
        if norm == 0:
            break
        w = [c / norm for c in w]
        if sum(abs(w[i] - v[i]) for i in range(4)) < 1e-12:
            v = w
            break
        v = w
    return v  # (w, x, y, z)

def _horn_rotation(src_c, dst_c):
    """Rotation (3x3) best mapping centered src points onto centered dst points."""
    Sxx = Sxy = Sxz = Syx = Syy = Syz = Szx = Szy = Szz = 0.0
    for s, d in zip(src_c, dst_c):
        Sxx += s[0] * d[0]; Sxy += s[0] * d[1]; Sxz += s[0] * d[2]
        Syx += s[1] * d[0]; Syy += s[1] * d[1]; Syz += s[1] * d[2]
        Szx += s[2] * d[0]; Szy += s[2] * d[1]; Szz += s[2] * d[2]

    N = [
        [Sxx + Syy + Szz, Syz - Szy,        Szx - Sxz,        Sxy - Syx],
        [Syz - Szy,       Sxx - Syy - Szz,  Sxy + Syx,        Szx + Sxz],
        [Szx - Sxz,       Sxy + Syx,       -Sxx + Syy - Szz,  Syz + Szy],
        [Sxy - Syx,       Szx + Sxz,        Syz + Szy,       -Sxx - Syy + Szz],
    ]
    q = _dominant_eigenvector_4x4(N)
    return _quat_to_R(q)

def rigid_transform(src, dst):
    """
    Best rigid transform (R, t) with dst[i] ~= R*src[i] + t, for corresponding
    point lists src and dst (each a list of (x,y,z), same length >= 3).
    """
    cs = _centroid(src)
    cd = _centroid(dst)
    src_c = [_sub(p, cs) for p in src]
    dst_c = [_sub(p, cd) for p in dst]
    R = _horn_rotation(src_c, dst_c)
    Rcs = _matvec(R, cs)
    t = (cd[0] - Rcs[0], cd[1] - Rcs[1], cd[2] - Rcs[2])
    return (R, t)

def rmsd(src, dst, R, t):
    """Root-mean-square alignment error of corresponding points under (R,t)."""
    if not src:
        return 0.0
    total = 0.0
    for s, d in zip(src, dst):
        total += _dist(apply_transform(R, t, s), d) ** 2
    return math.sqrt(total / len(src))


# ----------------------------------------------------------------------------
# Inlier counting and correspondence-based registration (RANSAC-like).
# ----------------------------------------------------------------------------

def _count_inliers(B, A, R, t, tol):
    """Map B by (R,t) and greedily match to nearest unused A point within tol."""
    usedA = set()
    matches = []   # (bIndex, aIndex)
    for bi, b in enumerate(B):
        tb = apply_transform(R, t, b)
        bestA = -1
        bestD = tol
        for ai, a in enumerate(A):
            if ai in usedA:
                continue
            d = _dist(tb, a)
            if d <= bestD:
                bestD = d
                bestA = ai
        if bestA >= 0:
            usedA.add(bestA)
            matches.append((bi, bestA))
    return matches

_COND_FULL = 0.15   # s2/s1 at/above which a control set counts as fully
                    # conditioned (no penalty).  Real face-on captures sit at
                    # ~0.36-0.47, so genuine matches are never demoted.

def _match_quality(matches, A, tol):
    """
    Conditioning-weighted quality of a set of correspondences.

    Returns (eff, conditioned):
      eff         - inlier count scaled DOWN as the matched control points
                    collapse toward a line (out-of-line spread s2 -> 0).  This
                    lets a smaller, well-spread set outrank a larger but
                    near-collinear one -- the out-of-plane points that actually
                    pin down the rotation win.
      conditioned - True once the set is comfortably out-of-line
                    (s2/s1 >= _COND_FULL).  Only such matches may trip the early
                    exit, so the search keeps hunting for out-of-line points
                    instead of settling on a degenerate line of control.

    Coplanar sets (small s3) are NOT penalised: a single captured face is planar
    yet perfectly well posed for alignment.  Only collinearity is degenerate.
    """
    count = len(matches)
    if count < 3:
        return (float(count), False)
    pts = [A[ai] for (_bi, ai) in matches]
    s1, s2, _s3 = principal_extents(pts)
    if s1 <= 0.0 or s2 < tol:           # collinear within measurement noise
        return (0.0, False)
    penalty = min(1.0, (s2 / s1) / _COND_FULL)
    return (count * penalty, penalty >= 1.0)


def register(ptsB, ptsA, tol, min_overlap=3, good_enough=6, max_hypotheses=200000,
             max_tilt_deg=None, min_baseline=None, min_triple_sep=None):
    """
    Find the rigid transform mapping project B's points into project A's frame
    by auto-matching shared points (no labels).  Returns a dict:
       {'R','t','inliers','matches','rmsd'}  or None if no acceptable alignment.

    matches: list of (bIndex, aIndex) corresponding points.

    Stops early once an alignment with >= good_enough inliers is found (true
    neighbours are found quickly); non-neighbours fall through cheaply because
    few distance-consistent triples exist by coincidence.

    min_baseline:    if set, a hypothesis is only seeded from a point PAIR at
                     least this far apart (cm).
    min_triple_sep:  if set, NO two of the three points used to define a
                     hypothesis may be closer than this (the full "triple"
                     filter -- it also implies the seeding pair).  Use when the
                     caller guarantees shared anchors are well separated; it
                     prunes harder and forces well-spread (better-conditioned)
                     triples, but will drop overlaps whose only shared points are
                     clustered.
    """
    A = [(p['x'], p['y'], p['z']) for p in ptsA]
    B = [(p['x'], p['y'], p['z']) for p in ptsB]
    nA, nB = len(A), len(B)
    if nA < 3 or nB < 3:
        return None

    # Precompute A pairwise distances and bucket A pairs by distance for pruning.
    Ad = [[_dist(A[i], A[j]) for j in range(nA)] for i in range(nA)]
    buckets = {}
    for i in range(nA):
        for j in range(nA):
            if i == j:
                continue
            key = int(Ad[i][j] / tol)
            buckets.setdefault(key, []).append((i, j))

    def a_pairs_near(d):
        key = int(d / tol)
        out = []
        for k in (key - 1, key, key + 1):
            out.extend(buckets.get(k, ()))
        return out

    best = None
    best_eff = float(min_overlap) - 1.0   # conditioning-weighted inlier score
    best_count = 0
    best_conditioned = False
    hypotheses = 0

    def _stop():
        # Stop on the hypothesis budget, or once we hold a WELL-CONDITIONED match
        # with enough inliers.  A near-collinear match never trips the early exit,
        # so the search keeps hunting for out-of-line points (e.g. a second face)
        # that constrain the rotation the line of control cannot.
        return hypotheses >= max_hypotheses or (best_conditioned and best_count >= good_enough)

    # The seeding pair must clear both gates (min_triple_sep implies the pair).
    seed_min = max(x for x in (min_baseline, min_triple_sep, 0.0) if x is not None)

    for k in range(nB):
        for l in range(k + 1, nB):
            dB = _dist(B[k], B[l])
            # Only seed a hypothesis from a well-separated pair.  When the caller
            # guarantees anchor points sit at least this far apart, a closer pair
            # can't be two distinct anchors -- skipping it prunes the dense
            # rapid-fire shots that otherwise explode the search and gives a
            # better-conditioned baseline.  Inlier counting still matches every
            # point, so nearby true points are never lost.
            if dB < seed_min:
                continue
            for (i, j) in a_pairs_near(dB):
                if abs(Ad[i][j] - dB) > tol:
                    continue
                # Need a third correspondence to fix the rotation.
                for m in range(nB):
                    if m == k or m == l:
                        continue
                    dkm = _dist(B[k], B[m])
                    dlm = _dist(B[l], B[m])
                    # Full "triple" filter: the third point must also be well
                    # separated from both seed points, so all three are spread.
                    if min_triple_sep is not None and (dkm < min_triple_sep or dlm < min_triple_sep):
                        continue
                    for n in range(nA):
                        if n == i or n == j:
                            continue
                        if abs(Ad[i][n] - dkm) > tol or abs(Ad[j][n] - dlm) > tol:
                            continue
                        R, t = rigid_transform([B[k], B[l], B[m]], [A[i], A[j], A[n]])
                        hypotheses += 1
                        # Leveled captures share the vertical, so a correct match
                        # barely tips Z.  Reject hypotheses that tilt it too far.
                        if max_tilt_deg is not None and vertical_tilt_deg(R) > max_tilt_deg:
                            if _stop():
                                break
                            continue
                        matches = _count_inliers(B, A, R, t, tol)
                        eff, conditioned = _match_quality(matches, A, tol)
                        if eff > best_eff:
                            best_eff = eff
                            best_count = len(matches)
                            best_conditioned = conditioned
                            best = (R, t, matches)
                        if _stop():
                            break
                    if _stop():
                        break
                if _stop():
                    break
            if _stop():
                break
        if _stop():
            break

    if best is None:
        return None

    R, t, matches = best
    # Refit using ALL inlier correspondences for a least-squares transform.
    if len(matches) >= 3:
        srcM = [B[bi] for (bi, ai) in matches]
        dstM = [A[ai] for (bi, ai) in matches]
        R, t = rigid_transform(srcM, dstM)
        matches = _count_inliers(B, A, R, t, tol)
        srcM = [B[bi] for (bi, ai) in matches]
        dstM = [A[ai] for (bi, ai) in matches]
        err = rmsd(srcM, dstM, R, t)
    else:
        err = 0.0

    # Final guard: the refit must still respect the shared-vertical constraint.
    if max_tilt_deg is not None and vertical_tilt_deg(R) > max_tilt_deg:
        return None

    return {'R': R, 't': t, 'inliers': len(matches), 'matches': matches, 'rmsd': err}


def _yaw_matrix(theta):
    c, s = math.cos(theta), math.sin(theta)
    return [[c, -s, 0.0], [s, c, 0.0], [0.0, 0.0, 1.0]]

def register_yaw2(ptsB, ptsA, tol):
    """
    Last-resort registration from only TWO shared points, assuming both frames
    share the vertical (Z) axis (gravity-leveled captures) so the rotation is a
    pure yaw about Z.

    This is AMBIGUOUS by nature -- with two points there is no third measurement
    to verify against, so a coincidental pair can match.  Candidates are gated on
    matching 3D distance, matching vertical separation (preserved under yaw), and
    a non-vertical baseline (so the yaw angle is well-defined).  Use only as a
    fallback and flag the result as a warning.

    Returns {'R','t','inliers','matches','rmsd'} (inliers >= 2) or None.
    """
    A = [(p['x'], p['y'], p['z']) for p in ptsA]
    B = [(p['x'], p['y'], p['z']) for p in ptsB]
    nA, nB = len(A), len(B)
    if nA < 2 or nB < 2:
        return None

    best = None
    bestInliers = 1
    for k in range(nB):
        for l in range(k + 1, nB):
            dB = _dist(B[k], B[l])
            dzB = B[l][2] - B[k][2]
            hbx, hby = B[l][0] - B[k][0], B[l][1] - B[k][1]
            hdB = math.hypot(hbx, hby)
            if hdB < tol:                 # near-vertical baseline -> yaw undefined
                continue
            angB = math.atan2(hby, hbx)
            for i in range(nA):
                for j in range(nA):
                    if i == j:
                        continue
                    if abs(_dist(A[i], A[j]) - dB) > tol:
                        continue
                    if abs((A[j][2] - A[i][2]) - dzB) > tol:   # vertical must match
                        continue
                    theta = math.atan2(A[j][1] - A[i][1], A[j][0] - A[i][0]) - angB
                    R = _yaw_matrix(theta)
                    RBk = _matvec(R, B[k])
                    t = (A[i][0] - RBk[0], A[i][1] - RBk[1], A[i][2] - RBk[2])
                    matches = _count_inliers(B, A, R, t, tol)
                    if len(matches) >= 2:
                        srcM = [B[b] for (b, a) in matches]
                        dstM = [A[a] for (b, a) in matches]
                        err = rmsd(srcM, dstM, R, t)
                        if (len(matches) > bestInliers or
                                (best is not None and len(matches) == bestInliers and err < best['rmsd'])):
                            bestInliers = len(matches)
                            best = {'R': R, 't': t, 'inliers': len(matches),
                                    'matches': matches, 'rmsd': err}
    return best


# ----------------------------------------------------------------------------
# Multi-project stitching: adjacency graph -> global frame -> de-dupe.
# ----------------------------------------------------------------------------

_IDENTITY = ([[1, 0, 0], [0, 1, 0], [0, 0, 1]], (0.0, 0.0, 0.0))

def vertical_tilt_deg(R):
    """
    Angle (degrees) by which rotation R tips the vertical (Z) axis.  For captures
    that were all gravity-leveled, the inter-project rotation is a pure heading
    (yaw) about Z, so this should be ~0 for a correct match.
    """
    c = max(-1.0, min(1.0, R[2][2]))   # R applied to (0,0,1), dotted with (0,0,1)
    return math.degrees(math.acos(c))


def node_degrees(n, edges):
    """Number of overlap edges touching each project."""
    deg = [0] * n
    for (i, j) in edges:
        deg[i] += 1
        deg[j] += 1
    return deg

def connected_components(n, edges):
    """Group projects into connected components (union-find over overlap edges)."""
    parent = list(range(n))

    def find(a):
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    for (i, j) in edges:
        ra, rb = find(i), find(j)
        if ra != rb:
            parent[ra] = rb

    comps = {}
    for i in range(n):
        comps.setdefault(find(i), []).append(i)
    return list(comps.values())

def build_adjacency(projects, tol, min_overlap=3, rmsd_gate=None, max_tilt_deg=5.0,
                    min_baseline=None, min_triple_sep=None, anchor_count=None):
    """
    For every pair of projects, register them and record the overlap.
    Returns edges: dict (i,j)->{'inliers','R','t','rmsd'} mapping j into i's frame.

    A 3D rigid transform needs >= 3 non-collinear correspondences.  We always look
    for more (4+ is preferred automatically by the max-overlap spanning tree), but
    settle for 3 -- provided the minimal match is well-conditioned: the 3 points
    must be non-collinear AND align tightly (low residual), so a coincidental
    3-point match can't be accepted.

    anchor_count: if set, only the FIRST N points of each project are considered
    as match candidates.  When the operator deliberately captures the shared
    anchor points first (and consistently), this removes the dense, ambiguous
    body of scan points from matching entirely -- far fewer coincidental matches,
    and much faster.  The transform is still applied to every point downstream.
    Slicing preserves indices, so matches still index the full point lists.
    """
    if rmsd_gate is None:
        rmsd_gate = tol * 0.6
    edges = {}
    n = len(projects)
    for i in range(n):
        for j in range(i + 1, n):
            ptsB = projects[j]['points']
            ptsA = projects[i]['points']
            if anchor_count:
                ptsB = ptsB[:anchor_count]
                ptsA = ptsA[:anchor_count]
            res = register(ptsB, ptsA, tol, min_overlap,
                           max_tilt_deg=max_tilt_deg, min_baseline=min_baseline,
                           min_triple_sep=min_triple_sep)
            if not res or res['inliers'] < min_overlap:
                continue

            # Reject a near-collinear control set at ANY size: rotation about the
            # line the points fall on is unconstrained, so the fit is ill-posed no
            # matter how many points sit on that line.
            ai = [projects[i]['points'][a] for (b, a) in res['matches']]
            pa = [(p['x'], p['y'], p['z']) for p in ai]
            if is_collinear_set(pa, tol):
                continue

            # Extra safety for a minimal (exactly 3-point) match: it must also
            # align tightly, so a coincidental 3-point hit can't slip through.
            if res['inliers'] == 3:
                if res['rmsd'] > rmsd_gate:
                    continue

            edges[(i, j)] = {'inliers': res['inliers'], 'R': res['R'],
                             't': res['t'], 'rmsd': res['rmsd']}
    return edges

def _global_transforms(n, edges, root=0):
    """
    Build a max-overlap spanning tree from edges and compose transforms that map
    each project into the root frame.  Returns (transforms, used_edges, connected).
    transforms[i] = (R,t) mapping project i -> root frame, or None if unreachable.
    """
    # Adjacency with both directions; carry inliers plus the fit quality used to
    # break ties.  Tilt and rmsd are direction-independent (tilt(R) == tilt(R^T)).
    adj = {i: [] for i in range(n)}
    for (i, j), e in edges.items():
        tilt = vertical_tilt_deg(e['R'])
        adj[i].append((j, e['inliers'], tilt, e['rmsd'], e['R'], e['t'], False))  # j in i frame
        adj[j].append((i, e['inliers'], tilt, e['rmsd'], e['R'], e['t'], True))   # need inverse

    transforms = [None] * n
    transforms[root] = _IDENTITY
    used_edges = []
    # Greedy Prim-like growth.  Among edges to a new node, prefer the strongest
    # overlap (most inliers), then break ties by the LOWEST tilt and then lowest
    # rmsd.  Leveled captures share the vertical, so a genuine inter-project
    # transform is a near-pure yaw (tilt ~ 0); a coincidental match that ties on
    # inlier count is betrayed by its larger tilt.  Selecting on
    # (inliers, -tilt, -rmsd, node) is also fully DETERMINISTIC, so the stitch no
    # longer depends on dict/set iteration order -- which differs across Python
    # builds and could otherwise flip a project's heading between runs/machines.
    visited = {root}
    while len(visited) < n:
        bestEdge = None  # (weight, fromNode, toNode, R, t, inverse)
        bestKey = None
        for u in sorted(visited):
            for (v, w, tilt, erms, R, t, inverse) in adj[u]:
                if v in visited:
                    continue
                key = (w, -tilt, -erms, -v)   # maximize: inliers, low tilt, low rmsd
                if bestKey is None or key > bestKey:
                    bestKey = key
                    bestEdge = (w, u, v, R, t, inverse)
        if bestEdge is None:
            break  # disconnected remainder
        w, u, v, R, t, inverse = bestEdge
        if inverse:
            # Edge stored as v-in-u? Actually here R,t map (the i<j child) into parent.
            # adj entry with inverse=True means stored transform maps u into v's frame,
            # so to map v into u's frame we invert it.
            Rt = [[R[c][r] for c in range(3)] for r in range(3)]   # R^T
            tt = (-(Rt[0][0] * t[0] + Rt[0][1] * t[1] + Rt[0][2] * t[2]),
                  -(Rt[1][0] * t[0] + Rt[1][1] * t[1] + Rt[1][2] * t[2]),
                  -(Rt[2][0] * t[0] + Rt[2][1] * t[1] + Rt[2][2] * t[2]))
            Rmap, tmap = Rt, tt
        else:
            Rmap, tmap = R, t
        # transforms[v] = transforms[u] ∘ (v -> u)
        Ru, tu = transforms[u]
        transforms[v] = compose(Ru, tu, Rmap, tmap)
        used_edges.append((u, v, w))
        visited.add(v)

    connected = len(visited) == n
    return transforms, used_edges, connected

def dedup_within_project(points, tol):
    """
    Collapse points within tol of an EARLIER point in the SAME project -- i.e.
    accidental duplicate shots of one spot.  (The operator never intentionally
    captures two points closer than the match tolerance, so anything that close is
    a duplicate.)  Removing them before matching stops a duplicate from being
    counted as a second distinct shared point, which could otherwise make a
    degenerate 2-point overlap look like a valid 3-point one.

    Returns (kept, removed): kept preserves order; removed is a list of
    (kept_point, dropped_point) pairs for the report.
    """
    kept = []
    removed = []
    for p in points:
        pt = (p['x'], p['y'], p['z'])
        dup_of = None
        for kp in kept:
            if _dist(pt, (kp['x'], kp['y'], kp['z'])) <= tol:
                dup_of = kp
                break
        if dup_of is None:
            kept.append(p)
        else:
            removed.append((dup_of, p))
    return kept, removed


def stitch_projects(projects, tol, min_overlap=3, root=None, allow_two_point=True, max_tilt_deg=5.0,
                    min_baseline=None, min_triple_sep=None, anchor_count=None):
    """
    Stitch all projects into one frame.

    projects: list of {'name', 'points':[{'num','x','y','z','meta'}...]}
    root: index of the reference project, or None to auto-pick the most-connected
          project in the largest component.

    Returns dict with:
       'root'         : chosen root index
       'transforms'   : per-project (R,t) into root frame (or None if unreachable)
       'edges'        : all overlap edges
       'used_edges'   : spanning-tree edges actually used
       'components'   : connected components (lists of project indices)
       'unmatched'    : project indices not linked into the root frame
       'connected'    : bool, were all projects linked
       'global_points': every linked point transformed into the root frame, each:
                        {'num','x','y','z','meta','project','pindex'}
    """
    n = len(projects)

    # Pre-pass: collapse accidental duplicate shots within each project, so a
    # duplicate can't be matched as a second distinct shared point.  Everything
    # downstream (matching, transforms, output) uses the cleaned points.
    within_dups = []
    cleaned = []
    for proj in projects:
        kept, removed = dedup_within_project(proj['points'], tol)
        cp = dict(proj)
        cp['points'] = kept
        cleaned.append(cp)
        within_dups.append(removed)
    projects = cleaned

    edges = build_adjacency(projects, tol, min_overlap, max_tilt_deg=max_tilt_deg,
                            min_baseline=min_baseline, min_triple_sep=min_triple_sep,
                            anchor_count=anchor_count)

    if root is None:
        comps = connected_components(n, edges)
        largest = max(comps, key=len) if comps else [0]
        deg = node_degrees(n, edges)
        root = max(largest, key=lambda i: deg[i])

    transforms, used_edges, connected = _global_transforms(n, edges, root)

    # Fallback: link any still-orphaned project with a 2-point shared-vertical
    # match (warned, unverified).  Newly-linked projects can in turn anchor others.
    two_point_edges = []
    if allow_two_point:
        progress = True
        while progress:
            progress = False
            linked = [i for i in range(n) if transforms[i] is not None]
            for orphan in [i for i in range(n) if transforms[i] is None]:
                best = None
                for c in linked:
                    oPts = projects[orphan]['points']
                    cPts = projects[c]['points']
                    if anchor_count:
                        oPts = oPts[:anchor_count]
                        cPts = cPts[:anchor_count]
                    res = register_yaw2(oPts, cPts, tol)
                    if res and (best is None or res['inliers'] > best['inliers'] or
                                (res['inliers'] == best['inliers'] and res['rmsd'] < best['rmsd'])):
                        res = dict(res)
                        res['parent'] = c
                        best = res
                if best is not None:
                    Rc, tc = transforms[best['parent']]
                    transforms[orphan] = compose(Rc, tc, best['R'], best['t'])
                    two_point_edges.append((best['parent'], orphan,
                                            best['inliers'], best['rmsd']))
                    progress = True

    unmatched = [i for i in range(n) if transforms[i] is None]

    global_points = []
    for pi, proj in enumerate(projects):
        T = transforms[pi]
        if T is None:
            continue
        R, t = T
        for p in proj['points']:
            gx = apply_transform(R, t, (p['x'], p['y'], p['z']))
            global_points.append({
                'num': p['num'], 'x': gx[0], 'y': gx[1], 'z': gx[2],
                'meta': p['meta'], 'project': proj.get('name', str(pi)), 'pindex': pi,
            })

    return {'root': root, 'transforms': transforms, 'edges': edges,
            'used_edges': used_edges, 'components': connected_components(n, edges),
            'unmatched': unmatched, 'connected': connected,
            'two_point_edges': two_point_edges, 'global_points': global_points,
            'within_dups': within_dups, 'projects': projects}


# ----------------------------------------------------------------------------
# Manual stitching from an explicit parent-child map (photo-verified anchors).
# ----------------------------------------------------------------------------

def transform_from_correspondences(src, dst, tol):
    """
    Best transform mapping src -> dst from KNOWN (operator-verified) point
    correspondences.
      3+ non-collinear : full rigid transform (Horn).
      exactly 2, or collinear : pure yaw about the shared vertical, from the
                                first two points (gravity-leveled assumption).
    src, dst: equal-length lists of (x,y,z).  Returns (R, t, mode) or
    (None, None, reason) when it can't be solved.
    """
    n = len(src)
    if n < 2:
        return None, None, 'need >= 2 anchors, have {}'.format(n)
    if n >= 3 and not is_collinear_set(dst, tol):
        R, t = rigid_transform(src, dst)
        return R, t, '{}-pt rigid'.format(n)
    # 2 points (or collinear): a pure yaw about Z fixed by the first two.
    s0, s1, d0, d1 = src[0], src[1], dst[0], dst[1]
    if math.hypot(s1[0] - s0[0], s1[1] - s0[1]) < tol or \
       math.hypot(d1[0] - d0[0], d1[1] - d0[1]) < tol:
        return None, None, 'anchor baseline is vertical -- yaw undefined'
    theta = (math.atan2(d1[1] - d0[1], d1[0] - d0[0]) -
             math.atan2(s1[1] - s0[1], s1[0] - s0[0]))
    R = _yaw_matrix(theta)
    Rs0 = _matvec(R, s0)
    t = (d0[0] - Rs0[0], d0[1] - Rs0[1], d0[2] - Rs0[2])
    return R, t, ('2-pt yaw' if n == 2 else '{}-pt yaw (collinear)'.format(n))


def _validate_map_edges(edges, root_idx, n):
    """
    Check the parent-child edges form a valid tree rooted at root_idx: each child
    has exactly one parent, no cycles, and every child has a path back to the
    root.  Returns (clean_edges, errors): clean_edges drops duplicate-child edges
    (first parent wins) so a partial stitch can still proceed.
    """
    errors = []          # list of (kind, child_idx) -- formatted (with tags) by caller
    parent_of = {}
    clean = []
    for (c, par, anchors) in edges:
        if c == root_idx:
            errors.append(('root_as_child', c))
            continue
        if c in parent_of:
            errors.append(('multi_parent', c))
            continue
        parent_of[c] = par
        clean.append((c, par, anchors))

    # Walk each child up the parent chain: must reach root, must not loop.
    for c in list(parent_of):
        seen = set()
        cur = c
        cycled = False
        reached_root = False
        while cur in parent_of:
            if cur in seen:
                errors.append(('cycle', c))
                cycled = True
                break
            seen.add(cur)
            cur = parent_of[cur]
            if cur == root_idx:
                reached_root = True
                break
        else:
            reached_root = (cur == root_idx)
        if not cycled and not reached_root:
            errors.append(('no_path', c))
    return clean, errors


def stitch_from_map(projects, root_idx, edges, tol):
    """
    Stitch using an explicit parent-child map instead of auto-matching.

    root_idx : index of the root project (placed at identity).
    edges    : list of (child_idx, parent_idx, [(child_num, parent_num), ...])
               where the numbers are point 'num' labels the operator matched by
               eye.  The transform for each edge is computed directly from those
               correspondences (no search), then composed down the tree.

    Returns the same shape as stitch_projects (plus 'map_edges' with per-edge fit
    quality so weak links are obvious).  Projects not reachable from the root are
    'unmatched'.
    """
    # NOTE: no within-project dedup here -- the map references points by number,
    # and an "accidental duplicate" might be exactly the anchor the operator
    # chose.  Duplicate shots still collapse in the caller's final dedupe of the
    # output cloud; we just keep every point available for anchor lookup.
    within_dups = []
    n = len(projects)

    # Structural guards: one parent per child, no cycles, path to root.
    edges, structure_errors = _validate_map_edges(edges, root_idx, n)

    by_num = [{str(p['num']): p for p in proj['points']} for proj in projects]

    map_edges = []      # per-edge report info
    child_xform = {}    # child_idx -> (parent_idx, R, t)
    for (c, par, anchors) in edges:
        info = {'child': c, 'parent': par, 'n': 0, 'missing': [],
                'mode': None, 'rmsd': None, 'error': None, 'dist_checks': []}
        src, dst, anums = [], [], []
        for (cn, pn) in anchors:
            cp = by_num[c].get(str(cn))
            pp = by_num[par].get(str(pn))
            if cp is None or pp is None:
                info['missing'].append((cn, pn))
                continue
            src.append((cp['x'], cp['y'], cp['z']))
            dst.append((pp['x'], pp['y'], pp['z']))
            anums.append((cn, pn))
        info['n'] = len(src)

        # Pairwise anchor-distance check: the separation between two anchors is
        # invariant under any rigid transform, so if the child's distance differs
        # from the parent's, one of those points was mis-identified.  This catches
        # a wrong pick even on a 2-anchor link (where the fit alone can't).
        for a in range(len(src)):
            for b in range(a + 1, len(src)):
                cd = _dist(src[a], src[b])
                pd = _dist(dst[a], dst[b])
                info['dist_checks'].append({
                    'child': (anums[a][0], anums[b][0]),
                    'parent': (anums[a][1], anums[b][1]),
                    'child_dist': cd, 'parent_dist': pd, 'diff': cd - pd})

        R, t, mode = transform_from_correspondences(src, dst, tol)
        if R is None:
            info['error'] = mode
        else:
            info['mode'] = mode
            info['rmsd'] = rmsd(src, dst, R, t)
            child_xform[c] = (par, R, t)
        map_edges.append(info)

    # Compose transforms down the tree from the root.
    transforms = [None] * n
    if 0 <= root_idx < n:
        transforms[root_idx] = _IDENTITY
    progress = True
    while progress:
        progress = False
        for c, (par, R, t) in child_xform.items():
            if transforms[c] is None and transforms[par] is not None:
                Rp, tp = transforms[par]
                transforms[c] = compose(Rp, tp, R, t)
                progress = True

    unmatched = [i for i in range(n) if transforms[i] is None]

    global_points = []
    for pi, proj in enumerate(projects):
        T = transforms[pi]
        if T is None:
            continue
        R, t = T
        for p in proj['points']:
            gx = apply_transform(R, t, (p['x'], p['y'], p['z']))
            global_points.append({
                'num': p['num'], 'x': gx[0], 'y': gx[1], 'z': gx[2],
                'meta': p['meta'], 'project': proj.get('name', str(pi)), 'pindex': pi,
            })

    return {'root': root_idx, 'transforms': transforms, 'unmatched': unmatched,
            'global_points': global_points, 'map_edges': map_edges,
            'structure_errors': structure_errors,
            'within_dups': within_dups, 'projects': projects,
            'edges': {}, 'used_edges': [], 'two_point_edges': [],
            'components': connected_components(n, []), 'connected': len(unmatched) == 0}


# ----------------------------------------------------------------------------
# Per-project label tags derived from the folder name (e.g. "2026-06-25 12-10-22").
# ----------------------------------------------------------------------------

def project_tag(folder_name, mode='MMSS'):
    """
    Derive a short project tag from a folder name like '2026-06-25 12-10-22'.

    mode 'MMSS'   -> '10-22'      (minute-second)
         'HHMM'   -> '12-10'      (hour-minute)
         'HHMMSS' -> '12-10-22'   (full time)

    Falls back to a sanitised folder name if the timestamp can't be parsed.
    """
    base = os.path.basename(folder_name.rstrip('/\\'))

    # Leica folders are 'YYYY-MM-DD HH-MM-SS'; the time is the part after the
    # space, so parse that token (avoids matching the date's digits).
    tokens = base.split()
    candidate = tokens[-1] if tokens else base
    m = re.match(r'(\d{1,2})-(\d{2})-(\d{2})', candidate)
    if m:
        hh, mm, ss = m.group(1), m.group(2), m.group(3)
        if mode == 'HHMM':
            return hh + '-' + mm
        if mode == 'HHMMSS':
            return hh + '-' + mm + '-' + ss
        return mm + '-' + ss   # MMSS (default)

    # Fallback: sanitise the folder name to something label-safe.
    return re.sub(r'[^0-9A-Za-z_-]+', '_', base) or 'proj'


def assign_unique_tags(folder_names, mode='MMSS'):
    """
    Map each folder name to a unique tag.  If two folders produce the same tag,
    later ones get a '-b', '-c', ... suffix (in input order) so labels stay unique.
    """
    tags = {}
    seen = {}
    for name in folder_names:
        base = project_tag(name, mode)
        if base not in seen:
            seen[base] = 0
            tags[name] = base
        else:
            seen[base] += 1
            suffix = chr(ord('a') + seen[base])   # b, c, d, ...
            tags[name] = base + '-' + suffix
    return tags


def build_match_report(projects, tags, merged, unmatched=None, two_point_edges=None,
                       within_dups=None):
    """
    Build a human-readable text report of the stitch.

    For each (stitched) project it lists:
      Matches:   '<kept> --> <deduped>' for each shared point this project kept
                 (the kept point is from the earliest project; the arrow target
                 was removed as a duplicate).
      Remaining: this project's points that survived but matched nothing
                 (its unique contribution).
    A project whose points were all kept by earlier projects (a leapfrog) shows
    neither list.  Unmatched projects are listed at the end.

    projects : [{'name': folderPath, ...}]
    tags     : {folderPath: 'MM-SS'}
    merged   : dedupe() output (clusters with 'sources' = [{project,num,meta}...])
    unmatched: list of project indices not stitched
    """
    unmatched = unmatched or []
    two_point_edges = two_point_edges or []
    unmatchedFolders = set(projects[i]['name'] for i in unmatched)

    # Map each 2-point-linked (child) project to its parent + fit, for warnings.
    twoPointChild = {}
    for (parent, child, inl, err) in two_point_edges:
        twoPointChild[projects[child]['name']] = (projects[parent]['name'], err)

    def label(src):
        num = str(src['num']) if src['num'] else '?'
        return tags.get(src['project'], '?') + '_' + num

    per = {p['name']: {'matches': [], 'cleanup': [], 'remaining': []} for p in projects}
    for c in merged:
        srcs = c['sources']
        primary = srcs[0]                      # earliest occurrence -> kept
        proj = primary['project']
        if proj not in per:
            continue
        isSeam = len(set(s['project'] for s in srcs)) > 1   # spans >1 project
        kept = label(primary) + ('*' if isSeam else '')      # '*' marks a cross-project seam
        crossSrcs = [s for s in srcs[1:] if s['project'] != proj]   # other projects -> Matches
        sameSrcs = [s for s in srcs[1:] if s['project'] == proj]    # same project -> Clean-up
        for d in crossSrcs:
            per[proj]['matches'].append((kept, label(d)))
        for d in sameSrcs:
            per[proj]['cleanup'].append((kept, label(d)))
        if not crossSrcs:                       # not a cross-project seam -> a surviving point
            per[proj]['remaining'].append(kept)

    # Duplicate shots removed by the within-project pre-pass (before matching).
    if within_dups:
        for idx, p in enumerate(projects):
            folder = p['name']
            if folder not in per or idx >= len(within_dups):
                continue
            tag = tags.get(folder, '?')
            for (keptPt, dropPt) in within_dups[idx]:
                k = tag + '_' + (str(keptPt['num']) if keptPt.get('num') else '?')
                d = tag + '_' + (str(dropPt['num']) if dropPt.get('num') else '?')
                per[folder]['cleanup'].append((k, d))

    lines = ['Stitch match report', '=' * 40, '']

    if two_point_edges:
        lines.append('WARNING: 2-point links (shared-vertical assumption, UNVERIFIED - check these):')
        for (parent, child, inl, err) in two_point_edges:
            lines.append('  {} linked to {} by ONLY 2 shared points (fit {:.2f} cm)'.format(
                tags.get(projects[child]['name'], '?'),
                tags.get(projects[parent]['name'], '?'), err))
        lines.append('')

    for p in projects:
        folder = p['name']
        if folder in unmatchedFolders:
            continue
        info = per[folder]
        header = 'Project: ' + os.path.basename(folder) + '   (tag ' + tags.get(folder, '?') + ')'
        if folder in twoPointChild:
            parentFolder, err = twoPointChild[folder]
            header += '   [WARNING: 2-point link to ' + tags.get(parentFolder, '?') + ']'
        lines.append(header)
        if info['matches']:
            lines.append('Matches:')
            for kept, dupe in info['matches']:
                lines.append('  ' + kept + ' --> ' + dupe)
        if info['cleanup']:
            lines.append('Clean-up (duplicate shots within this project, removed):')
            for kept, dupe in info['cleanup']:
                lines.append('  ' + kept + ' --> ' + dupe)
        if info['remaining']:
            lines.append('Remaining:')
            for lbl in info['remaining']:
                lines.append('  ' + lbl)
        if not info['matches'] and not info['cleanup'] and not info['remaining']:
            lines.append('  (leapfrog - all of this project\'s points were kept under earlier projects)')
        lines.append('')

    if unmatched:
        lines.append('Unmatched projects (not stitched):')
        for i in unmatched:
            lines.append('  ' + os.path.basename(projects[i]['name']))
        lines.append('')

    return '\n'.join(lines)


def normalize_lowest_origin(points):
    """
    Translate points (dicts with 'x','y','z') so the lowest-Z point sits at the
    origin (0,0,0); every other point then has Z >= 0.  Modifies in place and
    returns the (sx,sy,sz) shift that was subtracted.
    """
    if not points:
        return (0.0, 0.0, 0.0)
    low = min(points, key=lambda p: p['z'])
    sx, sy, sz = low['x'], low['y'], low['z']
    for p in points:
        p['x'] -= sx
        p['y'] -= sy
        p['z'] -= sz
    return (sx, sy, sz)


def dedupe(global_points, tol):
    """
    Cluster points within tol of each other (greedy) and merge each cluster into
    a single point.  Position is the cluster average; metadata keeps every source
    contribution.  Returns a list of merged points, each:
       {'x','y','z','sources':[{project,num,meta}...], 'count'}

    De-duping is WITHIN a project only: a point never merges with one from a
    different project, even if they coincide.  Shared points captured in two
    projects therefore stay as separate points (one per project) -- use layer
    visibility to show/hide each.  Double captures within a single project still
    collapse.
    """
    clusters = []  # each: {'sum':[x,y,z], 'n':int, 'center':(x,y,z), 'project', 'sources':[...]}
    for p in global_points:
        pt = (p['x'], p['y'], p['z'])
        placed = False
        for c in clusters:
            if c['project'] == p['project'] and _dist(pt, c['center']) <= tol:
                c['sum'][0] += pt[0]; c['sum'][1] += pt[1]; c['sum'][2] += pt[2]
                c['n'] += 1
                c['center'] = (c['sum'][0] / c['n'], c['sum'][1] / c['n'], c['sum'][2] / c['n'])
                c['sources'].append({'project': p['project'], 'num': p['num'], 'meta': p['meta']})
                placed = True
                break
        if not placed:
            clusters.append({'sum': [pt[0], pt[1], pt[2]], 'n': 1, 'center': pt,
                             'project': p['project'],
                             'sources': [{'project': p['project'], 'num': p['num'], 'meta': p['meta']}]})

    merged = []
    for c in clusters:
        merged.append({'x': c['center'][0], 'y': c['center'][1], 'z': c['center'][2],
                       'sources': c['sources'], 'count': c['n']})
    return merged
