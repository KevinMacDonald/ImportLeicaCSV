#Author-Kevin MacDonald
#Description-Unit tests for the conditioning-aware registration: collinear (a
#line of control) is degenerate and must be rejected/deprioritised, while
#coplanar (a single face) is fine, and out-of-plane points enable a registration
#that a collinear-only overlap cannot determine.
#
#Pure Python, no Fusion needed.  Run with:  py test_stitch.py

import sys, os, math

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import stitch

TOL = 3.0   # cm

failures = []
def check(cond, msg):
    if not cond:
        failures.append(msg)


# ---------------------------------------------------------------------------
# principal_extents / is_collinear_set
# ---------------------------------------------------------------------------

line = [(0, 0, 0), (0, 0, 100), (0, 0, 200), (0, 0, 300)]      # varies in Z only
face = [(0, 50, 0), (0, 150, 0), (0, 250, 120), (0, 100, 240)]  # a plane (x=0)
vol  = [(0, 0, 0), (200, 0, 0), (0, 200, 0), (0, 0, 200)]       # spans 3D

s1, s2, s3 = stitch.principal_extents(line)
check(s2 < TOL and s3 < TOL, 'line should have s2,s3 ~ 0, got s2={:.2f} s3={:.2f}'.format(s2, s3))

s1, s2, s3 = stitch.principal_extents(face)
check(s2 > TOL, 'face should have healthy s2, got {:.2f}'.format(s2))
check(s3 < TOL, 'face should be ~coplanar (s3 ~ 0), got {:.2f}'.format(s3))

s1, s2, s3 = stitch.principal_extents(vol)
check(s3 > TOL, 'volumetric set should have s3 > 0, got {:.2f}'.format(s3))

check(stitch.is_collinear_set(line, TOL), 'line must be flagged collinear')
check(not stitch.is_collinear_set(face, TOL), 'a single face must NOT be flagged collinear')
check(not stitch.is_collinear_set(vol, TOL), 'volumetric set must NOT be flagged collinear')


# ---------------------------------------------------------------------------
# _match_quality: collinear -> eff 0; coplanar face -> full credit + conditioned
# ---------------------------------------------------------------------------

def fake_matches(pts):
    """matches as (bIndex, aIndex); A == pts so aIndex selects the point itself."""
    return [(k, k) for k in range(len(pts))]

eff, cond = stitch._match_quality(fake_matches(line), line, TOL)
check(eff == 0.0 and not cond, 'collinear match should score eff=0, got {:.2f}'.format(eff))

eff, cond = stitch._match_quality(fake_matches(face), face, TOL)
check(abs(eff - len(face)) < 1e-9 and cond,
      'coplanar face should get full credit + conditioned, got eff={:.2f} cond={}'.format(eff, cond))


# ---------------------------------------------------------------------------
# End-to-end corner: collinear-only overlap is rejected; adding the second
# face lets register recover the known yaw+translation.
# ---------------------------------------------------------------------------

# Ground-truth points in project A's frame: an east face (plane x=0) plus a
# north face (plane y=0) meeting at a corner, and a near-vertical line of
# control points right on the corner.
corner_line = [(0, 0, 0), (0, 0, 80), (0, 0, 160), (0, 0, 240)]   # collinear
north_face  = [(120, 0, 20), (200, 0, 140), (260, 0, 260)]        # out of the line
east_face   = [(0, 120, 40), (0, 220, 180)]

def pdicts(pts, base=0):
    return [{'num': base + k + 1, 'x': p[0], 'y': p[1], 'z': p[2], 'meta': {}}
            for k, p in enumerate(pts)]

A_pts = pdicts(corner_line + north_face + east_face)

# Known transform: yaw 20 deg about Z + translation.  B is A_shared expressed in
# B's frame, i.e. b = R0^T (a - t0), so register(B, A) must recover (R0, t0).
theta = math.radians(20.0)
R0 = stitch._yaw_matrix(theta)
R0T = [[R0[c][r] for c in range(3)] for r in range(3)]
t0 = (1000.0, -500.0, 30.0)

def into_B(a):
    d = (a[0] - t0[0], a[1] - t0[1], a[2] - t0[2])
    return stitch._matvec(R0T, d)

# (1) Degenerate overlap: only the collinear corner line is shared.
B_degen = pdicts([into_B(p) for p in corner_line])
res = stitch.register(B_degen, A_pts, TOL, max_tilt_deg=5.0)
check(res is None, 'collinear-only overlap should not register, got {}'.format(
    None if res is None else res['inliers']))

# (2) Good overlap: the corner line PLUS the out-of-plane north face is shared.
B_good = pdicts([into_B(p) for p in (corner_line + north_face)])
res = stitch.register(B_good, A_pts, TOL, max_tilt_deg=5.0)
check(res is not None, 'corner line + second face should register')
if res is not None:
    check(res['inliers'] >= 6, 'expected all shared points as inliers, got {}'.format(res['inliers']))
    check(res['rmsd'] < 0.01, 'expected near-exact fit, got rmsd {:.4f}'.format(res['rmsd']))
    # Recovered transform must match the known (R0, t0).
    dR = max(abs(res['R'][r][c] - R0[r][c]) for r in range(3) for c in range(3))
    dt = max(abs(res['t'][k] - t0[k]) for k in range(3))
    check(dR < 1e-3, 'rotation off by {:.4f}'.format(dR))
    check(dt < 1e-2, 'translation off by {:.4f}'.format(dt))

# (3) build_adjacency must drop the degenerate pair but keep the good one.
projA = {'name': 'A', 'points': A_pts}
projDegen = {'name': 'Bd', 'points': B_degen}
projGood = {'name': 'Bg', 'points': B_good}
edges_degen = stitch.build_adjacency([projA, projDegen], TOL, min_overlap=3, max_tilt_deg=5.0)
edges_good = stitch.build_adjacency([projA, projGood], TOL, min_overlap=3, max_tilt_deg=5.0)
check(len(edges_degen) == 0, 'collinear overlap must yield no edge, got {}'.format(edges_degen))
check(len(edges_good) == 1, 'good overlap must yield an edge, got {}'.format(edges_good))


# ---------------------------------------------------------------------------
if failures:
    print('FAIL:')
    for f in failures:
        print('  -', f)
    sys.exit(1)
print('PASS: conditioning-aware registration (collinear rejected, coplanar ok, '
      'out-of-plane recovers transform).')
sys.exit(0)
