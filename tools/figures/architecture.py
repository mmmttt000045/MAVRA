"""MAVRA system overview (Figure 3): four core components in a two-row grid.

Double column, drawn at print size (178 x 90 mm, placed at 0.99 textwidth). Every label prints
at 7.5 pt or larger: 9 pt component titles, 8 pt agent names and sub-panel titles, 7.5 pt for
the rest. Details that Figures 4-6 or the Section 3 text already give are left to them, so
each component keeps only what the Step 1-6 walkthrough of Example 1 needs:
  - Top row: data agents (Agent 1 learning session, Agent 2 before the write, Agent 3 after it,
    ..., Agent N at a cutoff).
  - MAVRA upper row (symmetric width):
      * Knowledge Extractor (left, Steps 1-2): Agent 1 trace -> core vs. period -> gates G1-G3
        -> publish rev 0.
      * Query Executor (right, Step 4): validate checks and bind/compile SQL in one read-only
        snapshot.
  - MAVRA lower row (taller):
      * Maintenance Manager (left, Steps 5-6): prune by table versions -> one shared check finds
        the duplicate key -> certified repair publishes rev 1.
      * Knowledge Cache (right): definition catalog (join entry, the D01/D02 peers, a metric, a
        feature, and the electronics-revenue definition <A, C, Phi, E>), shared checks with their
        sharing degree and cached result per table version, and the semantic lookup index (alias
        and recall, 3-seed scorer, .1/.9 routing to Hit or Diffs/Refer/Miss).
  - Bottom band: DB writes and the database with table versions and the snapshot.
"""
import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from vecfig import PT, measure  # noqa: E402
import style  # noqa: E402
from style import WHITE  # noqa: E402

NAME = 'architecture'
LANGS = ('en',)
W, H = style.TEXTWIDTH, 90.0

# The PDF is placed at 0.99 \textwidth (506.295 pt); sizes below are what prints.
K = 0.99 * 506.295 * 25.4 / 72 / W


def P(pt):
    return pt / K


TITLE, SUB, FS = P(9.0), P(8.0), P(7.5)
INK, MUTED = '#1F2328', '#596068'
CARD_EDGE, SUB_EDGE, RULE = '#737B84', '#B6BEC7', '#CFD5DC'
EDGE = CARD_EDGE
HEAD_BAND, FACE, TOP = '#ECEFF3', '#F4F5F7', '#EAECEF'
CONTAINER_BG, CONTAINER_EDGE = '#F7F8FA', '#8492A6'
ACC, ACC_DK, ACC_PALE = '#24416B', '#1B3254', '#EDF1F7'
NAVY_SOFT, NAVY_EDGE = '#F6F8FB', '#9EB1CC'
LEARN, LEARN_DK, LEARN_PALE, LEARN_EDGE = '#46506E', '#323A52', '#EFF1F6', '#B0B7CA'
EXEC_C, EXEC_DK, EXEC_PALE, EXEC_EDGE = '#7D5C38', '#5E4427', '#F4EFE8', '#C2B19C'
AMBER, AMBER_PALE = '#8A683B', '#F3EDE2'
MAINT_C, MAINT_DK, MAINT_PALE, MAINT_EDGE = '#2E5B58', '#214442', '#EBF1F0', '#9DB8B5'
RED, RED_PALE, RED_EDGE = '#942B2B', '#F6EDED', '#CCA6A6'
SLATE, REF = '#4E5D6C', '#6E747C'
THIN, THICK = .24, .5
CHIP_H = 3.02           # pill height for 7.5 pt text with full descender clearance
BAND = 4.3              # component title band


def baseline(yc, size):
    return yc + .34 * size * PT


def draw(s, lang):
    text, rect = s.text, s.rect

    def head_wide(x, y, angle, fill, length):
        ux, uy = math.cos(angle), math.sin(angle)
        half = .52 * length
        pts = [(x, y),
               (x - length * ux - half * uy, y - length * uy + half * ux),
               (x - .76 * length * ux, y - .76 * length * uy),
               (x - length * ux + half * uy, y - length * uy - half * ux)]
        s.poly(pts, fill, None)

    def route(points, stroke, sw=.26, heads='end', dash=None, radius=1.0, length=1.45):
        pts = [tuple(map(float, p)) for p in points]
        body = list(pts)
        if heads in ('end', 'both'):
            seg = math.hypot(pts[-1][0] - pts[-2][0], pts[-1][1] - pts[-2][1])
            d = min(.72 * length, .48 * seg)
            body[-1] = (pts[-1][0] + (pts[-2][0] - pts[-1][0]) * d / seg,
                        pts[-1][1] + (pts[-2][1] - pts[-1][1]) * d / seg)
        if heads in ('start', 'both'):
            seg = math.hypot(pts[0][0] - pts[1][0], pts[0][1] - pts[1][1])
            d = min(.72 * length, .48 * seg)
            body[0] = (pts[0][0] + (pts[1][0] - pts[0][0]) * d / seg,
                       pts[0][1] + (pts[1][1] - pts[0][1]) * d / seg)
        s.route(body, stroke, sw, heads=None, dash=dash, radius=radius)
        if heads in ('end', 'both'):
            (ax, ay), (bx, by) = pts[-2], pts[-1]
            head_wide(bx, by, math.atan2(by - ay, bx - ax), stroke, length)
        if heads in ('start', 'both'):
            (ax, ay), (bx, by) = pts[1], pts[0]
            head_wide(bx, by, math.atan2(by - ay, bx - ax), stroke, length)

    def label(x, yc, txt, size=FS, color=INK, wt='sans', align='left', width=None):
        return text(x, baseline(yc, size), txt, size, color, wt, align, width)

    def card_head(b, title_txt, band_fill, note=None, note_c=MUTED, edge_c=EDGE):
        x, y, w, h = b
        rect(x, y, w, h, WHITE, edge_c, .2, r=.65)
        rect(x + .12, y + .12, w - .24, BAND, band_fill, None, r=.55)
        rect(x + .12, y + .12 + BAND / 2, w - .24, BAND / 2, band_fill, None)
        yc = y + .12 + BAND / 2
        tw = label(x + 1.2, yc, title_txt, TITLE, INK, 'bold')
        if note:
            label(x + w - 1.1, yc, note, FS, note_c, 'bold', 'right', width=w - tw - 3.4)
        return tw

    def node3d(b, d=1.0, edge_c='#A6AEB8'):
        x, y, w, h = b
        s.poly([(x, y), (x + d, y - d), (x + w + d, y - d), (x + w, y)], '#F3F4F6', edge_c, .12)
        s.poly([(x + w, y), (x + w + d, y - d), (x + w + d, y + h - d), (x + w, y + h)],
               '#E5E8EC', edge_c, .12)
        rect(x, y, w, h, WHITE, edge_c, .18, r=.55)

    def badge(x, yc, n, color, r=1.5):
        s.circle(x, yc, r, color)
        label(x, yc, str(n), FS, WHITE, 'bold', 'center')

    def check_mark(x, yc, ok, c=None, k=1.0):
        if ok:
            s.poly([(x - .58 * k, yc + .02 * k), (x - .14 * k, yc + .46 * k), (x + .62 * k, yc - .52 * k)],
                   None, c or ACC, .26, closed=False)
        else:
            s.line(x - .46 * k, yc - .46 * k, x + .46 * k, yc + .46 * k, c or RED, .26)
            s.line(x - .46 * k, yc + .46 * k, x + .46 * k, yc - .46 * k, c or RED, .26)

    def pill_w(txt, wt='bold', pad=.58):
        return measure(txt, FS, wt) + 2 * pad

    def pill(x, yc, txt, fill_c, text_c=WHITE, edge_c=None, pad=.58, wt='bold', dash=None, w=None, h=CHIP_H):
        w = w or pill_w(txt, wt, pad)
        rect(x, yc - h / 2, w, h, fill_c, edge_c, .15 if edge_c else 0, r=.42, dash=dash)
        # Optical upward shift (-0.12 mm) keeps lowercase descenders (j, p, g, y) cleanly inside the border
        label(x + w / 2, yc - .12, txt, FS, text_c, wt, 'center', width=w - .3)
        return w

    def person_icon(x, yc, c='#68707A'):
        s.circle(x, yc - .7, .72, c)
        rect(x - 1.12, yc + .16, 2.24, 1.25, c, None, r=.6)

    def key_icon(x, yc, c=ACC_DK):
        s.circle(x + .5, yc, .46, None, c, .2)
        s.line(x + .96, yc, x + 2.05, yc, c, .2)
        s.line(x + 1.58, yc, x + 1.58, yc + .42, c, .2)
        s.line(x + 1.95, yc, x + 1.95, yc + .42, c, .2)

    def join_icon(x, yc, c=ACC_DK):
        rect(x, yc - .5, .92, 1.0, ACC_PALE, c, .15, r=.14)
        rect(x + 1.18, yc - .5, .92, 1.0, WHITE, c, .15, r=.14)
        s.line(x + .92, yc, x + 1.18, yc, c, .2)

    def share_dots(x, yc, n, col=ACC):
        span = (n - 1) * 1.25
        if n > 1:
            s.line(x - span / 2, yc, x + span / 2, yc, col, .18)
        for i in range(n):
            s.circle(x - span / 2 + i * 1.25, yc, .33, col)

    def sub_title(x, yc, txt, w):
        label(x + .12, yc, txt, SUB, ACC_DK, 'bold', width=w)

    # =========================================================================
    # 1. Top row: data agents (Agent 1, Agent 2, Agent 3, ..., Agent N)
    # =========================================================================
    ag_y, ag_h = 1.1, 8.0
    agents = (
        (2.4, 38.0, 'Agent 1', None, None, 'Jan. electronics revenue?'),
        (43.6, 38.0, 'Agent 2', 'before', 5, 'highest-revenue month?'),
        (85.0, 38.2, 'Agent 3', 'after', 5, 'Sep. revenue vs. last year?'),
        (129.2, 40.4, 'Agent N', 'cutoff', None, 'will this customer churn?'),
    )
    for ax, aw, name, when, step, ask in agents:
        node3d((ax, ag_y, aw, ag_h))
        y1, y2 = ag_y + 2.4, ag_y + 5.85
        person_icon(ax + 2.15, y1)
        label(ax + 4.0, y1, name, SUB, INK, 'bold')
        if when:
            rx = ax + aw - 1.1
            if step is not None:
                badge(rx - 1.25, y1, step, MAINT_C, r=1.25)
                rx -= 3.0
            after = when == 'after'
            label(rx, y1, when, FS, MAINT_DK if after else MUTED, 'bold' if after else 'sans', 'right')
        w_ask = label(ax + 1.2, y2, 'ask:', FS, ACC_DK, 'bold')
        label(ax + 1.2 + w_ask + .7, y2, ask, FS, INK, width=aw - 2.6 - w_ask)

    dots_cx = (85.0 + 38.2 + 1.0 + 129.2) / 2
    for k in (-1, 0, 1):
        s.circle(dots_cx + 1.3 * k, ag_y + ag_h / 2, .36, '#8A919A')

    # =========================================================================
    # 2. MAVRA container (two-row asymmetric bento layout inside H = 90.0 mm)
    # =========================================================================
    my, mh = 12.1, 62.6
    rect(1.2, my, W - 2.4, mh, CONTAINER_BG, CONTAINER_EDGE, .22, r=1.15)
    rect(2.5, my + .7, .66, 2.05, ACC_DK)
    label(3.85, my + 1.72, 'MAVRA', TITLE, ACC_DK, 'bold')

    top_y, top_h = 15.2, 19.0
    bot_y, bot_h = 37.3, 36.7
    mid_gap = (top_y + top_h + bot_y) / 2

    # -------------------------------------------------------------------------
    # (A) Knowledge Extractor (Top-Left, Steps 1-2)
    # -------------------------------------------------------------------------
    EXT = (2.4, top_y, 78.6, top_h)
    px, py, pw, ph = EXT
    card_head(EXT, 'Knowledge Extractor', HEAD_BAND, 'off critical path', LEARN_DK)
    a1_x = 2.4 + 19.0
    route([(a1_x, ag_y + ag_h), (a1_x, py)], LEARN, .28, length=1.5)
    badge(a1_x + 2.8, my + 1.65, 1, LEARN, r=1.42)

    ey0 = py + BAND + .65
    eh0 = py + ph - .65 - ey0

    # Stage 0: Agent 1 trace (SQL + verified answer)
    tr_x, tr_w = px + .95, 35.8
    rect(tr_x, ey0, tr_w, eh0, '#F9FAFB', SUB_EDGE, .15, r=.42)
    rect(tr_x + .1, ey0 + .1, tr_w - .2, 3.05, TOP, None, r=.32)
    rect(tr_x + .1, ey0 + 1.6, tr_w - .2, 1.55, TOP, None)
    label(tr_x + .8, ey0 + 1.62, 'Agent 1 trace', FS, INK, 'bold')
    tr1, tr2 = ey0 + 5.4, ey0 + 9.95
    w_sql = pill(tr_x + .55, tr1, 'SQL', TOP, INK, SUB_EDGE, pad=.44, h=2.85)
    w_ans = pill(tr_x + .55, tr2, 'answer', ACC_PALE, ACC_DK, ACC, pad=.44, h=2.85)
    label(tr_x + 1.02 + w_sql, tr1, '`SUM(net_paid)…2026-01`', FS, INK, width=tr_w - w_sql - 1.35)
    label(tr_x + 1.02 + w_ans, tr2, '`2,754,299.60`', FS, INK, width=tr_w - w_ans - 4.0)
    check_mark(tr_x + tr_w - 1.4, tr2, True, ACC, k=.86)

    # Stage 1: Extract core and period
    s1_x, s1_w = tr_x + tr_w + 1.55, 14.3
    route([(tr_x + tr_w, ey0 + eh0 / 2), (s1_x, ey0 + eh0 / 2)], LEARN, .26, length=1.05)
    rect(s1_x, ey0, s1_w, eh0, WHITE, SUB_EDGE, .15, r=.42)
    rect(s1_x + .1, ey0 + .1, s1_w - .2, 3.05, TOP, None, r=.32)
    rect(s1_x + .1, ey0 + 1.6, s1_w - .2, 1.55, TOP, None)
    label(s1_x + .68, ey0 + 1.62, '1. Extract', FS, INK, 'bold', width=s1_w - 1.05)
    pill(s1_x + .68, tr1, 'core $C$', LEARN_PALE, LEARN_DK, LEARN, w=s1_w - 1.36, h=2.85)
    pill(s1_x + .68, tr2, 'period $\\beta$', WHITE, LEARN_DK, LEARN,
         dash=(.55, .32), w=s1_w - 1.36, h=2.85)

    # Stage 2: Validate G1-G3 & publish rev 0
    s2_x = s1_x + s1_w + 1.55
    s2_w = px + pw - .95 - s2_x
    route([(s1_x + s1_w, ey0 + eh0 / 2), (s2_x, ey0 + eh0 / 2)], LEARN, .26, length=1.05)
    rect(s2_x, ey0, s2_w, eh0, WHITE, SUB_EDGE, .15, r=.42)
    rect(s2_x + .1, ey0 + .1, s2_w - .2, 3.05, TOP, None, r=.32)
    rect(s2_x + .1, ey0 + 1.6, s2_w - .2, 1.55, TOP, None)
    label(s2_x + .75, ey0 + 1.62, '2. Validate', FS, INK, 'bold', width=s2_w - 3.6)
    check_mark(s2_x + s2_w - 1.35, ey0 + 1.62, True, ACC, k=.8)
    gw_tot = sum(pill_w(g, pad=.48) for g in ('G1', 'G2', 'G3')) + 2 * .6
    gx = s2_x + (s2_w - gw_tot) / 2
    for g in ('G1', 'G2', 'G3'):
        gx += pill(gx, ey0 + 5.3, g, ACC_PALE, ACC_DK, ACC, pad=.48, h=2.8) + .6
    oy, oh = ey0 + 7.95, eh0 - 8.4
    rect(s2_x + .5, oy, s2_w - 1.0, oh, LEARN_PALE, LEARN_EDGE, .16, r=.36)
    oc = oy + oh / 2
    w_out = pill(s2_x + .88, oc, 'out', LEARN_DK, WHITE, pad=.38, h=2.65)
    label(s2_x + 1.35 + w_out, oc, 'publish rev 0', FS, LEARN_DK, 'bold', width=s2_w - w_out - 1.8)

    # -------------------------------------------------------------------------
    # (B) Query Executor (Top-Right, Step 4)
    # -------------------------------------------------------------------------
    EXEC = (91.0, top_y, 78.6, top_h)
    ex, ey, ew, eh = EXEC
    card_head(EXEC, 'Query Executor', HEAD_BAND, 'one read-only snapshot', EXEC_DK)

    fx, fy = ex + .95, ey + BAND + .65
    fw, fh = ew - 1.9, ey + eh - .65 - fy
    rect(fx, fy, fw, fh, '#FAF9F7', EXEC_C, .18, r=.44, dash=(.7, .38))
    q_y, q_h = fy + .55, 7.3
    q1_x, q1_w = fx + .7, 29.5
    q2_x = q1_x + q1_w + 1.8
    q2_w = fx + fw - .7 - q2_x
    rect(q1_x, q_y, q1_w, q_h, WHITE, SUB_EDGE, .14, r=.36)
    label(q1_x + .8, q_y + 1.78, '1. Validate checks', FS, INK, 'bold')
    check_mark(q1_x + q1_w - 1.35, q_y + 1.78, True, ACC, k=.8)
    xx = q1_x + .8
    xx += pill(xx, q_y + 5.1, 'cached', ACC_PALE, ACC_DK, ACC, pad=.52, h=2.85) + .65
    pill(xx, q_y + 5.1, 'miss: run', FACE, INK, SUB_EDGE, wt='sans', pad=.52, h=2.85)
    route([(q1_x + q1_w, q_y + q_h / 2), (q2_x, q_y + q_h / 2)], EXEC_C, .26, length=1.12)

    rect(q2_x, q_y, q2_w, q_h, WHITE, SUB_EDGE, .14, r=.36)
    label(q2_x + .8, q_y + 1.78, '2. Bind & compile SQL', FS, INK, 'bold', width=q2_w - 1.2)
    row = q_y + 5.1
    xx = q2_x + .8
    xx += pill(xx, row, 'Metric', ACC_PALE, ACC_DK, ACC, pad=.52, h=2.85) + .55
    xx += pill(xx, row, 'Feature', EXEC_PALE, EXEC_DK, EXEC_C, pad=.52, h=2.85) + .95
    tl_end = q2_x + q2_w - .8 - measure('cutoff', FS, 'bold') - .55
    cut = tl_end - .2
    s.line(xx, row, tl_end, row, SUB_EDGE, .17)
    rect(xx + .2, row - .7, cut - xx - .2, 1.4, MAINT_PALE, MAINT_C, .14, r=.22)
    for f in (.25, .55, .82):
        s.circle(xx + .2 + (cut - xx - .2) * f, row, .23, MAINT_DK)
    s.line(cut, row - 1.08, cut, row + 1.08, EXEC_DK, .28)
    label(cut + .5, row, 'cutoff', FS, MAINT_DK, 'bold')

    ans_y = q_y + q_h + .58
    ans_h = fy + fh - .55 - ans_y
    rect(fx + .7, ans_y, fw - 1.4, ans_h, EXEC_PALE, EXEC_C, .17, r=.38)
    check_mark(fx + 2.2, ans_y + ans_h / 2, True, EXEC_DK, k=.8)
    label(fx + 3.7, ans_y + ans_h / 2, 'Guarded answer / leak-free features', FS, EXEC_DK, 'bold')

    # -------------------------------------------------------------------------
    # (C) Maintenance Manager (Bottom-Left, Steps 5-6 — compact side-by-side rows!)
    # -------------------------------------------------------------------------
    MAINT = (2.4, bot_y, 37.2, bot_h)
    qx, qy, qw, qh = MAINT
    card_head(MAINT, 'Maintenance Manager', HEAD_BAND)
    mx0, mw0 = qx + .95, qw - 1.9
    mmid = qx + qw / 2

    def mstage(sy, sh, num, title, right_note=None, note_c=MUTED, border=SUB_EDGE, bg=WHITE, head=TOP):
        rect(mx0, sy, mw0, sh, bg, border, .16, r=.42)
        rect(mx0 + .1, sy + .1, mw0 - .2, 3.25, head, None, r=.32)
        rect(mx0 + .1, sy + 1.7, mw0 - .2, 1.65, head, None)
        w_n = pill(mx0 + .6, sy + 1.72, str(num), MAINT_C, WHITE, pad=.52, h=2.55)
        tw_s = label(mx0 + 1.2 + w_n, sy + 1.72, title, FS, INK, 'bold')
        if right_note:
            label(mx0 + mw0 - .7, sy + 1.72, right_note, FS, note_c, 'sans', 'right',
                  width=mw0 - w_n - tw_s - 2.4)

    # Stage 1 (2 spacious rows): Prune by version
    ms1_y, ms1_h = qy + BAND + .7, 11.2
    mstage(ms1_y, ms1_h, 1, 'Prune by version')
    mr1, mr2 = ms1_y + 5.25, ms1_y + 9.0
    xx = mx0 + .7
    xx += pill(xx, mr1, '`sales` v0', FACE, MUTED, SUB_EDGE, wt='sans', pad=.48) + .65
    pill(xx, mr1, '`date` v0', FACE, MUTED, SUB_EDGE, wt='sans', pad=.48)
    label(mx0 + mw0 - .7, mr1, 'skip', FS, MUTED, 'sans', 'right')
    pill(mx0 + .7, mr2, '`item` v0$\\rightarrow$v1', AMBER_PALE, EXEC_DK, AMBER, pad=.52)
    label(mx0 + mw0 - .7, mr2, 'changed', FS, EXEC_DK, 'bold', 'right')

    # Stage 2 (1 spacious horizontal row): Shared check -> item.item_id -> dup 17 x
    ms2_y, ms2_h = ms1_y + ms1_h + 1.5, 8.05
    route([(mmid, ms1_y + ms1_h), (mmid, ms2_y)], MAINT_C, .28, length=1.08)
    mstage(ms2_y, ms2_h, 2, 'Shared check', 'once')
    mr_s2 = ms2_y + 5.68
    w_k = pill(mx0 + .7, mr_s2, '`item.item_id`', AMBER_PALE, EXEC_DK, AMBER, wt='sans', pad=.52)
    dup = 'dup `17`'
    dup_w = pill_w(dup, pad=.58) + 2.05
    dx_dup = mx0 + mw0 - .7 - dup_w
    route([(mx0 + .7 + w_k, mr_s2), (dx_dup, mr_s2)], RED, .26, length=1.18)
    rect(dx_dup, mr_s2 - CHIP_H / 2, dup_w, CHIP_H, RED_PALE, RED, .15, r=.42)
    label(dx_dup + .6, mr_s2 - .12, dup, FS, RED, 'bold')
    check_mark(dx_dup + dup_w - 1.1, mr_s2, False, RED, k=.72)

    # Stage 3 (1 spacious horizontal row): Certified repair -> +is_current='Y' -> rev 1
    ms3_y = ms2_y + ms2_h + 1.5
    ms3_h = qy + qh - .7 - ms3_y
    route([(mmid, ms2_y + ms2_h), (mmid, ms3_y)], MAINT_C, .28, length=1.08)
    mstage(ms3_y, ms3_h, 3, 'Certified repair', 'unique', MAINT_DK, MAINT_EDGE, '#F7FAFA', MAINT_PALE)
    mr_s3 = ms3_y + 3.35 + (ms3_h - 3.35) / 2
    w_fix = pill(mx0 + .7, mr_s3, "`+is_current='Y'`", WHITE, MAINT_DK, MAINT_C, wt='sans', pad=.52)
    w_rev = pill_w('rev 1', pad=.56)
    rx_rev = mx0 + mw0 - .7 - w_rev
    route([(mx0 + .7 + w_fix, mr_s3), (rx_rev, mr_s3)], MAINT_C, .26, length=1.18)
    pill(rx_rev, mr_s3, 'rev 1', MAINT_PALE, MAINT_DK, MAINT_C, pad=.56)

    # -------------------------------------------------------------------------
    # (D) Knowledge Cache (Bottom-Right: catalog, shared checks, lookup index)
    # -------------------------------------------------------------------------
    KC = (44.2, bot_y, 125.4, bot_h)
    kx, ky, kw, kh = KC
    rect(kx, ky, kw, kh, WHITE, ACC, .22, r=.65)
    rect(kx, ky, kw, BAND, ACC_DK, None, r=.65)
    rect(kx, ky + BAND / 2, kw, BAND / 2, ACC_DK, None)
    label(kx + 1.35, ky + BAND / 2, 'Knowledge Cache', TITLE, WHITE, 'bold')

    # Step 2: Knowledge Extractor publishes rev 0 straight down into Knowledge Cache
    step2_x = s2_x + s2_w / 2
    route([(step2_x, py + ph), (step2_x, ky)], LEARN, THICK, length=1.42)
    badge(step2_x + 2.65, mid_gap, 2, LEARN, r=1.25)

    # Step 3: Request bus from Agents 2, 3, ..., N drops down central channel to Knowledge Cache
    bus_y = 10.6
    c_a2, c_a3, c_an = 43.6 + 19.0, 85.0 + 19.1, 129.2 + 12.0
    req_x = (px + pw + ex) / 2
    s.line(c_a2, bus_y, c_an, bus_y, ACC, .28)
    for cx in (c_a2, c_a3, c_an):
        s.line(cx, ag_y + ag_h, cx, bus_y, ACC, .26)
    s.line(req_x, bus_y, req_x, 20.6, ACC, .28)
    badge(req_x, 22.5, 3, ACC, r=1.45)
    label(req_x, 25.7, 'lookup', FS, ACC_DK, 'bold', 'center')
    route([(req_x, 27.4), (req_x, ky)], ACC, .28, length=1.5)

    inner_x, inner_r = kx + 1.0, kx + kw - 1.0
    dy = ky + BAND + .65
    box_y = dy + 3.0
    box_b = ky + kh - .72

    # --- Definition catalog ---
    dx, dw = inner_x, 43.8
    sub_title(dx, dy + 1.42, 'Definition catalog', dw)
    cat_y, pitch = box_y, 3.72
    entries = (
        ('join', '`item|sales`', None),
        ('D01', 'Store revenue', 'after coupons'),
        ('D02', 'Store revenue', 'before coupons'),
        ('metric', 'Return rate', None),
        ('feature', '`spend_90d`', None),
    )

    def revisions(yc):
        rx = dx + dw - .7
        badge(rx - 1.2, yc, 6, MAINT_C, r=1.18)
        rx -= 2.85
        rx -= label(rx, yc, '$\\rightarrow$ r1', FS, MAINT_DK, 'bold', 'right') + .45
        badge(rx - 1.2, yc, 2, LEARN, r=1.18)
        rx -= 2.85
        return rx - label(rx, yc, 'r0', FS, LEARN_DK, 'bold', 'right')

    cat_h = 1.05 + pitch * len(entries)
    rect(dx, cat_y, dw, cat_h, FACE, SUB_EDGE, .15, r=.42)
    cat_ys = []
    for i, (kind, name, meta) in enumerate(entries):
        ry = cat_y + .52 + pitch / 2 + i * pitch
        if i % 2 == 1:
            rect(dx + .28, ry - pitch / 2 + .12, dw - .56, pitch - .24, WHITE, None, r=.22)
        if kind in ('D01', 'D02'):
            w_k = pill(dx + .68, ry, kind, ACC_PALE, ACC_DK, ACC, pad=.56)
        elif kind == 'feature':
            w_k = pill(dx + .68, ry, kind, EXEC_PALE, EXEC_DK, EXEC_C, pad=.56)
        else:
            w_k = pill(dx + .68, ry, kind, WHITE, SLATE, SUB_EDGE, pad=.56, wt='sans')
        w_n = label(dx + 1.32 + w_k, ry, name, FS, INK)
        if kind == 'join':
            check_mark(dx + dw - 1.4, ry, True, ACC, k=.76)
            label(dx + dw - 2.6, ry, '$N{:}1$', FS, ACC_DK, 'sans', 'right')
        elif meta:
            label(dx + dw - .7, ry, meta, FS, ACC_DK, 'bold', 'right',
                  width=dw - 2.25 - w_k - w_n)
        cat_ys.append(ry)

    # The electronics-revenue definition m = <A, C, Phi, E>, revised from rev 0 to rev 1
    er_y = cat_y + cat_h + .75
    er_h = box_b - er_y
    rect(dx, er_y, dw, er_h, WHITE, NAVY_EDGE, .18, r=.44)
    rect(dx + .12, er_y + .12, dw - .24, 3.25, ACC_PALE, None, r=.34)
    er_c = er_y + 1.72
    left = revisions(er_c)
    label(dx + .8, er_c, 'Electronics revenue', FS, INK, 'bold', width=left - dx - 1.5)
    tup_c = er_y + 3.35 + (er_h - 3.35) / 2
    tx = dx + .8
    for sym, bg, fg in (('$A$', LEARN_PALE, LEARN_DK), ('$C$', ACC_PALE, ACC_DK),
                        ('$\\Phi$', MAINT_PALE, MAINT_DK), ('$E$', TOP, SLATE)):
        tx += pill(tx, tup_c, sym, bg, fg, fg, w=5.05, h=2.85) + .55
    label(tx + .45, tup_c, 'checks shared', FS, MAINT_DK, 'bold', width=dx + dw - tx - 1.0)

    # Step 6: Maintenance Manager publishes rev 1 horizontally into Knowledge Cache
    s6_y = ms3_y + ms3_h * .58
    route([(qx + qw, s6_y), (kx, s6_y)], MAINT_C, THICK, length=1.48)
    s6_mid = (qx + qw + kx) / 2
    badge(s6_mid, s6_y - 2.45, 6, MAINT_C, r=1.26)
    label(s6_mid, s6_y + 2.25, 'r1', FS, MAINT_DK, 'bold', 'center')

    # --- Shared checks ---
    hx, hw = dx + dw + 2.25, 37.05
    sub_title(hx, dy + 1.42, 'Shared checks', hw)
    rect(hx, box_y, hw, box_b - box_y, NAVY_SOFT, NAVY_EDGE, .17, r=.44)
    rect(hx + .12, box_y + .12, hw - .24, 2.95, '#E9EEF5', None, r=.34)
    hd = box_y + 1.6
    share_x = hx + 22.8
    label(hx + .9, hd, 'check', FS, ACC_DK, 'bold')
    label(share_x, hd, 'shared', FS, ACC_DK, 'bold', 'center')
    label(hx + hw - .9, hd, 'result', FS, ACC_DK, 'bold', 'right')
    rows = (
        ('key', 'sales grain', 3, '@v0', True, None),
        ('join', '`sales`$\\rightarrow$`date`', 3, '@v0', True, None),
        ('join', '`sales`$\\rightarrow$`item`', 2, '@v0,1', True, None),
        ('key', '`item.item_id`', 2, '@v0', True, None),
        ('sub', 'dup `17`', 0, '@v1', False, 6),
        ('sub', "`is_current='Y'`", 0, '@v1', True, 6),
    )
    h_top = box_y + 3.35
    h_pitch = (box_b - .55 - h_top) / len(rows)
    h_ys = [h_top + h_pitch / 2 + i * h_pitch for i in range(len(rows))]

    # Clean L-shaped tree stem completely outside the red and green sub-row boxes
    stem_x = hx + 1.4
    sub_box_x = hx + 2.45
    s.line(stem_x, h_ys[3] + .95, stem_x, h_ys[5], SUB_EDGE, .19)
    for ry_sub in (h_ys[4], h_ys[5]):
        s.line(stem_x, ry_sub, sub_box_x, ry_sub, SUB_EDGE, .19)

    sub_box_h = 3.18
    for i, (kind, txt, n, ver, ok, step) in enumerate(rows):
        ry = h_ys[i]
        if step == 6:
            band = (sub_box_x, ry - sub_box_h / 2, hw - (sub_box_x - hx) - .65, sub_box_h)
            rect(*band, RED_PALE if not ok else MAINT_PALE, RED_EDGE if not ok else MAINT_EDGE, .14, r=.32)
            tx = sub_box_x + .6
            key_icon(tx, ry, MAINT_DK if ok else RED)
            tx += 2.5
        else:
            if i % 2 == 1:
                rect(hx + .5, ry - (h_pitch - .55) / 2, hw - 1.0, h_pitch - .55, WHITE, None, r=.22)
            tx = hx + .9
            (key_icon if kind == 'key' else join_icon)(tx, ry, ACC_DK)
            tx += 2.6
        label(tx, ry - (.08 if step else 0), txt, FS, INK if ok else RED, 'bold' if step else 'sans',
              width=share_x - 2.0 - tx if n else hw - 9.6 - (tx - hx))
        if n:
            share_dots(share_x, ry, n)
        if step:
            badge(hx + hw - 2.1, ry, step, MAINT_C, r=1.16)
            check_mark(hx + hw - 4.6, ry, ok, MAINT_DK if ok else RED, k=.76)
            label(hx + hw - 5.8, ry, ver, FS, MAINT_DK if ok else RED, 'bold', 'right')
        else:
            check_mark(hx + hw - 1.8, ry, True, ACC, k=.76)
            label(hx + hw - 3.1, ry, ver, FS, MUTED, 'sans', 'right')

    # Catalog -> checks references (terminating cleanly on hx outer border) and join reuse
    gut1, gut2 = dx + dw + .6, dx + dw + 1.15
    join_gx = (qx + qw + kx) / 2
    route([(dx, cat_ys[0]), (join_gx, cat_ys[0]), (join_gx, py + ph)],
          ACC, .25, dash=(.55, .32), length=1.35, radius=.3)
    route([(dx + dw, cat_ys[1]), (gut1, cat_ys[1]), (gut1, h_ys[1]), (hx, h_ys[1])],
          REF, .22, length=.95, radius=.28)
    route([(dx + dw, tup_c), (gut2, tup_c), (gut2, h_ys[3]), (hx, h_ys[3])],
          REF, .22, length=.95, radius=.28)

    # Query Executor reads cached definitions and check results from Knowledge Cache
    h_read_x = hx + hw * .48
    route([(h_read_x, ky), (h_read_x, ey + eh)], REF, .28, dash=(.56, .34), length=1.35)
    label(h_read_x - 1.35, mid_gap, 'read cache', FS, REF, 'bold', 'right')

    # --- Semantic lookup index ---
    sx = hx + hw + 2.0
    sw = inner_r - sx
    sub_title(sx, dy + 1.42, 'Semantic lookup index', sw)
    rect(sx, box_y, sw, box_b - box_y, NAVY_SOFT, NAVY_EDGE, .17, r=.44)

    t_y, t_h = box_y + .85, 10.65
    t1_x, t1_w = sx + .8, 18.25
    t2_x = t1_x + t1_w + 1.45
    t2_w = sx + sw - .8 - t2_x
    rect(t1_x, t_y, t1_w, t_h, WHITE, SUB_EDGE, .15, r=.42)
    label(t1_x + t1_w / 2, t_y + 1.85, '1. Alias, recall', FS, ACC_DK, 'bold', 'center', width=t1_w - .3)
    vcx, vcy = t1_x + 4.05, t_y + 6.65
    s.circle(vcx, vcy, 2.5, WHITE, NAVY_EDGE, .16)
    s.circle(vcx, vcy, 1.62, ACC_PALE, NAVY_EDGE, .13)
    s.circle(vcx - .15, vcy, .4, EXEC_C)
    for ddx, ddy, col in ((-.78, -.63, ACC), (.76, -.54, ACC), (.54, .7, ACC),
                          (-1.72, 1.15, '#B0BAC6'), (1.82, .24, '#B0BAC6')):
        s.circle(vcx + ddx, vcy + ddy, .27, col)
    for j, tag in enumerate(('D01', 'D02')):
        pill(t1_x + 7.8, t_y + 4.95 + j * 3.5, tag, ACC_PALE, ACC_DK, ACC, w=t1_w - 8.5, h=2.8)
    route([(t1_x + t1_w, t_y + t_h / 2), (t2_x, t_y + t_h / 2)], ACC, .26, length=1.02)

    rect(t2_x, t_y, t2_w, t_h, WHITE, SUB_EDGE, .15, r=.42)
    label(t2_x + t2_w / 2, t_y + 1.85, '2. Scorer $\\times 3$', FS, ACC_DK, 'bold', 'center', width=t2_w - .3)
    st_y = t_y + 6.75
    for off in (.55, .28, 0.0):
        rect(t2_x + .75 + off, st_y - 1.45 - off * .38, t2_w - 2.2, 2.9, WHITE, ACC, .14, r=.28)
    label(t2_x + .75 + (t2_w - 2.2) / 2, st_y, 'encoder', FS, INK, 'bold', 'center', width=t2_w - 2.4)

    # Score bar with the .1/.9 thresholds
    sp_y = t_y + t_h + 2.6
    bar_x, bar_w, bar_h = sx + .8, sw - 1.6, 2.9
    w_miss, w_ref = bar_w * .17, bar_w * .46
    w_hit = bar_w - w_miss - w_ref
    rect(bar_x, sp_y - bar_h / 2, w_miss, bar_h, '#DFE3E8', None, r=.28)
    rect(bar_x + w_miss, sp_y - bar_h / 2, w_ref, bar_h, AMBER_PALE, None)
    rect(bar_x + w_miss + w_ref, sp_y - bar_h / 2, w_hit, bar_h, ACC, None, r=.28)
    rect(bar_x, sp_y - bar_h / 2, bar_w, bar_h, None, SUB_EDGE, .15, r=.28)
    for xt in (bar_x + w_miss, bar_x + w_miss + w_ref):
        s.line(xt, sp_y - bar_h / 2 - .25, xt, sp_y + bar_h / 2 + .25, INK, .2)
    label(bar_x + w_miss / 2, sp_y, '<.1', FS, MUTED, 'bold', 'center', width=w_miss)
    label(bar_x + w_miss + w_ref / 2, sp_y, '.1  Refer  .9', FS, EXEC_DK, 'bold', 'center', width=w_ref)
    x_ge = bar_x + w_miss + w_ref
    label(x_ge + w_hit / 2, sp_y, '$\\geq$.9', FS, WHITE, 'bold', 'center', width=w_hit)

    # Hit goes up to Query Executor (Step 4); Diffs/Refer/Miss go back to agent
    dec_y = sp_y + bar_h / 2 + 2.6
    dec_h = box_b - .72 - dec_y
    b1_x, b1_w = sx + .8, 12.9
    b2_x = b1_x + b1_w + .8
    b2_w = sx + sw - .8 - b2_x
    hit1_x, hitn_x = x_ge + w_hit * .3, x_ge + w_hit * .78
    miss_x, ref_x = b2_x + 1.8, x_ge - 1.35
    route([(hit1_x, sp_y + bar_h / 2), (hit1_x, dec_y - 1.32), (b1_x + b1_w / 2, dec_y - 1.32),
           (b1_x + b1_w / 2, dec_y)], ACC, .24, length=1.02, radius=.25)
    route([(bar_x + w_miss / 2, sp_y + bar_h / 2), (bar_x + w_miss / 2, sp_y + bar_h / 2 + .8),
           (miss_x, sp_y + bar_h / 2 + .8), (miss_x, dec_y)], SLATE, .21, dash=(.4, .3),
          length=.98, radius=.2)
    route([(ref_x, sp_y + bar_h / 2), (ref_x, dec_y)], AMBER, .24, length=1.02)
    route([(hitn_x, sp_y + bar_h / 2), (hitn_x, dec_y)], AMBER, .24, length=1.02)

    rect(b1_x, dec_y, b1_w, dec_h, ACC_PALE, ACC, .18, r=.42)
    label(b1_x + b1_w / 2, dec_y + dec_h * .32, 'Hit', SUB, ACC_DK, 'bold', 'center')
    label(b1_x + b1_w / 2, dec_y + dec_h * .72, 'to executor', FS, ACC_DK, 'sans', 'center', width=b1_w - .3)
    rect(b2_x, dec_y, b2_w, dec_h, AMBER_PALE, AMBER, .17, r=.42)
    label(b2_x + b2_w / 2, dec_y + dec_h * .32, 'Diffs / Refer / Miss', FS, EXEC_DK, 'bold', 'center',
          width=b2_w - .3)
    label(b2_x + b2_w / 2, dec_y + dec_h * .72, 'back to agent', FS, MUTED, 'sans', 'center', width=b2_w - .3)

    # Step 4: Hit routes up the dedicated gutter between Shared checks and Lookup index into Query Executor
    hit_gx = hx + hw + 1.0
    route([(b1_x, dec_y + dec_h / 2), (hit_gx, dec_y + dec_h / 2), (hit_gx, ey + eh)],
          EXEC_C, .28, length=1.45, radius=.35)
    badge(hit_gx + 2.55, mid_gap, 4, EXEC_C, r=1.25)

    # Top return path: Query Executor sends guarded answers straight up to Agents
    ans_top_x = 156.6
    route([(ans_top_x, ey), (ans_top_x, ag_y + ag_h)], EXEC_C, .3, length=1.5)
    label(ans_top_x + 1.45, (ag_y + ag_h + my) / 2, 'results', FS, EXEC_DK, 'bold')

    # Outer right lane (x = 175.4): Diffs/Refer/Miss back to the agent row
    ret_amb_x = 175.4
    amb_y = dec_y + dec_h / 2
    route([(b2_x + b2_w, amb_y), (ret_amb_x, amb_y),
           (ret_amb_x, ag_y + ag_h / 2), (129.2 + 40.4 + 1.0, ag_y + ag_h / 2)],
          AMBER, .25, dash=(.55, .35), length=1.4, radius=.4)

    # =========================================================================
    # 3. Bottom band: DB writes (Step 5) and the database
    # =========================================================================
    db_y, db_h = 78.5, 11.0
    tx0, ty0, tw0, th0 = 2.4, db_y + .3, 21.6, db_h - .7
    for off in (.85, .42, 0.0):
        rect(tx0 + off, ty0 - off, tw0 - .85, th0, WHITE, '#A6AEB8', .14, r=.45)
    label(tx0 + 1.2, ty0 + 2.75, 'DB writes', TITLE, INK, 'bold')
    upd_y = ty0 + 6.35
    label(tx0 + 1.2, upd_y, 'update `item`', FS, MAINT_DK, 'bold')

    bx, by, bw, bh = 28.8, db_y, 146.0, db_h
    s.poly([(bx, by), (bx + 1, by - 1), (bx + bw + 1, by - 1), (bx + bw, by)], '#F3F4F6', '#A6AEB8', .12)
    s.poly([(bx + bw, by), (bx + bw + 1, by - 1), (bx + bw + 1, by + bh - 1), (bx + bw, by + bh)],
           '#E5E8EC', '#A6AEB8', .12)
    rect(bx, by, bw, bh, FACE, '#A6AEB8', .18, r=.55)
    label(bx + 1.3, by + 2.25, 'Database', TITLE, INK, 'bold')
    pill(bx + 1.3, by + 5.35, 'table versions', WHITE, MAINT_DK, MAINT_C, wt='sans', pad=.58, h=2.75)

    ctop, ch = by + .72, bh - 1.44
    ix, iw = bx + 23.2, 44.0
    rect(ix, ctop, iw, ch, WHITE, EXEC_EDGE, .18, r=.4)
    rect(ix + .12, ctop + .12, iw - .24, 2.95, AMBER_PALE, None, r=.3)
    label(ix + .85, ctop + 1.58, '`item`', FS, INK, 'bold')
    badge(ix + iw - 13.8, ctop + 1.58, 5, MAINT_C, r=1.18)
    label(ix + iw - .85, ctop + 1.58, 'v0 $\\rightarrow$ v1', FS, EXEC_DK, 'bold', 'right')
    label(ix + .85, ctop + 4.75, "`17 'Electronics' 'Y'`", FS, INK)
    label(ix + iw - .85, ctop + 4.75, 'current', FS, MUTED, 'sans', 'right')
    rect(ix + .45, ctop + 6.25, iw - .9, ch - 6.6, AMBER_PALE, None, r=.24)
    label(ix + .85, ctop + 7.85, "`17 'Electronics' 'N'`", FS, INK)
    label(ix + iw - .85, ctop + 7.85, 'new row', FS, EXEC_DK, 'bold', 'right')

    # Step 5 bent polyline: from 'update item' across into Database's lower lane directly to `item`
    jog_x = (tx0 + tw0 - .42 + bx) / 2
    item_in_y = ctop + 7.85
    route([(tx0 + tw0 - .42, upd_y), (jog_x, upd_y), (jog_x, item_in_y), (ix, item_in_y)],
          MAINT_C, .46, length=1.6, radius=.45)
    badge(jog_x, upd_y - 2.75, 5, MAINT_C, r=1.32)

    for tx_c, tw_c, name in ((ix + iw + 1.2, 17.0, '`sales`'), (ix + iw + 19.4, 15.0, '`date`')):
        rect(tx_c, ctop, tw_c, ch, WHITE, SUB_EDGE, .14, r=.4)
        rect(tx_c + .12, ctop + .12, tw_c - .24, 2.95, TOP, None, r=.3)
        label(tx_c + .75, ctop + 1.58, name, FS, INK, 'bold')
        label(tx_c + tw_c - .7, ctop + 1.58, 'v0', FS, MUTED, 'sans', 'right')
        for r_i in range(2):
            rect(tx_c + .75, ctop + 4.3 + r_i * 2.0, tw_c - 1.5, .9, '#E1E4E8', None, r=.2)

    sn_x, sn_w = 131.6, 42.2
    rect(sn_x, ctop, sn_w, ch, WHITE, None, r=.42)
    rect(sn_x + .12, ctop + .12, sn_w - .24, 2.95, EXEC_PALE, None, r=.32)
    rect(sn_x, ctop, sn_w, ch, None, EXEC_C, .2, r=.42, dash=(.78, .42))
    label(sn_x + .9, ctop + 1.58, 'snapshot', FS, EXEC_DK, 'bold')
    label(sn_x + sn_w - .9, ctop + 1.58, 'read-only', FS, EXEC_DK, 'sans', 'right')
    mini_w = (sn_w - 2.0 - 1.4) / 3
    for k_m in range(3):
        mx = sn_x + 1.0 + k_m * (mini_w + .7)
        rect(mx, ctop + 3.7, mini_w, ch - 4.3, FACE, SUB_EDGE, .12, r=.25)
        rect(mx + .1, ctop + 3.8, mini_w - .2, 1.1, '#EFEAE2', None, r=.18)
        for r_j in range(2):
            rect(mx + .65, ctop + 5.6 + r_j * 1.35, mini_w - 1.3, .6, '#DCD8D0', None, r=.15)

    # =========================================================================
    # 4. Database interaction arrows
    # =========================================================================
    gap_c = (my + mh + by - 1) / 2
    m_db_x = 36.6
    route([(m_db_x, qy + qh), (m_db_x, by)], MAINT_C, .36, heads='both', dash=(.72, .4), length=1.38)
    label(m_db_x + 1.65, gap_c, 'versions, check results', FS, MAINT_DK, 'bold')

    # Dedicated inner right channel (x = 172.5): Query Executor <-> Database snapshot
    db_chan_x = 172.5
    db_exit_y = fy + fh * .48
    rect(db_chan_x - .7, amb_y - .55, 1.4, 1.1, CONTAINER_BG)
    route([(fx + fw, db_exit_y), (db_chan_x, db_exit_y), (db_chan_x, ctop)],
          EXEC_C, .42, heads='both', dash=(.82, .42), length=1.55, radius=.5)
    label(db_chan_x - 1.65, gap_c, 'compiled SQL $\\leftrightarrow$ rows', FS, EXEC_DK, 'bold', 'right')


if __name__ == '__main__':
    for path in style.build(sys.modules[__name__]):
        print(path)
