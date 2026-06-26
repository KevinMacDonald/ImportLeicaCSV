#Author-Kevin MacDonald
#Description-Regression test: run the parse -> stitch -> de-dupe pipeline against
#the real CSVs in test_data/LeicaProjects and assert the expected result.
#
#Runs OUTSIDE Fusion (the adsk modules are stubbed) since the pipeline math is
#pure Python.  Run with:  py test_real.py

import sys, os, types

# Stub the adsk modules so leica.py imports without Fusion.
for name in ('adsk', 'adsk.core', 'adsk.fusion'):
    sys.modules.setdefault(name, types.ModuleType(name))
sys.modules['adsk'].core = sys.modules['adsk.core']
sys.modules['adsk'].fusion = sys.modules['adsk.fusion']

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import leica, stitch

DATA = os.path.join(HERE, 'test_data', 'LeicaProjects')
TOL = 3.0   # cm

# Expected results for the bundled real data (3 leveled projects).
EXPECT = {
    'project_counts': {'19-56-03': 30, '20-32-51': 28, '20-53-18': 30},
    'root': '32-51',
    'edges': {'56-03': 5, '53-18': 3},   # neighbour-tag -> shared point count
    'max_tilt_deg': 1.0,
    'two_point': 0,
    'orphans': 0,
    'measured': 88,
    'merged': 79,
}


def load_projects(parent):
    projects = []
    for entry in sorted(os.listdir(parent)):
        full = os.path.join(parent, entry)
        if not os.path.isdir(full):
            continue
        for fn in sorted(os.listdir(full)):
            if fn.lower().endswith('.csv') and leica.looksLikeLeicaFile(os.path.join(full, fn)):
                pts, err = leica.parseLeicaCSV(os.path.join(full, fn))
                if pts:
                    projects.append({'name': full, 'points': pts})
                break
    return projects


def main():
    if not os.path.isdir(DATA):
        print('SKIP: test data folder not found:', DATA)
        return 0

    failures = []

    def check(cond, msg):
        if not cond:
            failures.append(msg)

    projects = load_projects(DATA)

    def tag(i):
        return stitch.project_tag(projects[i]['name'])

    # Point counts per project (keyed by the folder's full HH-MM-SS).
    counts = {stitch.project_tag(p['name'], 'HHMMSS'): len(p['points']) for p in projects}
    check(counts == EXPECT['project_counts'],
          'project counts {} != {}'.format(counts, EXPECT['project_counts']))

    result = stitch.stitch_projects(projects, TOL, min_overlap=3, root=None)
    merged = stitch.dedupe(result['global_points'], TOL)

    check(tag(result['root']) == EXPECT['root'],
          'root {} != {}'.format(tag(result['root']), EXPECT['root']))

    edges = {}
    maxTilt = 0.0
    for (u, v, w) in result['used_edges']:
        e = result['edges'].get((min(u, v), max(u, v)))
        neighbour = tag(v) if tag(u) == EXPECT['root'] else tag(u)
        edges[neighbour] = e['inliers']
        maxTilt = max(maxTilt, stitch.vertical_tilt_deg(e['R']))
    check(edges == EXPECT['edges'], 'edges {} != {}'.format(edges, EXPECT['edges']))
    check(maxTilt < EXPECT['max_tilt_deg'],
          'max tilt {:.2f} deg >= {}'.format(maxTilt, EXPECT['max_tilt_deg']))

    check(len(result['two_point_edges']) == EXPECT['two_point'],
          '{} two-point link(s), expected {}'.format(len(result['two_point_edges']), EXPECT['two_point']))
    check(len(result['unmatched']) == EXPECT['orphans'],
          '{} orphan(s), expected {}'.format(len(result['unmatched']), EXPECT['orphans']))

    measured = sum(len(p['points']) for p in projects)
    check(measured == EXPECT['measured'], 'measured {} != {}'.format(measured, EXPECT['measured']))
    check(len(merged) == EXPECT['merged'], 'merged {} != {}'.format(len(merged), EXPECT['merged']))

    if failures:
        print('FAIL:')
        for f in failures:
            print('  -', f)
        return 1

    print('PASS: {} projects, root {}, edges {}, max tilt {:.2f} deg, '
          '{} measured -> {} unique.'.format(
              len(projects), EXPECT['root'], edges, maxTilt, measured, len(merged)))
    return 0


if __name__ == '__main__':
    sys.exit(main())
