"""Fig. 5, shared check caching and certified repair (Section 4.4), single column.

Glyph-first, drawn at print size (84.6 mm wide, placed at 0.98 columnwidth): titles 8.5 pt, labels 7.5 pt,
code 6.5 pt.

(a) Shared checks after a write: the seven checks of the walkthrough (rows; 1' and 5' are the grain and date-join
    checks on returns) against the four definitions SR, RA, RR, ER that reference them (dots joined by a line: one
    check, several readers) and the two writes (item, sales). A write rescans only the checks on the written
    table, once for every reader (one scan per kappa(phi, v)); the bottom row compares those scans with the checks
    a per-definition recheck runs: 2/5 after the item write (ER is its only reader), 3/13 after the sales write
    (SR 3 + RR 5 + ER 5).
(b) Certified repair of check 2: item.item_id fails (1,001 rows for 1,000 keys) after an inserted history row;
    candidate filters c = u are pruned by row count against the 1,000 distinct keys (is_current='Y' keeps,
    is_current='N' and the five category values do not); the survivor is verified on D_m by criteria (i)-(iii);
    |R| = 1 publishes m^(r+1), otherwise the revision retires. Routing by failure type (scale shift -> Pending,
    join loss / null spike -> Retire) stays in the text and Algorithm 1.
"""
import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import style  # noqa: E402
from vecfig import PT, measure  # noqa: E402

NAME = 'maintenance'
LANGS = ('en',)
W = style.COLUMN

# The PDF is placed at 0.98 \columnwidth (241.1475 pt); sizes below are what prints.
K = 0.98 * 241.1475 * 25.4 / 72 / W


def P(pt):
    return pt / K


TITLE, F, SM = P(8.5), P(7.5), P(6.5)
INK, MUTED, FAINT, WHITE = '#1F2328', '#596068', '#8C949D', '#FFFFFF'
SUB_EDGE, RULE, GRID_DOT = '#B6BEC7', '#CFD5DC', '#D3D8DE'
PANEL, PANEL_EDGE = '#F6F7F9', '#C9CFD6'
SLATE, BAR_MUTED, CHIP = '#4E5D6C', '#B9C0C8', '#ECEFF3'
ACC, ACC_DK, ACC_PALE, NAVY_EDGE = '#24416B', '#1B3254', '#EDF1F7', '#9EB1CC'
MAINT_C, MAINT_DK, MAINT_PALE, MAINT_EDGE = '#2E5B58', '#214442', '#EBF1F0', '#9DB8B5'
RED, RED_PALE, RED_EDGE = '#942B2B', '#F6EDED', '#CCA6A6'

DEFS = ('SR', 'RA', 'RR', 'ER')
# marker, name (code part, plain part), definitions that reference it, rescanned after the item / sales write
CHECKS = (
    ('1', ('`sales`', 'grain'), (0, 2, 3), False, True),
    ('2', ('`item.item_id`', None), (3,), True, False),
    ('3', ('`sales` $\\to$ `item`', None), (3,), True, True),
    ('4', ('`date.date_id`', None), (0, 1, 2, 3), False, False),
    ('5', ('`sales` $\\to$ `date`', None), (0, 2, 3), False, True),
    ("1'", ('`returns`', 'grain'), (1, 2), False, False),
    ("5'", ('`returns` $\\to$ `date`', None), (1, 2), False, False),
)
FAILED = (1, 0)          # check 2 fails in the item column

# vertical layout (mm)
GAP = 1.4
YA, HA = .4, 33.4
YB = YA + HA + GAP
HB = 32.6
H = YB + HB + .4


def bl(yc, size):
    """Baseline that centres capitals on yc."""
    return yc + .34 * size * PT


def draw(s, lang):
    def text(x, yc, label, size=F, color=INK, wt='sans', align='left', width=None):
        return s.text(x, bl(yc, size), label, size, color, wt, align, width)

    def arrow(points, color=ACC, sw=.24, dash=None, length=.8, radius=.6):
        s.route(points, color, sw, dash=dash, length=length, radius=radius)

    def panel(y, h, title, note=None):
        s.rect(L, y, R - L, h, PANEL, PANEL_EDGE, .18, r=.9)
        w = text(L + 1.0, y + 1.9, title, TITLE, INK, 'bold')
        if note:
            text(R - 1.0, y + 1.9, note, F, MUTED, align='right')
        return L + 1.0 + w

    def chip(xc, yc, label, fill, edge, ink, wt='bold', size=F, h=2.4, pad=.6, w=None):
        w = w or measure(label, size, wt) + 2 * pad
        s.rect(xc - w / 2, yc - h / 2, w, h, fill, edge, .15 if edge else 0, r=.45)
        text(xc, yc, label, size, ink, wt, 'center')
        return w

    def marker(xc, yc, m, r=.95):
        if len(m) > 1:
            w = 2.9
            s.rect(xc - w / 2, yc - r, w, 2 * r, SLATE, None, r=.35)
        else:
            s.circle(xc, yc, r, SLATE)
        text(xc, yc, m, SM, WHITE, 'bold', 'center')

    def tick(x, yc, color=ACC, k=.8, sw=.26):
        s.poly([(x - .62 * k, yc), (x - .15 * k, yc + .5 * k), (x + .65 * k, yc - .55 * k)],
               None, color, sw, closed=False)

    def cross(x, yc, color=RED, k=.7, sw=.26):
        s.line(x - .5 * k, yc - .5 * k, x + .5 * k, yc + .5 * k, color, sw)
        s.line(x - .5 * k, yc + .5 * k, x + .5 * k, yc - .5 * k, color, sw)

    def bolt(x, yc, h=1.9, color=MAINT_DK):
        k = h / 2
        s.poly([(x + .32 * k, yc - k), (x - .44 * k, yc + .14 * k), (x - .02 * k, yc + .14 * k),
                (x - .32 * k, yc + k), (x + .44 * k, yc - .14 * k), (x + .02 * k, yc - .14 * k)],
               color, None)

    def scan(x, yc, r=.72, color=MAINT_C, sw=.24):
        """Rescan glyph: an open circular arrow."""
        t0, t1 = math.radians(70), math.radians(345)
        ts = [t0 + (t1 - t0) * i / 20 for i in range(21)]
        s.poly([(x + r * math.cos(t), yc - r * math.sin(t)) for t in ts], None, color, sw, closed=False)
        ang = math.atan2(-math.cos(t1), -math.sin(t1))
        ex, ey = x + r * math.cos(t1), yc - r * math.sin(t1)
        s.head(ex + .26 * math.cos(ang), ey + .26 * math.sin(ang), ang, color, length=.85 * r + .22)

    def units(x, yc, n, filled, cell=.82, gap=.22, per_row=7):
        rows = -(-n // per_row)
        top = yc - (rows * cell + (rows - 1) * gap) / 2
        for i in range(n):
            r, c = divmod(i, per_row)
            cx, cy = x + c * (cell + gap), top + r * (cell + gap)
            if i < filled:
                s.rect(cx, cy, cell, cell, MAINT_C, None, r=.12)
            else:
                s.rect(cx + .07, cy + .07, cell - .14, cell - .14, WHITE, MAINT_C, .13, r=.12)
        return min(n, per_row) * (cell + gap) - gap

    L, R = .8, W - .8
    X0, X1 = L + 1.0, R - 1.0

    # ================= (a) shared checks after a write =================
    panel(YA, HA, '(a) Shared checks after a write', 'one scan per $\\kappa(\\phi, v)$')
    yh = YA + 5.4
    rows_y = [YA + 9.0 + 3.0 * i for i in range(len(CHECKS))]

    mx, nx = X0 + 1.45, X0 + 3.7
    name_end = 0
    for (m, (code, plain), *_), yc in zip(CHECKS, rows_y):
        marker(mx, yc, m)
        w = text(nx, yc, code, SM, INK)
        if plain:
            w += .9 + text(nx + w + .9, yc, plain, F, INK)
        name_end = max(name_end, nx + w)

    xs = [name_end + 3.6 + 6.0 * i for i in range(len(DEFS))]
    for x, d in zip(xs, DEFS):
        chip(x, yh, d, CHIP, SUB_EDGE, INK, w=4.6)

    wx = (X1 - 22.0, X1 - 7.8)
    for x, tbl in zip(wx, ('`item`', '`sales`')):
        tw = measure(tbl, SM, 'bold')
        cw = tw + 4.4
        s.rect(x - cw / 2, yh - 1.2, cw, 2.4, MAINT_PALE, MAINT_EDGE, .15, r=.45)
        bolt(x - cw / 2 + 1.5, yh)
        text(x - cw / 2 + 2.8, yh, tbl, SM, MAINT_DK, 'bold')
    assert xs[-1] + 2.3 + 3.0 < wx[0] - 6.5, ('definition columns run into the write columns', xs[-1])

    for i, ((m, _, refs, *hits), yc) in enumerate(zip(CHECKS, rows_y)):
        for x in xs:
            s.circle(x, yc, .22, GRID_DOT)
        if len(refs) > 1:
            s.line(xs[min(refs)], yc, xs[max(refs)], yc, ACC, .24)
        for r in refs:
            s.circle(xs[r], yc, .62, ACC)
        for j, (x, hit) in enumerate(zip(wx, hits)):
            if (i, j) == FAILED:
                s.rect(x - 3.3, yc - 1.05, 6.6, 2.1, RED_PALE, RED_EDGE, .15, r=.4)
                scan(x - 1.3, yc, color=RED)
                cross(x + 1.5, yc)
            elif hit:
                scan(x, yc)
            else:
                s.line(x - .8, yc, x + .8, yc, RULE, .2)

    yr = rows_y[-1] + 1.9
    s.line(X0, yr, X1, yr, RULE, .15)
    yg = YA + 31.2
    scan(X0 + .8, yg)
    text(X0 + 2.3, yg, 'scans vs. per-definition rechecks', F, INK, width=wx[0] - 6.0 - X0 - 2.3)
    for x, (ours, whole) in zip(wx, ((2, 5), (3, 13))):
        frac = f'{ours}/{whole}'
        lw = measure(frac, F, 'bold')
        uw = min(whole, 7) * 1.04 - .22
        sx = x - (uw + .9 + lw) / 2
        units(sx, yg, whole, ours)
        text(sx + uw + .9, yg, frac, F, MAINT_DK, 'bold')
        assert sx + uw + .9 + lw < X1 + .3, ('gauge runs out of the panel', frac)

    # ================= (b) certified repair of check 2 =================
    tx = panel(YB, HB, '(b) Certified repair of', 'single-step edits in $\\psi$')
    marker(tx + 1.9, YB + 1.9, '2', r=1.05)

    # failing check (left) and the item rows behind it (right)
    text(X0, YB + 5.4, '`item.item_id`', SM, INK)
    text(X0, YB + 8.6, '1,001 rows $\\neq$ 1,000 keys', F, RED, 'bold')
    cols = (('`item_id`', '`17`'), ('`category`', "`'Electronics'`"), ('`is_current`', "`'Y'`"))
    cws = [max(measure(h, SM), measure(v, SM)) for h, v in cols]
    tw = 1.0 + sum(cws) + 2 * 1.8 + 1.0
    tx0 = X1 - tw
    assert X0 + measure('1,001 rows $\\neq$ 1,000 keys', F, 'bold') + 2.5 < tx0 - 1.2, 'failure text hits the table'
    ty = (YB + 4.6, YB + 7.1, YB + 9.6)
    cx = [tx0 + 1.0]
    for w in cws[:-1]:
        cx.append(cx[-1] + w + 1.8)
    for (h, _), x in zip(cols, cx):
        text(x, ty[0], h, SM, MUTED)
    s.line(tx0, ty[0] + 1.25, X1, ty[0] + 1.25, RULE, .14)
    s.rect(tx0, ty[2] - 1.12, tw, 2.24, RED_PALE, RED_EDGE, .15, r=.35)
    for (_, v), x in zip(cols, cx):
        text(x, ty[1], v, SM, INK)
    for k, ((_, v), x) in enumerate(zip(cols, cx)):
        text(x, ty[2], "`'N'`" if k == 2 else v, SM, RED if k == 2 else INK, 'bold' if k == 2 else 'sans')
    text(tx0 - .5, ty[2], '+', F, RED, 'bold', 'right')

    # prune (left) -> verify on D_m (right)
    my, mh = YB + 12.0, 14.2
    px0 = X0
    lab_w = measure("`is_current='Y'`", SM)
    x_bar = px0 + 1.0 + lab_w + 1.0
    bar_len = 13.0
    x_key = x_bar + bar_len
    pw = x_key + 4.2 - px0
    s.rect(px0, my, pw, mh, WHITE, SUB_EDGE, .16, r=.5)
    text(px0 + 1.0, my + 1.8, 'Prune', F, INK, 'bold')
    text(x_key, my + 1.8, 'keys', F, MAINT_DK, 'bold', 'center')
    s.line(x_key, my + 3.0, x_key, my + mh - 1.0, MAINT_C, .2, dash=(.55, .35))
    yr1, yr2, yr3 = my + 4.8, my + 7.9, my + 11.2
    text(x_bar - 1.0, yr1, "`is_current='Y'`", SM, ACC_DK, align='right')
    s.rect(x_bar, yr1 - 1.0, bar_len, 2.0, ACC, None, r=.25)
    text(x_bar + bar_len / 2, yr1, '`1,000`', SM, WHITE, 'bold', 'center')
    tick(x_key + 2.1, yr1)
    text(x_bar - 1.0, yr2, "`is_current='N'`", SM, MUTED, align='right')
    s.rect(x_bar, yr2 - .75, .45, 1.5, BAR_MUTED, None)
    text(x_bar + 1.1, yr2, '1', F, MUTED)
    cross(x_key + 2.1, yr2)
    w_cat = measure('`category`', SM)
    text(x_bar - 1.0 - measure('$\\times 5$', F) - .6, yr3, '`category`', SM, MUTED, align='right')
    text(x_bar - 1.0, yr3, '$\\times 5$', F, MUTED, align='right')
    for k in range(5):
        s.rect(x_bar, yr3 - 1.25 + k * .55, bar_len * .2, .38, BAR_MUTED, None)
    text(x_bar + bar_len * .2 + .8, yr3, '$\\approx$ 200', F, MUTED, width=x_key - .4 - (x_bar + bar_len * .2 + .8))
    cross(x_key + 2.1, yr3)
    assert px0 + 1.0 + w_cat < x_bar, 'category label runs out of the prune box'

    vx0 = px0 + pw + 3.4
    vw = X1 - vx0
    arrow([(px0 + pw, yr1), (vx0, yr1)])
    s.rect(vx0, my, vw, mh, ACC_PALE, ACC, .2, r=.5)
    text(vx0 + 1.0, my + 1.8, 'Verify on $D_{\\mathrm{m}}$', F, ACC_DK, 'bold')
    for k, (num, name) in enumerate((('(i)', 'Snapshot validity'), ('(ii)', 'Source replay'),
                                     ('(iii)', 'Historical consistency'))):
        yc = my + 4.8 + 3.1 * k
        chip(vx0 + 1.0 + 2.4, yc, num, WHITE, NAVY_EDGE, ACC_DK, size=F, h=2.3, w=4.8)
        text(vx0 + 6.6, yc, name, F, INK, width=vw - 6.6 - 3.0)
        tick(vx0 + vw - 1.5, yc)

    # |R| decides: publish m^(r+1) or retire m^(r)
    oy, oh = my + mh + 3.9, 3.2
    vcx = vx0 + vw / 2
    arrow([(vcx, my + mh), (vcx, oy - oh / 2)])
    s.rect(vx0, oy - oh / 2, vw, oh, ACC, None, r=.5)
    s.circle(vx0 + 1.6, oy, .9, WHITE)
    tick(vx0 + 1.6, oy, ACC, k=.62, sw=.26)
    text(vx0 + 3.1, oy, '$|\\mathcal{R}| = 1$: publish $m^{(r+1)}$', F, WHITE, 'bold', width=vw - 3.6)
    rcx = px0 + pw / 2
    arrow([(vcx, my + mh + 1.0), (rcx, my + mh + 1.0), (rcx, oy - oh / 2)], RED, .22, dash=(.6, .4))
    s.rect(px0, oy - oh / 2, pw, oh, RED_PALE, RED_EDGE, .16, r=.5)
    cross(px0 + 1.6, oy)
    text(px0 + 3.1, oy, '$|\\mathcal{R}| \\neq 1$: retire $m^{(r)}$', F, RED, 'bold', width=pw - 3.6)
    assert oy + oh / 2 + .8 < YB + HB, 'outcome row runs out of panel (b)'


if __name__ == '__main__':
    for path in style.build(sys.modules[__name__]):
        print(path)
