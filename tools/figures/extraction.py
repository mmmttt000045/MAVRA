r"""Figure 4: graph-based agent knowledge extraction (steps 1-2), single column.

Drawn at print size (84.6 mm wide, placed at 0.98 columnwidth): panel titles print at 8.5 pt, every label at
7.5 pt, the code of the (a) trace and of E/(c) values at 6.5 pt, and the C rows' SQL and canonical forms at 6.0 pt
(the three-column C rows only fit the column at that size). Labels the Section 4.2 text already gives (panel
notes, the BadPath row, JoinPath losses that Phi's baselines repeat, the AST notes, the G1/G2 criteria) are left
to the text.

(a) the LLM agent <-> DBMS exchange (a ring with the session's five DBMS calls: list_tables, describe x3, run_sql),
    the session trace, the one statement its derivation reads (r1), and the verified N:1 joins probing r1 cached;
(b) m^(0) = <A, C, Phi, E>. C is the advisor-approved row layout, one row per line of r1, split into two boxed
    steps: the raw line (from (a), not stored) -> [LLM box] the core field the constrained LLM assigns it (agg, T_fact,
    J, t, and the WHERE split: f_biz kept, beta_src lifted) -> [AST box] the canonical form the deterministic pass
    gives it (qualify_aliases resolves aliases; qualify_owned_filter keeps the literal; join keys bind to the verified
    edge; the period becomes the unbound P_per). In the LLM box a tick marks f_biz (kept in C) and scissors mark
    beta_src, a parameter cut out of C (below a faint dashed line); a sparkle on A marks it as written by the same
    call. Phi is the part of the shared dependency graph that publishing m^(0) inserts.
(c) the three admission gates, compact (G1-G3 on one row); the recompile check rejects a lossy LLM draft.
Right rail (red), the cross-session closed loop, taken only on failure: a draft failing a gate is stored as Candidate
(never served), as is an extraction whose LLM output is still malformed after two tries; either way this session is
given up and the metric is relearned from the next verified session. A published m^(0) does not loop back. Gate
failures are not re-prompted with their reason.
Only extraction-time state is drawn: no later write, no maintenance (Figs. 4 and 5 own those).

Every value is a recorded one (paper names: sales/item/date for store_sales/item/date_dim, 2026 for 2001):
  trace      exp/workload-characterization/*/trace.jsonl, task M5-L1: list_tables, describe x3,
             one run_sql (r1), final_answer 2754299.60 with derivation "r1"
  JoinPath   join:item|sales N:1, loss 0.0; join:date|sales N:1, loss 0.010305 (10,305 of 10^6 sales rows
             have a NULL date key; describe_table null_ratio)
  grain      (item_id, ticket): 47 published M5 sessions use it, as do the store-revenue definitions (M1), so
             grain_check() gives D01 and m^(0) the same KeyUnique{sales, [item_id, ticket], no filter} node;
             filters item: category = 'Electronics'
  G3 reject  exp/maintenance-guards/binding-report.json, class g7_rejected, def M5:
             'G7: result 13532799.00 != expected 2754299.6' (drafts whose f_biz lost the category filter)
"""
import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import style  # noqa: E402
from vecfig import PT, measure  # noqa: E402

NAME = 'extraction'
LANGS = ('en',)
W = style.COLUMN

# The PDF is placed at 0.98 \columnwidth (241.1475 pt); sizes below are what prints.
K = 0.98 * 241.1475 * 25.4 / 72 / W


def P(pt):
    return pt / K


TITLE, F, CODE, CROW = P(8.5), P(7.5), P(6.5), P(6.0)
BAND = 4.2                                        # panel title band
A_H, C_HEAD, C_PITCH, E_H = 3.6, 3.0, 2.75, 3.6
C_H = C_HEAD + 6 * C_PITCH + .7
PHI_HEAD, PHI_PITCH = 3.0, 3.3
PHI_H = PHI_HEAD + 1.6 + 4 * PHI_PITCH + 1.9
HA = BAND + 17.3
HB = BAND + A_H + C_H + PHI_H + E_H + .2
HC = BAND + 10.5
GAP = 3.0
H = .5 + HA + GAP + HB + GAP + HC + .5
L, R = .6, W - 4.6               # the rail right of R carries the cross-session closed loop
X0, X1 = 1.7, R - 1.1
LOOP_BG, LOOP_EDGE = '#FBF4F4', '#E3C3C3'      # the failure loop's rail

INK, MUTED, FAINT = '#1F2328', '#596068', '#9AA2AB'
CARD_EDGE, SUB_EDGE, RULE, HAIR = '#737B84', '#B6BEC7', '#D3D8DE', '#E4E8EC'
HEAD_BAND, SOFT_BG, WHITE = '#ECEFF3', '#F6F7F9', '#FFFFFF'
SLATE = '#4E5D6C'
ACC, ACC_DK, ACC_PALE, ACC_EDGE = '#24416B', '#1B3254', '#E9EEF6', '#9EB1CC'
STR_C, STR_DK, STR_PALE, STR_EDGE = '#56636F', '#36414D', '#EEF1F4', '#AAB4BF'      # tables, joins, checks
OLD_EDGE = '#A9B2BC'                                                                # graph parts already present
BIZ_C, BIZ_DK = '#8A683B', '#5E4427'                                                # business filter f_biz, A
BETA_C = '#6A5F86'
RED, RED_PALE = '#942B2B', '#F7EDED'


def draw(s, lang):
    # ---------------------------------------------------------------- helpers
    def label(x, yc, txt, size=F, color=INK, wt='sans', align='left', width=None):
        return s.text(x, yc + .34 * size * PT, txt, size, color, wt, align, width)

    def badge(x, yc, n, color=ACC, r=1.45):
        s.circle(x, yc, r, color)
        label(x, yc, str(n), F, WHITE, 'bold', 'center')

    def cond(x, yc, i, color=SLATE, r=1.08):
        s.circle(x, yc, r, color)
        label(x, yc, str(i), F, WHITE, 'bold', 'center')

    def tick(x, yc, ok=True, color=None, k=.8, sw=.26):
        c = color or (ACC if ok else RED)
        if ok:
            s.poly([(x - .62 * k, yc), (x - .15 * k, yc + .5 * k), (x + .65 * k, yc - .55 * k)], None, c, sw, closed=False)
        else:
            s.line(x - .5 * k, yc - .5 * k, x + .5 * k, yc + .5 * k, c, sw)
            s.line(x - .5 * k, yc + .5 * k, x + .5 * k, yc - .5 * k, c, sw)

    def disc(x, yc, ok, r=.95):
        s.circle(x, yc, r, ACC if ok else RED)
        tick(x, yc, ok, WHITE, k=.68, sw=.26)

    def key_icon(x, yc, color=INK, k=.9, sw=.18):
        r = .4 * k
        s.circle(x + r, yc, r, None, color, sw)
        x1 = x + 2 * r
        s.line(x1, yc, x1 + 1.3 * k, yc, color, sw)
        for t in (.75, 1.15):
            s.line(x1 + t * k, yc, x1 + t * k, yc + .42 * k, color, sw)
        return 2 * r + 1.3 * k

    def gauge(x, yc, frac, w=2.6, h=1.0, color=STR_C):
        """Loss gauge: measured baseline b_phi (filled) and the eps margin (pale); red beyond."""
        y0 = yc - h / 2
        tol = .28 * w
        fill = frac * w * 18                  # 1.03% drawn at ~0.5 mm: visible, below the margin
        s.rect(x, y0, w, h, WHITE, None)
        s.rect(x + fill + tol, y0, w - fill - tol, h, RED_PALE, None)
        s.rect(x + fill, y0, tol, h, '#DCE1E6', None)
        if fill:
            s.rect(x, y0, fill, h, color, None)
        s.rect(x, y0, w, h, None, CARD_EDGE, .1)
        return w

    def scissors(x, yc, color, k=.8):
        """Cut mark for a predicate lifted out of the core."""
        s.circle(x + .3 * k, yc - .38 * k, .27 * k, None, color, .15)
        s.circle(x + .3 * k, yc + .38 * k, .27 * k, None, color, .15)
        s.line(x + .52 * k, yc - .24 * k, x + 1.75 * k, yc + .42 * k, color, .18)
        s.line(x + .52 * k, yc + .24 * k, x + 1.75 * k, yc - .42 * k, color, .18)
        return 1.85 * k

    def sparkle(cx, cy, r=.9, color=ACC):
        pts = []
        for k in range(8):
            a = math.pi / 4 * k - math.pi / 2
            rr = r if k % 2 == 0 else .3 * r
            pts.append((cx + rr * math.cos(a), cy + rr * math.sin(a)))
        s.poly(pts, color, None)

    def arc(cx, cy, rx, ry, t0, t1, n=28):
        """Points of an elliptical arc on the page (y down), angles in degrees."""
        return [(cx + rx * math.cos(math.radians(t0 + (t1 - t0) * i / n)),
                 cy + ry * math.sin(math.radians(t0 + (t1 - t0) * i / n))) for i in range(n + 1)]

    def arc_arrow(cx, cy, rx, ry, t0, t1, color, sw=.22, length=.8):
        """Elliptical arc from t0 to t1 with an arrowhead at t1; the stroke stops inside the head."""
        span = math.radians(abs(t1 - t0)) * (rx + ry) / 2
        cut = (t1 - t0) * min(.45, .7 * length / span)
        s.poly(arc(cx, cy, rx, ry, t0, t1 - cut), None, color, sw, closed=False)
        a = math.radians(t1)
        sgn = 1 if t1 > t0 else -1
        dx, dy = -rx * math.sin(a) * sgn, ry * math.cos(a) * sgn
        s.head(cx + rx * math.cos(a), cy + ry * math.sin(a), math.atan2(dy, dx), color, length=length)

    def agent_glyph(cx, cy, color=ACC, k=1.0):
        """Fig. 2's agent: head over shoulders."""
        s.circle(cx, cy - .62 * k, .5 * k, color)
        s.poly(arc(cx, cy + .95 * k, .95 * k, 1.0 * k, 180, 360, 20), color, None)

    def db_glyph(cx, cy, w=2.4, h=2.3, color=STR_C):
        rx, ry = w / 2, .38
        y0, y1 = cy - h / 2 + ry, cy + h / 2 - ry
        body = [(cx - rx, y0), (cx - rx, y1)] + arc(cx, y1, rx, ry, 180, 0, 20) + [(cx + rx, y0)]
        s.poly(body, STR_PALE, color, .17)
        s.poly(arc(cx, y0, rx, ry, 0, 360, 32), WHITE, color, .17)
        s.poly(arc(cx, (y0 + y1) / 2, rx, ry, 180, 0, 20), None, color, .13, closed=False)

    def vlabel(xc, y, txt, size, color, wt='sans', align='center'):
        """Label reading bottom to top, centred on the vertical line x = xc, anchored at y."""
        c = s.c
        c.saveState()
        c.translate(*s._xy(xc + .34 * size * PT, y))
        c.rotate(90)
        w = s.text(0, s.H, txt, size, color, wt, align)
        c.restoreState()
        return w

    def card(y, h, title, n=None):
        s.rect(L, y, R - L, h, WHITE, CARD_EDGE, .18, r=.55)
        s.rect(L + .1, y + .1, R - L - .2, BAND, HEAD_BAND, None, r=.45)
        s.rect(L + .1, y + .1 + BAND / 2, R - L - .2, BAND / 2, HEAD_BAND, None)
        s.line(L, y + BAND + .1, R, y + BAND + .1, RULE, .14)
        x = 1.7
        if n is not None:
            badge(2.75, y + .1 + BAND / 2, n)
            x = 4.9
        label(x, y + .1 + BAND / 2, title, TITLE, INK, 'bold', width=R - 1 - x)
        return y + BAND + .1

    XC = (L + R) / 2

    def down(y0, y1, color=CARD_EDGE):
        s.route([(XC, y0), (XC, y1)], color, .22, length=1.0)

    # ================================================================ (a)
    ya = .5
    top = card(ya, HA, '(a) Lineage and join probing', 1)
    # LLM agent <-> DBMS: the multi-turn exploration the trace records ------------------------------------
    ICW = 13.6
    ix = X0 + ICW / 2
    agent_glyph(ix, top + 2.0, ACC, 1.1)
    label(ix, top + 4.6, 'LLM agent', F, ACC_DK, 'bold', 'center', width=ICW)
    yr_c = top + 8.6
    arc_arrow(ix, yr_c, 1.75, 1.75, 255, 105, ACC)           # down the left: tool calls (SQL, schema requests)
    arc_arrow(ix, yr_c, 1.75, 1.75, 75, -75, STR_C)          # up the right: rows and schemas back
    label(ix, yr_c, r'$\times 5$', F, MUTED, 'sans', 'center')
    db_glyph(ix, top + 12.9, 2.8, 2.6)
    label(ix, top + 15.6, 'DBMS', F, STR_DK, 'bold', 'center')
    s.line(X0 + ICW + .2, top + .7, X0 + ICW + .2, ya + HA - .7, HAIR, .14)
    XA = X0 + ICW + .9
    # trace -----------------------------------------------------------------
    yq = top + 2.0
    s.rect(XA, yq - 1.25, 2.5, 2.5, ACC, None, r=.4)
    label(XA + 1.25, yq - .1, '$q$', F, WHITE, 'sans', 'center')
    q_end = XA + 3.2 + label(XA + 3.2, yq, '“Jan. 2026 electronics revenue?”', F, INK)
    ys = [top + 5.4, top + 8.4, top + 11.4, top + 15.6]   # the answer row sits lower so its lineage arrow reads
    tx = XA + .8
    calls = ['`list_tables`', r'`describe`$\,\times 3$', '`run_sql`', '`final_answer`']
    for i, (call, yc) in enumerate(zip(calls, ys)):
        live = i >= 2
        label(tx, yc, f'`{i + 1}`', CODE, FAINT, 'sans', 'center')
        label(tx + 1.6, yc, call, CODE, INK if live else FAINT)
    x = tx + 1.6 + measure('`final_answer`', CODE) + .9
    x += label(x, ys[3], '`2,754,299.60`', CODE, INK, 'bold') + .7
    x += label(x, ys[3], '=', F, MUTED) + .7
    chip_x, chip_w, chip_h = x, 4.2, 2.3

    def r1chip(yc):
        s.rect(chip_x, yc - chip_h / 2, chip_w, chip_h, ACC_PALE, ACC_EDGE, .15, r=.35)
        label(chip_x + chip_w / 2, yc, '`r1`', CODE, ACC_DK, 'bold', 'center')
    r1chip(ys[2])
    r1chip(ys[3])
    lx0 = tx + 1.6 + measure('`run_sql`', CODE) + .8
    s.line(lx0, ys[2], chip_x - .6, ys[2], RULE, .15, dash=(.25, .45))
    s.route([(chip_x + chip_w / 2, ys[3] - chip_h / 2), (chip_x + chip_w / 2, ys[2] + chip_h / 2)], ACC, .22,
            length=.8)
    label(chip_x + chip_w + .65, (ys[2] + ys[3]) / 2, 'lineage', F, ACC_DK, 'sans', 'left')
    # pruned probes: schema only, not read by the derivation
    bx = tx + 1.6 + measure(r'`describe`$\,\times 3$', CODE) + 1.3
    s.poly([(bx, ys[0] - 1.0), (bx + .5, ys[0] - 1.0), (bx + .5, ys[1] + 1.0), (bx, ys[1] + 1.0)], None, FAINT, .15,
           closed=False)
    label(bx + 1.2, (ys[0] + ys[1]) / 2, 'pruned', F, FAINT)

    # JoinPath cache (top right): the verified N:1 edges r1 joins on (their losses are Phi's baselines) -----
    jw = 22.0
    jx, jy, jh = X1 - jw, top + .3, 8.0
    assert q_end < jx - 1.2, (q_end, jx)
    s.rect(jx, jy, jw, jh, SOFT_BG, SUB_EDGE, .15, r=.45)
    label(jx + .9, jy + 1.7, 'JoinPath', F, STR_DK, 'bold')
    s.line(jx + .6, jy + 3.25, jx + jw - .6, jy + 3.25, HAIR, .12)
    for k, yc in (('`item|sales`', jy + 4.75), ('`date|sales`', jy + 6.95)):
        label(jx + .9, yc, k, CODE, INK)
        label(jx + jw - 2.6, yc, '$N{:}1$', F, STR_DK, 'sans', 'right')
        tick(jx + jw - 1.4, yc, True, STR_DK, k=.7)
    # r1's joins are probed inside the DBMS; only the verdicts leave it
    jcx = jx + jw / 2
    s.route([(chip_x + chip_w, ys[2]), (jcx, ys[2]), (jcx, jy + jh)], STR_C, .2, length=.9, dash=(.5, .3), radius=.5)
    pj = (chip_x + chip_w + jcx) / 2
    label(pj, ys[2] - 1.85, 'probe joins', F, STR_DK, 'sans', 'center')
    assert pj + measure('probe joins', F) / 2 < jcx - .5 and ys[2] - 2.9 > jy + jh

    # ================================================================ bridge
    ya_end = ya + HA
    yb = ya_end + GAP
    down(ya_end, yb)
    ym = (ya_end + yb) / 2
    wl = label(XC - 1.3, ym, 'constrained LLM', F, MUTED, align='right')
    sparkle(XC - 2.6 - wl, ym, .85)
    assert XC - 3.6 - wl > X0
    label(XC + 1.3, ym, 'on `r1`, schemas, JoinPath', F, MUTED, width=X1 - XC - 1.3)

    # ================================================================ (b)
    top = card(yb, HB, r'(b) Definition $m^{(0)} = \langle A,\, C,\, \Phi,\, E\rangle$')
    rail = X0 + 2.8           # letter rail on the left
    cx0 = rail + .6

    def layer(y0, y1, letter, color):
        label(X0 + 1.35, (y0 + y1) / 2, letter, TITLE, color, 'bold', 'center')
        s.line(rail, y0 + .5, rail, y1 - .5, HAIR, .14)

    # A: the business attributes the same constrained LLM call writes --------------------------------------
    yA0, yA1 = top, top + A_H
    layer(yA0, yA1, '$A$', BIZ_C)
    yc = (yA0 + yA1) / 2
    sparkle(cx0 + .9, yc, .7)
    x = cx0 + 2.1
    attrs = ('revenue', 'store', 'Electronics', 'net paid', 'sale date')
    for i, val in enumerate(attrs):
        if i:
            x += label(x, yc, ' · ', F, MUTED)
        x += label(x, yc, val, F, BIZ_DK if val == 'Electronics' else INK, 'bold')
    assert x < X1, x
    s.line(X0, yA1, X1, yA1, HAIR, .14)

    # C: each line of r1 -> the field the LLM assigns it -> the canonical form the AST pass gives it -------------
    yC0, yC1 = yA1, yA1 + C_H
    yhC = yC0 + 1.6                                   # column heads
    sql = [
        ([('SELECT ', SLATE), ('SUM(s.net_paid)', INK)], '$\\mathrm{agg}$', INK, [('`SUM(sales.net_paid)`', INK)]),
        ([('FROM ', SLATE), ('sales', STR_DK), (' s', SLATE)], '$T_{\\mathrm{fact}}$', STR_DK,
         [('`sales`', STR_DK), ('key', None), ('`(item_id, ticket)`', INK)]),
        ([('JOIN ', SLATE), ('item', STR_DK), (' i', SLATE)], '$J$', STR_DK, [('`join:item|sales`', STR_DK)]),
        ([('JOIN ', SLATE), ('date', STR_DK), (' d', SLATE)], '$t$', STR_DK, [('`join:date|sales`', STR_DK)]),
        ([('WHERE ', SLATE), ("i.category='Electronics'", BIZ_DK)], '$f_{\\mathrm{biz}}$', BIZ_C,
         [('`item.`', INK), ("`category='Electronics'`", BIZ_DK)]),
        ([('  AND ', SLATE), ('d.year=2026 AND d.month=1', BETA_C)], '$\\beta_{\\mathrm{src}}$', BETA_C,
         [('`2026-01`', BETA_C), ('lifted', None)]),
    ]
    yl = [yC0 + C_HEAD + C_PITCH / 2 + .1 + C_PITCH * i for i in range(len(sql))]
    code_x = cx0 + .2
    code_w = max(sum(measure(f'`{txt}`', CROW) for txt, _ in segs) for segs, *_ in sql)
    cb_r = code_x + code_w + .45                      # right edge of the raw-SQL box
    llm_x0 = cb_r + .5
    llm_x1 = llm_x0 + 8.6                             # the LLM step: which field each line is
    ast_x0, ast_x1 = llm_x1 + .9, X1 + .3             # the AST step: its canonical form
    tag_c = (llm_x0 + llm_x1) / 2
    note_x = ast_x0 + .6
    yb0, yb1 = yC0 + .4, yC1 - .35
    s.rect(code_x - .45, yhC + 1.3, cb_r - code_x + .45, yb1 - yhC - 1.3, SOFT_BG, None, r=.35)
    s.rect(llm_x0, yb0, llm_x1 - llm_x0, yb1 - yb0, ACC_PALE, ACC, .22, r=.45)
    s.rect(ast_x0, yb0, ast_x1 - ast_x0, yb1 - yb0, WHITE, STR_EDGE, .18, r=.45)
    label(code_x, yhC, 'r1 from (a), not stored', F, MUTED, width=cb_r - code_x)
    sparkle(llm_x0 + 1.35, yhC, .75)
    label(llm_x0 + 2.4, yhC, 'LLM', F, ACC_DK, 'bold', width=llm_x1 - llm_x0 - 2.6)
    s.route([(llm_x1 + .15, yhC), (ast_x0 - .15, yhC)], ACC, .18, length=.5)
    label(note_x, yhC, 'AST canonicalizer', F, STR_DK, 'bold', width=ast_x1 - note_x - .3)
    for x0_, x1_ in ((llm_x0, llm_x1), (ast_x0, ast_x1)):
        s.line(x0_ + .4, yhC + 1.3, x1_ - .4, yhC + 1.3, HAIR, .14)
    for (segs, tag, tcol, note), yc in zip(sql, yl):
        x = code_x
        for txt, col in segs:
            x += label(x, yc, f'`{txt}`', CROW, col)
        s.line(x + .5, yc, llm_x0 - .3, yc, HAIR, .14, dash=(.35, .3))
        if 'biz' in tag:
            tick(llm_x0 + 1.35, yc, True, BIZ_DK, k=.62, sw=.22)
            label(tag_c + .9, yc, tag, F, tcol, 'sans', 'center')
        elif 'beta' in tag:
            scissors(llm_x0 + .55, yc, BETA_C)
            label(tag_c + .9, yc, tag, F, tcol, 'sans', 'center')
        else:
            label(tag_c, yc, tag, F, tcol, 'sans', 'center')
        x = note_x
        for txt, col in note:
            if txt == 'key':
                x += .45
                x += key_icon(x, yc, STR_DK, k=.8) + .45
            elif txt == 'lifted':
                x += .5
                x += label(x, yc, r'$\to$', F, MUTED) + .5
                x += label(x, yc, r'unbound $P_{\mathrm{per}}$', F, BETA_C, 'bold')
            else:
                x += label(x, yc, txt, CROW, col)
        assert x < ast_x1 - .3, (tag, x, ast_x1)
    y_cut = (yl[4] + yl[5]) / 2 + .05
    s.line(code_x - .3, y_cut, ast_x1 - .3, y_cut, '#C9CED5', .12, dash=(.3, .35))
    s.rect(code_x + measure('`  AND `', CROW) - .25, yl[5] - 1.05, measure('`d.year=2026 AND d.month=1`', CROW) + .5,
           2.1, None, BETA_C, .15, r=.3, dash=(.45, .3))
    layer(yC0, yC1, '$C$', STR_DK)
    s.line(X0, yC1, X1, yC1, HAIR, .14)

    # Phi: publishing m^(0) inserts its checks into the shared dependency graph ---------------------------
    # tables (joined N:1 as in J) -> checks (hung on the table or join edge they derive from) -> definitions.
    # D01 store revenue was already in the graph; (1), (4), (5) have the same signatures and are reused.
    yP0, yP1 = yC1, yC1 + PHI_H
    yH = yP0 + 1.6
    yr = [yP0 + PHI_HEAD + 1.6 + PHI_PITCH * i for i in range(5)]   # item, item-sales edge, sales, sales-date, date
    layer(yP0, yP1, r'$\Phi$', STR_DK)
    x_t, tw, th = 11.6, 11.0, 2.6                     # tables
    x_k, kw, kh = 29.6, 14.2, 2.5                     # checks
    # legend (right of the heads row): what publishing m^(0) adds vs. what was there
    lg = X1 - (measure(r'added by $m^{(0)}$', F) + measure('existing', F) + 2 * 3.0 + 2.0)
    s.line(lg, yH, lg + 2.4, yH, ACC, .32)
    lg += 3.0 + label(lg + 3.0, yH, r'added by $m^{(0)}$', F, ACC_DK) + 2.0
    s.line(lg, yH, lg + 2.4, yH, OLD_EDGE, .24)
    label(lg + 3.0, yH, 'existing', F, MUTED)

    def table(yc, name):
        s.rect(x_t - tw / 2, yc - th / 2, tw, th, WHITE, STR_EDGE, .17, r=.4)
        s.rect(x_t - tw / 2, yc - th / 2, 1.1, th, STR_C, None, r=.35)
        s.rect(x_t - tw / 2 + .55, yc - th / 2, .55, th, STR_C, None)
        label(x_t - tw / 2 + 1.75, yc, f'`{name}`', F, STR_DK, 'bold', width=tw - 2.0)

    def crow_v(x, y, d, color, sw=.17, spread=.66, length=1.15):
        for dx in (-spread, 0, spread):
            s.line(x, y + d * length, x + dx, y, color, sw)

    for yc, name in ((yr[0], 'item'), (yr[2], 'sales'), (yr[4], 'date')):
        table(yc, name)
    # the JoinPath edges probed in (a) (C's join graph); crow's foot on the many side (sales)
    for y_dim, y_fact, ymid in ((yr[0], yr[2], yr[1]), (yr[4], yr[2], yr[3])):
        d = 1 if y_dim < y_fact else -1          # direction from the dimension towards sales
        ya_, yb_ = y_dim + d * th / 2, y_fact - d * th / 2
        s.line(x_t, ya_, x_t, yb_, STR_C, .24)
        crow_v(x_t, yb_, -d, STR_C)
        s.line(x_t - .66, ya_ + d * .7, x_t + .66, ya_ + d * .7, STR_C, .17)
        s.circle(x_t, ymid, .38, STR_C)
        label(x_t - 1.0, ymid, '$N{:}1$', F, MUTED, 'sans', 'right')
    assert x_t - 1.0 - measure('$N{:}1$', F) > cx0 - .2
    # checks: id, row, kind, baseline, from (table node or join edge), new node
    checks = [
        (2, 0, 'key', 'dup 0', 'node', True),
        (3, 1, 'loss', '0.00%', 'edge', True),
        (1, 2, 'key', 'dup 0', 'node', False),
        (5, 3, 'loss', '1.03%', 'edge', False),
        (4, 4, 'key', 'dup 0', 'node', False),
    ]
    for cid, row, kind, val, frm, new in checks:
        yc = yr[row]
        x_from = x_t + tw / 2 if frm == 'node' else x_t + .38
        s.line(x_from, yc, x_k - kw / 2, yc, ACC if new else OLD_EDGE, .28 if new else .19)
    # definitions and the check -> definition edges (drawn before the nodes so they tuck under them)
    er_w = measure(r'$m^{(0)}$  electronics revenue', F, 'bold') + 2.2
    d1_w = measure('`D01` store revenue', F) + 2.2
    er_x0, d1_x0 = X1 - er_w, X1 - d1_w
    er_y, d1_y = (yr[0] + yr[2]) / 2 + .3, yr[4] - .2

    def edge(y0, x1, y1, color, sw):
        x0 = x_k + kw / 2
        k = (x1 - x0) * .45
        s.curve((x0, y0), (x0 + k, y0), (x1 - k, y1), (x1, y1), color, sw)
    for cid, row, kind, val, frm, new in checks:
        if not new:
            edge(yr[row], d1_x0, d1_y + (row - 3) * .45, OLD_EDGE, .19)
    for cid, row, kind, val, frm, new in checks:
        edge(yr[row], er_x0, er_y + (row - 2) * .42, ACC, .28)
    for cid, row, kind, val, frm, new in checks:
        yc = yr[row]
        x0k = x_k - kw / 2
        if new:
            s.rect(x0k, yc - kh / 2, kw, kh, WHITE, ACC, .28, r=1.2)
        else:
            s.rect(x0k, yc - kh / 2, kw, kh, SOFT_BG, OLD_EDGE, .17, r=1.2)
        cond(x0k + 1.25, yc, cid, color=ACC if new else SLATE)
        gx = x0k + 2.75
        if kind == 'key':
            key_icon(gx, yc, STR_DK, k=.82)
        else:
            gauge(gx, yc, 0.010305 if val == '1.03%' else 0.0, w=2.2, h=.95)
        label(x_k + kw / 2 - .6, yc, val, F, INK, align='right')
    assert x_k + kw / 2 < er_x0 - 6.0, (x_k + kw / 2, er_x0)
    s.rect(er_x0, er_y - 1.5, er_w, 3.0, ACC, None, r=.7)
    label(er_x0 + er_w / 2, er_y, r'$m^{(0)}$  electronics revenue', F, WHITE, 'bold', 'center')
    s.rect(d1_x0, d1_y - 1.35, d1_w, 2.7, SOFT_BG, OLD_EDGE, .17, r=.7)
    label(d1_x0 + d1_w / 2, d1_y, '`D01` store revenue', F, SLATE, 'sans', 'center')
    s.line(X0, yP1, X1, yP1, HAIR, .14)

    # E: provenance evidence ----------------------------------------------------------------------------
    yE0, yE1 = yP1, yP1 + E_H
    layer(yE0, yE1, '$E$', SLATE)
    yc = (yE0 + yE1) / 2
    x = cx0 + .2
    x += label(x, yc, r'$a_{\mathrm{src}}$', F, MUTED) + .6
    x += label(x, yc, '`2,754,299.60`', CODE, INK) + 2.2
    x += label(x, yc, r'$v_{\mathrm{src}}$', F, MUTED) + .6
    x += label(x, yc, '`@v0`', CODE, INK) + 2.2
    x += label(x, yc, 'months', F, MUTED) + .8
    for i in range(8):          # every month of the series; the source month is one bucket among them
        src_b = i == 5
        s.rect(x, yc - .9, 1.0, 1.8, ACC if src_b else ACC_PALE, None if src_b else ACC_EDGE, .1, r=.2)
        x += 1.25
    x += .75 + label(x + .75, yc, '(', F, MUTED) + .2
    s.rect(x, yc - .55, .85, 1.1, ACC, None, r=.15)
    x += 1.45 + label(x + 1.45, yc, '`26-01`', CODE, ACC_DK) + .15
    x += label(x, yc, ')', F, MUTED)
    assert x < X1, x
    yb_end = yb + HB
    assert abs(yE1 + .1 - yb_end) < 1e-6

    # ================================================================ (c)
    yc0 = yb_end + GAP
    down(yb_end, yc0)
    top = card(yc0, HC, r'(c) Admission gates on $D_{\mathrm{src}}$', 2)

    def gate_tag(x, yc, gid):
        s.rect(x, yc - 1.25, 3.8, 2.5, ACC, None, r=.35)
        label(x + 1.9, yc, gid, F, WHITE, 'bold', 'center')
        return 3.8

    g1 = top + 1.95
    x = X0
    for gid, name, ok in (('G1', 'Lineage', True), ('G2', 'Structure', True), ('G3', 'Recompile', None)):
        x += gate_tag(x, g1, gid) + .7
        x += label(x, g1, name, F, INK, 'bold') + .5
        if ok:
            tick(x + .55, g1, True)
            x += 1.6
        x += 2.6
    rb = [g1 + 3.3, g1 + 6.6]
    bx0 = X0 + 10.5
    scale = 17.0 / 13.5328
    w_ok, w_bad = 2.7543 * scale, 13.5328 * scale
    label(bx0 - .8, rb[0], r'$C$', F, ACC_DK, 'sans', 'right')
    s.rect(bx0, rb[0] - .75, w_ok, 1.5, ACC, None, r=.22)
    label(bx0 + w_ok + .8, rb[0], r'`2,754,299.60` $= a_{\mathrm{src}}$', CODE, ACC_DK)
    assert bx0 - .8 - measure(r'$C \setminus f_{\mathrm{biz}}$', F) > X0 - .2
    label(bx0 - .8, rb[1], r'$C \setminus f_{\mathrm{biz}}$', F, RED, 'sans', 'right')
    s.rect(bx0, rb[1] - .75, w_bad, 1.5, RED, None, r=.22)
    label(bx0 + w_ok + (w_bad - w_ok) / 2, rb[1], r'$4.9\times$', F, WHITE, 'bold', 'center')
    xv = bx0 + w_bad + .8 + label(bx0 + w_bad + .8, rb[1], '`13,532,799.00`', CODE, RED)
    s.line(bx0 + w_ok, rb[0] - 1.1, bx0 + w_ok, rb[1] + 1.1, ACC_DK, .16, dash=(.4, .28))
    vx = X1 - 21.6
    assert xv < vx - 1.4, (xv, vx)
    disc(vx, rb[0], True)
    label(vx + 1.5, rb[0], r'publish $m^{(0)}$', F, ACC_DK, 'bold')
    disc(vx, rb[1], False)
    xr = vx + 1.5 + label(vx + 1.5, rb[1], 'reject LLM draft', F, RED, 'bold')
    assert xr < X1 + .4, xr
    assert rb[1] + 1.3 < yc0 + HC
    assert abs(yc0 + HC - (H - .5)) < 1e-6

    # ================================================================ repeat learning on failure (right rail)
    # only failures go back: a rejected draft (or LLM output still malformed after two tries) gives up this session,
    # and the next verified session relearns the metric; a published m^(0) never loops back
    y_in = ya + .1 + BAND / 2                         # enters (a) at its title band
    xb0, xb1 = R + .5, W - .3
    s.rect(xb0, y_in - 1.45, xb1 - xb0, rb[1] + 1.45 - (y_in - 1.45), LOOP_BG, LOOP_EDGE, .12, r=1.0)
    x_f = xb0 + 1.0
    s.route([(xr + .6, rb[1]), (x_f, rb[1]), (x_f, y_in), (R + .05, y_in)], RED, .24, radius=.8, length=1.0,
            dash=(.55, .32))
    xt_ = xb0 + 2.55
    vlabel(xt_, (rb[1] + y_in) / 2, 'Repeat learning', F, RED, 'bold', 'center')
    assert xt_ + .34 * F * PT < xb1 - .1


if __name__ == '__main__':
    for path in style.build(sys.modules[__name__]):
        print(path)
