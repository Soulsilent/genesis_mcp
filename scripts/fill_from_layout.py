#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Genesis 版式填充：按参照层里的"标记矩形对"，把源层模板块逐份复制到目标层。

这是什么
--------
一个做好的"块"（源层，例如 s2）已经在另一层（参照层，例如 s1）里被摆放了 N 份。
每份的摆放位置和旋转角度，由块里的一对 0.6×0.3 mm 标记矩形决定：
  * 两个标记矩形中心相距约 1.8 mm，它们的连线方向 = 这一份的旋转；
  * 连线中点 = 这一份的定位点。
于是不需要人工量角度：从参照层找出所有标记对，算出每份的旋转+平移，
把模板块的每条线/弧/面按这个变换算一遍，就得到整层的填充命令。

流程（全部在 Genesis 进程内完成，单位 mm）
------------------------------------------
INFO 导出参照层、源层 FEATURES → 找标记矩形 → 枚举标记对得到候选变换 →
用"模板线中点是否落在参照层线段上"评分（≥min_score 且最大偏差 ≤max_dev 才收）→
弹窗预览 → display_layer/work_layer/affected_layer 切到目标层 → 逐条执行 →
弹出统计（成功/失败/直方图/耗时）并把结果 JSON 写到 %TEMP%\\genesis_fill_report.json。

安全边界（硬性的）
------------------
  * 只往目标层写；源层、参照层、目标层三者必须互不相同，否则直接拒绝；
  * 只允许 add_line / add_arc / add_surf_* 这些"造图形"的命令，
    任何 save_job / close_job / 删除 / 回滚类命令都会被拒绝执行；
  * 写入前先核对工作层确实是目标层，对不上就一条都不写；
  * 单条命令失败只记录、不中断，最后的报告照样写出。

运行方式
--------
1) GUI（在 Genesis 里）：直接 script_run 这个文件，按弹窗填参数、确认预览。
2) 无界面（自动化/回归测试）：命令行加 --auto，或设环境变量 GENESIS_FILL_AUTO=1；
   此时用默认参数或命令行参数直接执行，不弹任何对话框。
       fill_from_layout.py --auto --source s2 --layout s1 --target s3
       fill_from_layout.py --auto --job 123 --step orig --source s2 --layout s1 --target s3
3) 纯离线自测（不需要 Genesis、不连机）：
       python fill_from_layout.py --selftest
   用仓库里的 _features_s1.json / _features_s2.json 重算，断言 16 份、1392 条命令，
   且第一份命令与 _fill_plan.json 逐字节一致。这是这条流程的回归闸门。

Python 3.8 兼容（Genesis 自带的就是 3.8）；只依赖标准库。
"""
import json
import math
import os
import re
import sys
import tempfile
import time
import traceback

# tkinter 只在 GUI 路径上必需：--selftest / --auto 可能在没有 tk 的解释器里跑，
# 所以这里降级而不是让整个脚本 import 失败。
try:
    import tkinter as tk
    from tkinter import messagebox, ttk
except Exception:                                      # pragma: no cover
    tk = None
    messagebox = None
    ttk = None

# Genesis 有两套封装：新的是 GenesisPy3，老的是 Genesis。优先前者，退回后者。
try:
    import GenesisPy3
except ImportError:
    GenesisPy3 = None
try:
    import Genesis
except ImportError:
    Genesis = None

TITLE = 'Genesis 版式填充'
UNITS = 'mm'

# ---------------------------------------------------------------------------
# 常量：每个数值为什么取这个值
# ---------------------------------------------------------------------------
# 标记矩形的名义尺寸。真几何是 0.6000125 这种（制图时的取整误差），
# 所以比较时必须带容差；0.02 mm 远小于任何"另一个矩形"的差异，不会误判。
DEFAULT_RECT_MM = (0.6, 0.3)
RECT_TOL_MM = 0.02

# 两个标记中心的间距。名义 1.8 mm，实测 1.79999~1.80001。
# 容差 ±0.10 mm 是当初验证过的窗口：既能容忍制图误差，又能排除"跨份配对"
# （不同份之间至少隔一个块宽，远大于 2 mm）。
DEFAULT_PITCH_MM = 1.8
PAIR_TOL_MM = 0.10

# 评分门槛：模板 63 条线的中点，必须有 ≥99% 落在参照层线段 0.15 mm 以内，
# 且最远的那条不超过 0.01 mm。0.15 mm 是"两条线算同一条"的宽松上限，
# 0.01 mm 是收紧后的实际偏差——18 份实测最大 2.3e-5 mm，余量很大。
DEFAULT_MIN_SCORE = 0.99
DEFAULT_MAX_DEV_MM = 0.01
MID_TOL_MM = 0.15

# 精修迭代次数。3 次足够收敛（第 4 次变化 < 1e-9 mm），再多只是浪费。
REFINE_ITERATIONS = 3
# 精修时"这条模板线落在哪条参照线上"的判定：距离、长度、方向三重门槛。
# 只卡距离会把邻近的平行线配错，长度和方向是免费的额外证据。
MATCH_MAX_MM = 0.05
MATCH_LENGTH_TOL_MM = 0.005
MATCH_DIRECTION_MIN_COS = 0.99999

# 弧和面的复核容差：弧要求起点/终点/圆心都对上，面要求中心和各顶点都对上。
# 这一关专门用来否掉 180° 配反的候选（那种候选线能过 85.7%，但弧/面对不上）。
COORD_TOL_MM = 0.02
SURFACE_CENTER_TOL_MM = 0.05

# 最近线段查询的网格边长。2 mm 与标记间距同量级：一次查询最多看几格。
CELL_MM = 2.0

# 允许出现在填充命令里的动词白名单 / 绝对禁止的动词黑名单。
ALLOWED_VERBS = frozenset([
    'add_line', 'add_arc',
    'add_surf_strt', 'add_surf_poly_strt', 'add_surf_poly_seg',
    'add_surf_poly_end', 'add_surf_end',
])
FORBIDDEN_VERBS = frozenset([
    'save_job', 'close_job', 'open_job', 'delete_feature', 'delete_layer',
    'rollback', 'undo', 'reset', 'copy_layer', 'change_layer',
])

# 失败明细最多在弹窗里列这么多条，其余只留在 JSON 报告里。
MAX_FAIL_DETAIL = 10

REPORT_NAME = 'genesis_fill_report.json'

# GUI 开关。--auto（或 GENESIS_FILL_AUTO=1）时关掉，所有弹窗降级成标准输出。
UI_ENABLED = True


# ---------------------------------------------------------------------------
# 数字 / 几何小工具
# ---------------------------------------------------------------------------
def fmt7(value):
    """7 位小数、绝不出科学计数法；-0.0000000 归一成 0.0000000。

    COM 命令里的坐标只能是定点小数：'%g' 会把 1e-05 写成 1e-05，
    Genesis 直接报 8007 Field does not exist，所以全程只用这一个格式化入口。
    """
    text = '%.7f' % (value,)
    if text == '-0.0000000':
        text = '0.0000000'
    return text


def rotate(point, deg):
    a = math.radians(deg)
    c, s = math.cos(a), math.sin(a)
    return (point[0] * c - point[1] * s, point[0] * s + point[1] * c)


def apply_transform(point, deg, translation):
    q = rotate(point, deg)
    return (q[0] + translation[0], q[1] + translation[1])


def norm_deg(deg):
    """把角度归一化到 (-180, 180]，报告里不会出现 720 度这种数。"""
    value = math.fmod(deg, 360.0)
    if value <= -180.0:
        value += 360.0
    elif value > 180.0:
        value -= 360.0
    return value


def point_segment_distance(point, ax, ay, bx, by):
    dx, dy = bx - ax, by - ay
    l2 = dx * dx + dy * dy
    if l2 <= 0.0:
        return math.hypot(point[0] - ax, point[1] - ay)
    u = ((point[0] - ax) * dx + (point[1] - ay) * dy) / l2
    if u < 0.0:
        u = 0.0
    elif u > 1.0:
        u = 1.0
    return math.hypot(point[0] - (ax + u * dx), point[1] - (ay + u * dy))


def unique_points(feature):
    """面记录的顶点：去掉与首点重合的收尾点，得到真正的角点列表。"""
    pts = [(float(x), float(y)) for x, y in feature['p']]
    if len(pts) > 1 and pts[0] == pts[-1]:
        pts = pts[:-1]
    return pts


def bbox_center(points):
    """包围盒中心。

    对中心对称的矩形来说，包围盒中心 == 真中心，而且它随旋转不变
    （用"顶点平均值"在顶点采样不均时会偏），所以标记中心用它。
    """
    xs = [p[0] for p in points]
    ys = [p[1] for p in points]
    return ((min(xs) + max(xs)) / 2.0, (min(ys) + max(ys)) / 2.0)


def rect_sides(points):
    """4 顶点矩形的两条边长（对边取平均，返回升序）。

    为什么不量包围盒：块转过 7° 以后，0.6×0.3 的包围盒会变成 0.6162×0.3338，
    按包围盒筛标记会在旋转份上直接漏掉。边长是旋转不变量。
    """
    edges = []
    for index in range(4):
        x1, y1 = points[index]
        x2, y2 = points[(index + 1) % 4]
        edges.append(math.hypot(x2 - x1, y2 - y1))
    return sorted([(edges[0] + edges[2]) / 2.0, (edges[1] + edges[3]) / 2.0])


class SegmentGrid(object):
    """参照层线段的均匀网格，用来回答"这个点最近的线段是哪条、多远"。

    63 条模板线 × 1444 条参照线 × 十几次迭代如果硬扫是几千万次距离计算；
    上了网格以后每次查询只看几个格子。
    """

    def __init__(self, segments, cell=CELL_MM):
        self.segments = segments
        self.cell = cell if cell > 0 else 1.0
        self.grid = {}
        for index, (ax, ay, bx, by) in enumerate(segments):
            for cx in range(int(math.floor(min(ax, bx) / self.cell)),
                            int(math.floor(max(ax, bx) / self.cell)) + 1):
                for cy in range(int(math.floor(min(ay, by) / self.cell)),
                                int(math.floor(max(ay, by) / self.cell)) + 1):
                    self.grid.setdefault((cx, cy), []).append(index)

    def nearest(self, point, max_ring=8):
        """返回 (距离, 线段下标)；搜不到时返回 (inf, -1)。"""
        cell = self.cell
        cx = int(math.floor(point[0] / cell))
        cy = int(math.floor(point[1] / cell))
        best = float('inf')
        best_index = -1
        for ring in range(0, max_ring + 1):
            for gx in range(cx - ring, cx + ring + 1):
                for gy in range(cy - ring, cy + ring + 1):
                    if max(abs(gx - cx), abs(gy - cy)) != ring:
                        continue
                    for index in self.grid.get((gx, gy), ()):
                        ax, ay, bx, by = self.segments[index]
                        d = point_segment_distance(point, ax, ay, bx, by)
                        if d < best:
                            best, best_index = d, index
            # 更外一圈的格子离查询点至少还有 ring*cell，已经不可能更近
            if best <= ring * cell:
                break
        return best, best_index


# ---------------------------------------------------------------------------
# FEATURES 导出与解析
# ---------------------------------------------------------------------------
# Genesis 的 FEATURES 文本长这样（-o feat_index 时每条记录前面多一个 "#序号  "）：
#     ### Layer - s2 features data ###
#     #167  #L 78.21688 4.28242 79.291965 4.2823675 r3 P 0
#     #186  #A xs ys xe ye xc yc r3 P 0 N
#     #226  #S P 0
#     #     #OB 76.866885 4.3624875 I
#     #     #OS 76.266885 4.3625175
#     #     #OE
# 不带 -o feat_index 时记录没有序号前缀，直接是 "#L"/"#A"/"#S"/"#OB"/"#OS"/"#OE"，
# 两种都要能读（序号前缀是可选的，第二个 '#' 也是可选的）。
RECORD_RE = re.compile(r'^#\s*(?:(\d+)\s+)?#?(L|A|S|OB|OS|OE)\b\s*(.*)$')


def parse_features(lines, counters=None):
    """把 FEATURES 文本解析成 [{i,k,p,sym,pol,cw}]。

    只认 #L/#A/#S/#OB/#OS/#OE；解析不了的记录跳过并计数，
    避免一行脏数据把整层当成"没有标记"。
    """
    features = []
    current = None
    for raw in lines:
        text = raw.strip()
        if not text:
            continue
        match = RECORD_RE.match(text)
        if not match:
            continue
        index = int(match.group(1)) if match.group(1) else 0
        kind = match.group(2)
        parts = match.group(3).split()
        try:
            if kind == 'L':
                if len(parts) < 6:
                    raise ValueError('line record too short')
                xs, ys, xe, ye = (float(parts[i]) for i in (0, 1, 2, 3))
                features.append({'i': index, 'k': 'line', 'p': [[xs, ys], [xe, ye]],
                                 'sym': parts[4], 'pol': parts[5]})
                current = None
            elif kind == 'A':
                if len(parts) < 8:
                    raise ValueError('arc record too short')
                xs, ys, xe, ye, xc, yc = (float(parts[i]) for i in (0, 1, 2, 3, 4, 5))
                features.append({'i': index, 'k': 'arc',
                                 'p': [[xs, ys], [xe, ye], [xc, yc]],
                                 'sym': parts[6], 'pol': parts[7],
                                 'cw': parts[9] if len(parts) > 9 else 'N'})
                current = None
            elif kind == 'S':
                current = {'i': index, 'k': 'surface', 'p': [],
                           'pol': parts[0] if parts else 'P'}
                features.append(current)
            elif kind in ('OB', 'OS'):
                if current is not None and len(parts) >= 2:
                    current['p'].append([float(parts[0]), float(parts[1])])
            else:                                       # OE：面结束
                current = None
        except Exception:
            current = None
            if counters is not None:
                counters['bad_records'] = counters.get('bad_records', 0) + 1
    # 没有顶点的面记录（#S 后面没有 OB/OS）不算图形
    return [feature for feature in features if feature.get('p')]


def temp_path(name):
    base = os.environ.get('TEMP') or tempfile.gettempdir()
    return os.path.join(base, name)


def safe_name(text):
    return re.sub(r'[^A-Za-z0-9_-]', '_', str(text))


def export_features(g, job, step, layer, counters=None):
    """导出一层 FEATURES 并读回文本行。

    优先用封装的 INFO(kwargs) 形式（GenesisPy3 那套），STATUS 不为 0 或文件没生成
    就退回 g.COM('info,...')。两条路都必须确认文件真的存在：否则解析出空层，
    现场表现就是"找不到标记"，很难查。
    """
    out_file = temp_path('genesis_fill_%s_%s_%s_%d.txt'
                         % (safe_name(job), safe_name(step), safe_name(layer), os.getpid()))
    if os.path.exists(out_file):
        try:
            os.remove(out_file)
        except OSError:
            pass
    entity_path = '%s/%s/%s' % (job, step, layer)
    ok = False
    if callable(getattr(g, 'INFO', None)):
        try:
            g.INFO(units=UNITS, entity_type='layer', entity_path=entity_path,
                   data_type='FEATURES', options='feat_index', out_file=out_file)
            ok = str(getattr(g, 'STATUS', '')) == '0' and os.path.exists(out_file)
        except Exception:
            ok = False
    if not ok:
        if os.path.exists(out_file):
            try:
                os.remove(out_file)
            except OSError:
                pass
        args = '-t layer -e %s -d FEATURES -o feat_index' % entity_path
        g.COM('info,out_file=%s,units=mm,args=%s' % (out_file, args))
        if str(getattr(g, 'STATUS', '')) != '0':
            raise RuntimeError('INFO 导出 FEATURES 失败（STATUS=%s）：%s'
                               % (getattr(g, 'STATUS', '?'), entity_path))
        if not os.path.exists(out_file):
            raise RuntimeError('INFO 没有生成文件：%s' % out_file)
    with open(out_file, 'r', encoding='utf-8', errors='ignore') as stream:
        lines = stream.read().splitlines()
    if counters is not None:
        counters.setdefault('dump_files', {})[layer] = out_file
    return lines


def layer_counts(features):
    counts = {'line': 0, 'arc': 0, 'surface': 0}
    for feature in features:
        counts[feature['k']] = counts.get(feature['k'], 0) + 1
    counts['total'] = len(features)
    return counts


# ---------------------------------------------------------------------------
# 标记矩形：找出来、配对、算出候选变换
# ---------------------------------------------------------------------------
def find_markers(features, rect_mm=DEFAULT_RECT_MM, tol=RECT_TOL_MM):
    """挑出"标记矩形"：4 个角点、边长等于配置的矩形尺寸。

    顺序 = 层内记录顺序，所以下标在报告里是可复现的。
    """
    want = sorted((float(rect_mm[0]), float(rect_mm[1])))
    markers = []
    for position, feature in enumerate(features):
        if feature['k'] != 'surface':
            continue
        try:
            pts = unique_points(feature)
        except Exception:
            continue
        if len(pts) != 4:
            continue
        sides = rect_sides(pts)
        if abs(sides[0] - want[0]) > tol or abs(sides[1] - want[1]) > tol:
            continue
        markers.append({'pos': position, 'center': bbox_center(pts), 'pts': pts,
                        'sides': sides})
    return markers


def template_reference(markers):
    """模板块自己的标记对：两个标记，按 x 排序定方向。

    返回 (vref, midref, ref_angle)。块的"朝向"就是这两个中心的连线方向；
    参照层里某一对连线转了多少度，这一份就转了多少度。
    """
    if len(markers) != 2:
        raise RuntimeError('源层必须正好有 2 个标记矩形，实际找到 %d 个。'
                           '请确认源层是"一个块"，或调整矩形尺寸参数。' % len(markers))
    first, second = sorted(markers, key=lambda m: (m['center'][0], m['center'][1]))
    vx = second['center'][0] - first['center'][0]
    vy = second['center'][1] - first['center'][1]
    mid = ((first['center'][0] + second['center'][0]) / 2.0,
           (first['center'][1] + second['center'][1]) / 2.0)
    return (vx, vy), mid, math.degrees(math.atan2(vy, vx))


def candidate_transforms(markers, vref, midref, ref_angle, pitch, pair_tol=PAIR_TOL_MM):
    """枚举标记对，给出每个候选的 (旋转, 平移)。

    注意枚举的是"有序对"：同一对标记的两个方向各产生一个候选，
    方向反了就是转了 180°，它的评分/弧面复核会把它刷掉——这是有意的，
    宁可多算一个候选，也不要靠"x 小的在左"这类假设去猜方向。
    """
    candidates = []
    for i, a in enumerate(markers):
        for j, b in enumerate(markers):
            if i == j:
                continue
            dist = math.hypot(b['center'][0] - a['center'][0],
                              b['center'][1] - a['center'][1])
            if abs(dist - pitch) > pair_tol:
                continue
            angle = math.degrees(math.atan2(b['center'][1] - a['center'][1],
                                            b['center'][0] - a['center'][0]))
            deg = angle - ref_angle
            mid = ((a['center'][0] + b['center'][0]) / 2.0,
                   (a['center'][1] + b['center'][1]) / 2.0)
            rotated = rotate(midref, deg)
            candidates.append({
                'markers': (i, j),
                'pair_centers': (a['center'], b['center']),
                'pair_distance_mm': dist,
                'rotation_deg': deg,
                'translation': (mid[0] - rotated[0], mid[1] - rotated[1]),
            })
    return candidates


# ---------------------------------------------------------------------------
# 评分与精修
# ---------------------------------------------------------------------------
def score_transform(template_lines, grid, deg, translation):
    """模板线中点命中参照层线段的比例，以及最大偏差（mm）。"""
    hits = 0
    max_dev = 0.0
    for feature in template_lines:
        p0 = apply_transform(feature['p'][0], deg, translation)
        p1 = apply_transform(feature['p'][1], deg, translation)
        mid = ((p0[0] + p1[0]) / 2.0, (p0[1] + p1[1]) / 2.0)
        dev, index = grid.nearest(mid)
        if index >= 0:
            if dev > max_dev:
                max_dev = dev
        if dev <= MID_TOL_MM:
            hits += 1
    total = float(len(template_lines)) or 1.0
    return {'fraction': hits / total, 'hits': hits,
            'lines': len(template_lines), 'max_mm': max_dev}


def matched_line_pairs(template_lines, grid, deg, translation):
    """把每条模板线配到它落上去的那条参照线上（端点级对应）。

    只卡"中点距离"会把邻近的平行线配错，所以再加长度、方向两道门槛，
    并且一条参照线只允许被用一次（同一份里面不会两条线重合）。
    """
    pairs = []
    used = set()
    for feature in template_lines:
        p0 = apply_transform(feature['p'][0], deg, translation)
        p1 = apply_transform(feature['p'][1], deg, translation)
        mid = ((p0[0] + p1[0]) / 2.0, (p0[1] + p1[1]) / 2.0)
        dev, index = grid.nearest(mid)
        if index < 0 or dev > MATCH_MAX_MM or index in used:
            continue
        ax, ay, bx, by = grid.segments[index]
        length_src = math.hypot(feature['p'][1][0] - feature['p'][0][0],
                                feature['p'][1][1] - feature['p'][0][1])
        length_ref = math.hypot(bx - ax, by - ay)
        if abs(length_src - length_ref) > MATCH_LENGTH_TOL_MM:
            continue
        sx, sy = p1[0] - p0[0], p1[1] - p0[1]
        rx, ry = bx - ax, by - ay
        sn = math.hypot(sx, sy)
        rn = math.hypot(rx, ry)
        if sn <= 0 or rn <= 0 or (sx * rx + sy * ry) / (sn * rn) < MATCH_DIRECTION_MIN_COS:
            continue
        d_ab = math.hypot(p0[0] - ax, p0[1] - ay) + math.hypot(p1[0] - bx, p1[1] - by)
        d_ba = math.hypot(p0[0] - bx, p0[1] - by) + math.hypot(p1[0] - ax, p1[1] - ay)
        if min(d_ab, d_ba) > MATCH_MAX_MM:
            continue
        if d_ab <= d_ba:
            src = (feature['p'][0], feature['p'][1])
            dst = ((ax, ay), (bx, by))
        else:
            src = (feature['p'][0], feature['p'][1])
            dst = ((bx, by), (ax, ay))
        pairs.append((src, dst))
        used.add(index)
    return pairs


def fit_rigid(pairs):
    """最小二乘刚体拟合（只有旋转+平移，不含缩放）。

    用全部端点做对应，解闭式 Procrustes：点数够多时，位置和角度都来自
    参照层的实际几何，而不是那两个被取整过的标记中心。
    """
    points = []
    for src, dst in pairs:
        points.append((float(src[0][0]), float(src[0][1]),
                       float(dst[0][0]), float(dst[0][1])))
        points.append((float(src[1][0]), float(src[1][1]),
                       float(dst[1][0]), float(dst[1][1])))
    n = float(len(points))
    mux = sum(p[0] for p in points) / n
    muy = sum(p[1] for p in points) / n
    qux = sum(p[2] for p in points) / n
    quy = sum(p[3] for p in points) / n
    a = 0.0
    b = 0.0
    for px, py, qx, qy in points:
        dx, dy = px - mux, py - muy
        ex, ey = qx - qux, qy - quy
        a += dx * ex + dy * ey
        b += dx * ey - dy * ex
    deg = math.degrees(math.atan2(b, a))
    c = math.cos(math.radians(deg))
    s = math.sin(math.radians(deg))
    tx = qux - (c * mux - s * muy)
    ty = quy - (s * mux + c * muy)
    return deg, (tx, ty)


def refine_transform(template_lines, grid, deg, translation):
    """迭代"配对 + 刚体拟合"，返回 (deg, translation, rms_mm, matched_count)。"""
    current_deg, current_t = deg, translation
    rms = None
    for _ in range(REFINE_ITERATIONS):
        pairs = matched_line_pairs(template_lines, grid, current_deg, current_t)
        if len(pairs) < 10:
            break
        new_deg, new_t = fit_rigid(pairs)
        square = 0.0
        count = 0
        for src, dst in pairs:
            for src_pt, dst_pt in ((src[0], dst[0]), (src[1], dst[1])):
                got = apply_transform(src_pt, new_deg, new_t)
                square += (got[0] - dst_pt[0]) ** 2 + (got[1] - dst_pt[1]) ** 2
                count += 1
        rms = math.sqrt(square / count) if count else None
        current_deg, current_t = new_deg, new_t
    matched = len(matched_line_pairs(template_lines, grid, current_deg, current_t))
    return current_deg, current_t, rms, matched


def validate_arcs(template_arcs, reference_arcs, deg, translation):
    """每条模板弧都要在参照层找到起点/终点/圆心都对得上的弧。"""
    matched = 0
    for feature in template_arcs:
        start = apply_transform(feature['p'][0], deg, translation)
        end = apply_transform(feature['p'][1], deg, translation)
        center = apply_transform(feature['p'][2], deg, translation)
        for arc in reference_arcs:
            if (math.hypot(start[0] - arc['start'][0], start[1] - arc['start'][1]) <= COORD_TOL_MM
                    and math.hypot(end[0] - arc['end'][0], end[1] - arc['end'][1]) <= COORD_TOL_MM
                    and math.hypot(center[0] - arc['center'][0],
                                   center[1] - arc['center'][1]) <= COORD_TOL_MM):
                matched += 1
                break
    return matched


def validate_surfaces(template_surfaces, reference_surfaces, deg, translation):
    """每条模板面的中心和多边形顶点都要在参照层找到对应（一一配对）。"""
    matched = 0
    for feature in template_surfaces:
        pts = [apply_transform(p, deg, translation) for p in unique_points(feature)]
        if not pts:
            continue
        center = bbox_center(pts)
        for surf in reference_surfaces:
            if math.hypot(center[0] - surf['center'][0],
                          center[1] - surf['center'][1]) > SURFACE_CENTER_TOL_MM:
                continue
            if len(surf['pts']) != len(pts):
                continue
            remaining = list(surf['pts'])
            ok = True
            for point in pts:
                best = min(range(len(remaining)),
                           key=lambda k: math.hypot(point[0] - remaining[k][0],
                                                    point[1] - remaining[k][1]))
                if math.hypot(point[0] - remaining[best][0],
                              point[1] - remaining[best][1]) > COORD_TOL_MM:
                    ok = False
                    break
                remaining.pop(best)
            if ok:
                matched += 1
                break
    return matched


# ---------------------------------------------------------------------------
# 命令生成
# ---------------------------------------------------------------------------
def default_symbol(features):
    """模板里出现最多的符号，给少数没写符号的图形兜底。

    直接写 symbol= 空值会被 Genesis 拒掉，而 63 条线里漏一个符号是很常见的，
    与其让整份失败，不如用模板自己的主流符号。
    """
    counts = {}
    for feature in features:
        if feature['k'] not in ('line', 'arc'):
            continue
        symbol = (feature.get('sym') or '').strip()
        if not symbol:
            continue
        counts[symbol] = counts.get(symbol, 0) + 1
    if not counts:
        return ''
    return sorted(counts.items(), key=lambda item: (-item[1], item[0]))[0][0]


def feature_commands(feature, deg, translation, symbol_fallback=''):
    """一条模板图形 → 若干条 COM 命令（mm，7 位小数）。"""
    kind = feature['k']
    polarity = 'positive' if str(feature.get('pol') or 'P').upper() == 'P' else 'negative'
    symbol = (feature.get('sym') or symbol_fallback or '')
    if kind == 'line':
        (xs, ys), (xe, ye) = feature['p'][0], feature['p'][1]
        xs, ys = apply_transform((xs, ys), deg, translation)
        xe, ye = apply_transform((xe, ye), deg, translation)
        return ['add_line,attributes=no,xs=%s,ys=%s,xe=%s,ye=%s,symbol=%s,polarity=%s'
                % (fmt7(xs), fmt7(ys), fmt7(xe), fmt7(ye), symbol, polarity)]
    if kind == 'arc':
        (xs, ys), (xe, ye), (xc, yc) = feature['p'][0], feature['p'][1], feature['p'][2]
        xs, ys = apply_transform((xs, ys), deg, translation)
        xe, ye = apply_transform((xe, ye), deg, translation)
        xc, yc = apply_transform((xc, yc), deg, translation)
        direction = 'cw' if str(feature.get('cw', 'N')).upper() == 'Y' else 'ccw'
        return ['add_arc,attributes=no,xs=%s,ys=%s,xe=%s,ye=%s,xc=%s,yc=%s,'
                'symbol=%s,polarity=%s,direction=%s'
                % (fmt7(xs), fmt7(ys), fmt7(xe), fmt7(ye), fmt7(xc), fmt7(yc),
                   symbol, polarity, direction)]
    if kind == 'surface':
        pts = [apply_transform(p, deg, translation) for p in unique_points(feature)]
        if len(pts) < 3:
            return []
        commands = ['add_surf_strt,surf_type=feature',
                    'add_surf_poly_strt,x=%s,y=%s' % (fmt7(pts[0][0]), fmt7(pts[0][1]))]
        for point in pts[1:] + pts[:1]:              # 闭合回第一个点
            commands.append('add_surf_poly_seg,x=%s,y=%s'
                            % (fmt7(point[0]), fmt7(point[1])))
        commands.append('add_surf_poly_end')
        commands.append('add_surf_end,attributes=no,polarity=%s' % polarity)
        return commands
    raise ValueError('不支持的图形类型：%r' % (kind,))


def build_plan(template_features, layout_features, rect_mm=DEFAULT_RECT_MM,
               pitch=DEFAULT_PITCH_MM, min_score=DEFAULT_MIN_SCORE,
               max_dev=DEFAULT_MAX_DEV_MM, progress=None):
    """算出全部要写的命令。返回 {'copies': [...], 'stats': {...}}。"""
    def report(text, value=None):
        if progress is not None:
            progress.set(text, value)

    report('检查标记矩形…', 2)
    template_markers = find_markers(template_features, rect_mm)
    layout_markers = find_markers(layout_features, rect_mm)
    if len(template_markers) != 2:
        raise RuntimeError('源层必须正好有 2 个 %.6g×%.6g mm 标记矩形，实际 %d 个。'
                           % (rect_mm[0], rect_mm[1], len(template_markers)))
    if len(layout_markers) < 2:
        raise RuntimeError('参照层只找到 %d 个 %.6g×%.6g mm 标记矩形，至少需要 2 个。'
                           % (len(layout_markers), rect_mm[0], rect_mm[1]))

    vref, midref, ref_angle = template_reference(template_markers)
    candidates = candidate_transforms(layout_markers, vref, midref, ref_angle, pitch)

    # 参照层几何：线段（评分用）、弧、面（复核用）
    template_lines = [f for f in template_features if f['k'] == 'line']
    template_arcs = [f for f in template_features if f['k'] == 'arc']
    template_surfaces = [f for f in template_features if f['k'] == 'surface']
    reference_lines = []
    for feature in layout_features:
        if feature['k'] != 'line':
            continue
        (ax, ay), (bx, by) = feature['p'][0], feature['p'][1]
        reference_lines.append((ax, ay, bx, by))
    reference_arcs = [{'start': tuple(f['p'][0]), 'end': tuple(f['p'][1]),
                       'center': tuple(f['p'][2])}
                      for f in layout_features if f['k'] == 'arc']
    reference_surfaces = []
    for feature in layout_features:
        if feature['k'] != 'surface':
            continue
        pts = unique_points(feature)
        if len(pts) >= 3:
            reference_surfaces.append({'pts': pts, 'center': bbox_center(pts)})
    if not template_lines:
        raise RuntimeError('源层没有任何线段，无法按"线中点命中"评分。')
    grid = SegmentGrid(reference_lines)

    accepted = []
    rejected = []
    total = float(len(candidates)) or 1.0
    for position, cand in enumerate(candidates):
        report('评分候选 %d/%d…' % (position + 1, len(candidates)),
               8 + 70 * (position / total))
        coarse = score_transform(template_lines, grid,
                                 cand['rotation_deg'], cand['translation'])
        cand['coarse'] = coarse
        cand['accepted'] = False
        record = {'markers': list(cand['markers']),
                  'rotation_deg': norm_deg(cand['rotation_deg']),
                  'coarse_score': coarse['fraction'],
                  'coarse_max_mm': coarse['max_mm']}
        if coarse['fraction'] < min_score or coarse['max_mm'] > max_dev:
            record['reason'] = 'score' if coarse['fraction'] < min_score else 'deviation'
            rejected.append(record)
            continue
        deg, translation, rms, matched = refine_transform(
            template_lines, grid, cand['rotation_deg'], cand['translation'])
        final = score_transform(template_lines, grid, deg, translation)
        if final['fraction'] < coarse['fraction'] or \
                final['max_mm'] > max(coarse['max_mm'], max_dev):
            # 精修反而更差就退回粗解（例如参照层有重复图形把对应拉偏）
            deg, translation = cand['rotation_deg'], cand['translation']
            final = coarse
            rms, matched = None, coarse['hits']
        arcs_matched = validate_arcs(template_arcs, reference_arcs, deg, translation)
        surfaces_matched = validate_surfaces(template_surfaces, reference_surfaces,
                                             deg, translation)
        record.update({'final_score': final['fraction'], 'final_max_mm': final['max_mm'],
                       'arcs_matched': arcs_matched, 'surfaces_matched': surfaces_matched})
        ok = (final['fraction'] >= min_score and final['max_mm'] <= max_dev
              and arcs_matched == len(template_arcs)
              and surfaces_matched == len(template_surfaces))
        cand['accepted'] = ok
        if not ok:
            record['reason'] = 'arc' if arcs_matched != len(template_arcs) else 'surface'
            rejected.append(record)
            continue
        cand.update({'rotation_deg': deg, 'translation': translation,
                     'final': final, 'rms_mm': rms, 'matched_lines': matched,
                     'arcs_matched': arcs_matched,
                     'surfaces_matched': surfaces_matched})
        record['reason'] = ''
        accepted.append(cand)

    accepted.sort(key=lambda c: (c['pair_centers'][0][0] + c['pair_centers'][1][0]) / 2.0)

    symbol_fallback = default_symbol(template_features)
    copies = []
    for copy_index, cand in enumerate(accepted, 1):
        # 存下来的变换先定型到 12 位小数：这样"报告里印的角度"再算一遍命令
        # 会得到逐字节相同的字符串，复现和审计才有意义。
        deg = round(norm_deg(cand['rotation_deg']), 12)
        translation = (round(cand['translation'][0], 12),
                       round(cand['translation'][1], 12))
        commands = []
        for feature in template_features:
            commands.extend(feature_commands(feature, deg, translation, symbol_fallback))
        for command in commands:
            verb = command.split(',', 1)[0]
            if verb not in ALLOWED_VERBS:
                raise RuntimeError('生成了一条不该写的命令：%s' % command)
        copies.append({
            'index': copy_index,
            'rotation_deg': deg,
            'translation': [translation[0], translation[1]],
            'score': cand['final']['fraction'],
            'max_dev': cand['final']['max_mm'],
            'pair_centers': [[cand['pair_centers'][0][0], cand['pair_centers'][0][1]],
                             [cand['pair_centers'][1][0], cand['pair_centers'][1][1]]],
            'markers': list(cand['markers']),
            'replication_rms_mm': cand.get('rms_mm'),
            'commands': commands,
        })

    stats = {
        'template_markers': len(template_markers),
        'layout_markers': len(layout_markers),
        'candidates': len(candidates),
        'accepted': len(copies),
        'rejected': len(rejected),
        'template_counts': layer_counts(template_features),
        'layout_counts': layer_counts(layout_features),
        'symbol_fallback': symbol_fallback,
        'min_score': min_score,
        'max_dev': max_dev,
        'pitch': pitch,
        'rect': [rect_mm[0], rect_mm[1]],
        'rejected_detail': rejected,
    }
    return {'copies': copies, 'stats': stats}


# ---------------------------------------------------------------------------
# 报告
# ---------------------------------------------------------------------------
def report_number(value):
    """报告里的浮点数一律转成 7 位小数字符串。

    json.dump 对 1e-05 这种数会写成 "1.0e-05"，报告里出现科学计数法不满足
    "数字一律 7 位小数、绝不出科学计数法"这条硬要求，所以入口就转成字符串。
    """
    if isinstance(value, bool) or value is None:
        return value
    if isinstance(value, float):
        return fmt7(value)
    if isinstance(value, dict):
        return dict((key, report_number(item)) for key, item in value.items())
    if isinstance(value, (list, tuple)):
        return [report_number(item) for item in value]
    return value


def new_report(argv_note=''):
    return {
        'script': os.path.abspath(__file__) if '__file__' in globals() else '',
        'mode': 'gui',
        'genesis_api': '',
        'started_at': time.strftime('%Y-%m-%dT%H:%M:%S'),
        'finished_at': None,
        'status': 'running',
        'note': argv_note,
        'units': UNITS,
        'job': '', 'step': '',
        'source': '', 'layout': '', 'target': '',
        'work_layer_before': '', 'work_layer_after': '',
        'affected_layer_raw': '',
        'params': {},
        'stats': {},
        'copies': [],
        'candidates': 0,
        'rejected': 0,
        'counters': {},
        'commands_total': 0,
        'commands_ok': 0,
        'commands_failed': 0,
        'expected_feature_totals': {},
        'per_verb': {},
        'setup': [],
        'failures': [],
        'first_failure': None,
        'elapsed_s': None,
        'exception': None,
    }


def write_report(report, path=None):
    """原子写结果 JSON；任何情况下都不抛异常（最后一条防线）。"""
    target = path or report.get('report_path') or temp_path(REPORT_NAME)
    report['report_path'] = target
    try:
        tmp = target + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as stream:
            json.dump(report, stream, ensure_ascii=False, indent=1)
        os.replace(tmp, target)
        return target
    except Exception:
        return None


def summarise(report):
    """给弹窗/标准输出用的一小段中文摘要。"""
    lines = []
    lines.append('写入 %s / %s → 目标层 %s' % (report.get('job', ''),
                                              report.get('step', ''),
                                              report.get('target', '')))
    lines.append('份数：%d　命令：%d 条（成功 %d，失败 %d）'
                 % (len(report.get('copies') or []),
                    report.get('commands_total', 0),
                    report.get('commands_ok', 0),
                    report.get('commands_failed', 0)))
    histogram = report.get('per_verb') or {}
    if histogram:
        parts = []
        for verb in sorted(histogram):
            parts.append('%s %d' % (verb, histogram[verb].get('ok', 0)))
        lines.append('直方图：' + '、'.join(parts))
    totals = report.get('expected_feature_totals') or {}
    if totals:
        parts = []
        for verb in sorted(totals):
            parts.append('%s %d' % (verb, totals[verb]))
        lines.append('应写图形：' + '、'.join(parts))
    elapsed = report.get('elapsed_s')
    if elapsed is not None:
        lines.append('耗时：%s s' % fmt7(float(elapsed)))
    return '\n'.join(lines)


# ---------------------------------------------------------------------------
# Genesis 执行
# ---------------------------------------------------------------------------
def open_genesis():
    """打开 Genesis 会话：优先 GenesisPy3，退回 Genesis。"""
    errors = []
    if GenesisPy3 is not None:
        try:
            return GenesisPy3.Genesis(), 'GenesisPy3'
        except Exception as exc:
            errors.append('GenesisPy3: %s' % exc)
    if Genesis is not None:
        try:
            return Genesis.Genesis(), 'Genesis'
        except Exception as exc:
            errors.append('Genesis: %s' % exc)
    raise RuntimeError('未能创建 Genesis 会话（%s）。请在 Genesis 环境里运行本脚本。'
                       % ('; '.join(errors) or '没有可用的 Genesis 模块'))


def read_value(g, name):
    """读 JOB/STEP/工作层：既可能是方法，也可能是属性。"""
    try:
        value = getattr(g, name)
    except Exception:
        return ''
    try:
        if callable(value):
            value = value()
    except Exception:
        return ''
    text = str(value if value is not None else '').strip()
    if text.lower() in ('', 'none'):
        return ''
    return text


def run_command(g, command):
    """执行一条 COM 命令，绝不抛异常；返回状态记录。"""
    record = {'command': command, 'status': None, 'answer': '', 'ok': False, 'error': None}
    try:
        answer = g.COM(command)
        status = getattr(g, 'STATUS', None)
        record['status'] = status
        record['answer'] = str(answer or '').strip()
        record['ok'] = str(status).strip() == '0'
    except BaseException:
        # 脚本通道被打断时 Genesis 的读取端会抛 SystemExit，这里一起兜住，
        # 让报告还能写出来说明死在哪一条。
        record['status'] = getattr(g, 'STATUS', None)
        record['error'] = traceback.format_exc(limit=3)
    return record


def layer_name_ok(name):
    """层名会直接拼进 COM 参数：不允许逗号/等号/空白，避免参数串被改写。"""
    return bool(re.match(r'^[A-Za-z0-9_.+-]{1,128}$', name or ''))


def setup_target_layer(g, target, report):
    """切到目标层：先显示、再设工作层、再把 affected 收敛到单层。

    顺序不能反：Genesis 对没显示的层设工作层会报 131004 The layer is not displayed。
    """
    steps = ['display_layer,name=%s,display=yes,number=1' % target,
             'work_layer,name=%s' % target,
             'affected_layer,mode=all,affected=no',
             'affected_layer,name=%s,mode=single,affected=yes' % target]
    before = run_command(g, 'get_work_layer')
    report['setup'].append(before)
    report['work_layer_before'] = before['answer']
    ok = True
    for command in steps:
        record = run_command(g, command)
        report['setup'].append(record)
        ok = ok and record['ok']
    after = run_command(g, 'get_work_layer')
    report['setup'].append(after)
    report['work_layer_after'] = after['answer']
    affected = run_command(g, 'get_affect_layer')
    report['setup'].append(affected)
    report['affected_layer_raw'] = affected['answer']
    if not ok:
        return 'setup_failed'
    if after['answer'].strip().lower() != target.strip().lower():
        return 'work_layer_mismatch'
    return ''


def execute_plan(g, plan, report, progress, report_path=None):
    """逐条写入目标层；单条失败只记录，报告每份更新一次。"""
    copies = plan['copies']
    for copy in copies:
        report['copies'].append({
            'index': copy['index'],
            'rotation_deg': fmt7(copy['rotation_deg']),
            'translation': [fmt7(copy['translation'][0]), fmt7(copy['translation'][1])],
            'score': fmt7(copy['score']),
            'max_dev': fmt7(copy['max_dev']),
            'commands': len(copy['commands']),
            'ok': 0,
            'failed': 0,
        })
    expected = {}
    for copy in copies:
        for command in copy['commands']:
            verb = command.split(',', 1)[0]
            expected[verb] = expected.get(verb, 0) + 1
    report['expected_feature_totals'] = expected
    report['commands_total'] = sum(len(copy['commands']) for copy in copies)
    write_report(report, report_path)

    started = time.time()
    done = 0
    total = float(report['commands_total']) or 1.0
    for position, copy in enumerate(copies):
        copy_total = 0
        copy_failed = 0
        for command in copy['commands']:
            record = run_command(g, command)
            verb = command.split(',', 1)[0]
            counters = report['per_verb'].setdefault(verb, {'total': 0, 'ok': 0, 'failed': 0})
            counters['total'] += 1
            if record['ok']:
                counters['ok'] += 1
                report['commands_ok'] += 1
                copy_total += 1
            else:
                counters['failed'] += 1
                report['commands_failed'] += 1
                copy_failed += 1
                failure = {
                    'copy': copy['index'],
                    'verb': verb,
                    'command': command,
                    'status': None if record['status'] is None else str(record['status']),
                    'answer': record['answer'],
                    'error': record['error'],
                }
                report['failures'].append(failure)
                if report['first_failure'] is None:
                    report['first_failure'] = failure
            done += 1
            if done % 5 == 0 or done == int(total):
                progress.set('写入 %d/%d' % (done, int(total)), 100.0 * done / total)
        report['copies'][position]['ok'] = copy_total
        report['copies'][position]['failed'] = copy_failed
        write_report(report, report_path)

    report['elapsed_s'] = fmt7(time.time() - started)
    report['status'] = 'ok' if report['commands_failed'] == 0 else 'failed_commands'
    return report


# ---------------------------------------------------------------------------
# UI（tkinter）
# ---------------------------------------------------------------------------
class Progress(object):
    """置顶小窗：一行文字 + 进度条 + 计时。没有 tk 时自动降级成空实现。"""

    def __init__(self, title):
        self.root = None
        self.started = time.time()
        if tk is None:
            return
        try:
            self.root = tk.Tk()
            self.root.title(title)
            self.root.resizable(False, False)
            self.root.wm_attributes('-topmost', 1)
            self.label = tk.Label(self.root, text='准备中…', anchor='w', width=44)
            self.label.grid(row=0, column=0, columnspan=2, sticky='w',
                            padx=12, pady=(12, 4))
            self.bar = ttk.Progressbar(self.root, orient='horizontal', length=340,
                                       mode='determinate', maximum=100.0)
            self.bar.grid(row=1, column=0, columnspan=2, sticky='we', padx=12, pady=4)
            self.clock = tk.Label(self.root, text='0.0 s', anchor='e', width=12)
            self.clock.grid(row=2, column=1, sticky='e', padx=12, pady=(0, 10))
            self.root.update_idletasks()
            self._center()
            self.root.update()
        except Exception:
            self.root = None

    def _center(self):
        try:
            self.root.update_idletasks()
            width = self.root.winfo_width()
            height = self.root.winfo_height()
            sw = self.root.winfo_screenwidth()
            sh = self.root.winfo_screenheight()
            self.root.geometry('+%d+%d' % ((sw - width) // 2, (sh - height) // 3))
        except Exception:
            pass

    def set(self, text, value=None):
        if self.root is None:
            return
        try:
            self.label.config(text=text)
            if value is not None:
                self.bar['value'] = max(0.0, min(100.0, float(value)))
            self.clock.config(text='%.1f s' % (time.time() - self.started))
            self.root.update()
        except Exception:
            self.root = None

    def close(self):
        if self.root is None:
            return
        try:
            self.root.destroy()
        except Exception:
            pass
        self.root = None


class SilentProgress(object):
    """无界面模式的空进度条。"""

    def set(self, text, value=None):
        pass

    def close(self):
        pass


def popup(title, message, error=False):
    """一个置顶提示框；无界面模式或没有 tk 就打到标准输出。

    --auto 下绝不弹窗：script_run 是同步的，一个没人点的模态框会把
    Genesis 的脚本钩子永久挂住（现场只能重启 get.exe）。
    """
    if not UI_ENABLED or tk is None or messagebox is None:
        stream = sys.stderr if error else sys.stdout
        stream.write('[%s] %s\n' % (title, message))
        return
    root = tk.Tk()
    root.withdraw()
    root.wm_attributes('-topmost', 1)
    try:
        if error:
            messagebox.showerror(title, message, parent=root)
        else:
            messagebox.showinfo(title, message, parent=root)
    finally:
        root.destroy()


def ask_yes_no(title, message):
    if not UI_ENABLED or tk is None or messagebox is None:
        return True
    root = tk.Tk()
    root.withdraw()
    root.wm_attributes('-topmost', 1)
    try:
        return bool(messagebox.askyesno(title, message, parent=root, icon='warning'))
    finally:
        root.destroy()


PARAM_FIELDS = [
    ('source', '源层（模板块）', ''),
    ('layout', '参照层（已摆好的版式）', ''),
    ('target', '目标层（只往这里写）', ''),
    ('rect', '标记矩形尺寸 mm（宽x高）', '0.6x0.3'),
    ('pitch', '两个标记中心间距 mm', '1.8'),
    ('min_score', '最小评分（0~1）', '0.99'),
    ('max_dev', '最大偏差 mm', '0.01'),
]


def ask_params(initial):
    """一张表单收全部参数。

    没有用 7 次 simpledialog 连弹，是因为这些参数要放在一起看才有意义
    （层名选错和尺寸填错是同一种事故），一次看全比连点 7 次安全。
    留空 = 用默认值；取消返回 None。
    """
    if tk is None:
        return None
    result = {'value': None}
    root = tk.Tk()
    root.title('%s — 参数' % TITLE)
    root.resizable(False, False)
    root.wm_attributes('-topmost', 1)
    entries = {}
    for row, (key, label, default) in enumerate(PARAM_FIELDS):
        tk.Label(root, text=label, anchor='w').grid(row=row, column=0,
                                                    sticky='w', padx=12, pady=4)
        entry = tk.Entry(root, width=28)
        entry.insert(0, str(initial.get(key, default) or default))
        entry.grid(row=row, column=1, sticky='we', padx=12, pady=4)
        entries[key] = entry
    hint = tk.Label(root, text='只写目标层；三层不能相同。单位 mm。',
                    anchor='w', fg='#555555')
    hint.grid(row=len(PARAM_FIELDS), column=0, columnspan=2, sticky='w',
              padx=12, pady=(0, 4))

    def on_ok():
        result['value'] = dict((key, entries[key].get().strip()) for key in entries)
        root.destroy()

    def on_cancel():
        result['value'] = None
        root.destroy()

    buttons = tk.Frame(root)
    buttons.grid(row=len(PARAM_FIELDS) + 1, column=0, columnspan=2, pady=(4, 12))
    tk.Button(buttons, text='开始', width=10, command=on_ok).grid(row=0, column=0, padx=6)
    tk.Button(buttons, text='取消', width=10, command=on_cancel).grid(row=0, column=1, padx=6)
    root.update_idletasks()
    try:
        width = root.winfo_width()
        height = root.winfo_height()
        sw = root.winfo_screenwidth()
        sh = root.winfo_screenheight()
        root.geometry('+%d+%d' % ((sw - width) // 2, (sh - height) // 3))
    except Exception:
        pass
    root.protocol('WM_DELETE_WINDOW', on_cancel)
    root.mainloop()
    return result['value']


# ---------------------------------------------------------------------------
# 参数解析与校验
# ---------------------------------------------------------------------------
def parse_rect(text):
    """'0.6x0.3' / '0.6X0.3' / '0.6*0.3' / '0.6,0.3' → (0.6, 0.3)。"""
    parts = re.split(r'[xX*,]', str(text or '').strip())
    if len(parts) != 2:
        raise ValueError('矩形尺寸要写成 宽x高，例如 0.6x0.3（收到 %r）' % (text,))
    try:
        width = float(parts[0])
        height = float(parts[1])
    except ValueError:
        raise ValueError('矩形尺寸不是数字：%r' % (text,))
    if not (math.isfinite(width) and math.isfinite(height)) or width <= 0 or height <= 0:
        raise ValueError('矩形尺寸必须大于 0：%r' % (text,))
    return (width, height)


def resolve_params(raw, work_layer):
    """把界面/命令行来的字符串校验成可用的参数；任何一项不合法都报错不写。"""
    params = {}
    params['source'] = (raw.get('source') or '').strip() or work_layer
    params['layout'] = (raw.get('layout') or '').strip()
    params['target'] = (raw.get('target') or '').strip()
    for key in ('source', 'layout', 'target'):
        if not params[key]:
            raise ValueError('缺少%s层名。' % {'source': '源', 'layout': '参照', 'target': '目标'}[key])
        if not layer_name_ok(params[key]):
            raise ValueError('层名 %r 含有不允许的字符（只允许字母数字 _ . + -）。' % params[key])
    if params['source'].lower() == params['layout'].lower():
        raise ValueError('源层和参照层不能是同一层：%s' % params['source'])
    if params['source'].lower() == params['target'].lower():
        raise ValueError('源层和目标层不能是同一层：%s' % params['source'])
    if params['layout'].lower() == params['target'].lower():
        raise ValueError('参照层和目标层不能是同一层：%s' % params['layout'])
    params['rect'] = parse_rect(raw.get('rect') or '0.6x0.3')
    try:
        params['pitch'] = float(raw.get('pitch') if raw.get('pitch') not in (None, '') else 1.8)
    except (TypeError, ValueError):
        raise ValueError('间距不是数字：%r' % (raw.get('pitch'),))
    if not math.isfinite(params['pitch']) or params['pitch'] <= 0:
        raise ValueError('间距必须大于 0。')
    try:
        params['min_score'] = float(raw.get('min_score')
                                    if raw.get('min_score') not in (None, '') else 0.99)
    except (TypeError, ValueError):
        raise ValueError('最小评分不是数字：%r' % (raw.get('min_score'),))
    if not (0.0 < params['min_score'] <= 1.0):
        raise ValueError('最小评分要在 (0, 1] 之间。')
    try:
        params['max_dev'] = float(raw.get('max_dev')
                                  if raw.get('max_dev') not in (None, '') else 0.01)
    except (TypeError, ValueError):
        raise ValueError('最大偏差不是数字：%r' % (raw.get('max_dev'),))
    if not math.isfinite(params['max_dev']) or params['max_dev'] <= 0:
        raise ValueError('最大偏差必须大于 0。')
    return params


def params_for_report(params):
    return {
        'rect': '%sx%s' % (fmt7(params['rect'][0]), fmt7(params['rect'][1])),
        'pitch': fmt7(params['pitch']),
        'min_score': fmt7(params['min_score']),
        'max_dev': fmt7(params['max_dev']),
    }


# ---------------------------------------------------------------------------
# 命令行
# ---------------------------------------------------------------------------
USAGE = """\
%s
用法：
  fill_from_layout.py                     在 Genesis 内运行（弹窗填参数、预览后写入）
  fill_from_layout.py --auto [...]        无界面执行（也可设 GENESIS_FILL_AUTO=1）
  fill_from_layout.py --selftest          纯离线回归自测（不需要 Genesis）

--auto 可用参数：
  --job NAME          不填则用当前 Job
  --step NAME         不填则用当前 Step
  --source LAYER      源层（模板块），默认当前工作层
  --layout LAYER      参照层（已摆好的版式，必填）
  --target LAYER      目标层（只往这里写，必填）
  --rect 0.6x0.3      标记矩形尺寸 mm
  --pitch 1.8         两个标记中心间距 mm
  --min-score 0.99    最小评分（0~1）
  --max-dev 0.01      最大偏差 mm
  --report PATH       报告 JSON 路径（默认 %%TEMP%%\\%s）

--selftest 可用参数：
  --features-dir DIR  几何 JSON 所在目录（默认本脚本上两级的仓库根）

注意：只写目标层；不 save_job、不 close_job、不回滚。单位全部是 mm。
""" % (TITLE, REPORT_NAME)

OPTION_KEYS = {
    '--job': 'job', '--step': 'step', '--source': 'source', '--layout': 'layout',
    '--target': 'target', '--rect': 'rect', '--pitch': 'pitch',
    '--min-score': 'min_score', '--max-dev': 'max_dev', '--report': 'report',
    '--features-dir': 'features_dir',
}


def parse_args(argv):
    """手写参数解析：脚本要保持单文件、可被 Genesis 直接 script_run。"""
    options = {'auto': False, 'selftest': False, 'help': False}
    position = 0
    while position < len(argv):
        token = argv[position]
        if token in ('-h', '--help'):
            options['help'] = True
            position += 1
            continue
        if token == '--auto':
            options['auto'] = True
            position += 1
            continue
        if token == '--selftest':
            options['selftest'] = True
            position += 1
            continue
        if token in OPTION_KEYS:
            if position + 1 >= len(argv):
                raise ValueError('参数 %s 缺少取值' % token)
            options[OPTION_KEYS[token]] = argv[position + 1]
            position += 2
            continue
        if token.startswith('--') and '=' in token:
            key, value = token.split('=', 1)
            if key not in OPTION_KEYS:
                raise ValueError('无法识别的参数：%s' % key)
            options[OPTION_KEYS[key]] = value
            position += 1
            continue
        raise ValueError('无法识别的参数：%s' % token)
    return options


def auto_mode(options):
    return bool(options.get('auto') or os.environ.get('GENESIS_FILL_AUTO') == '1')


def options_to_raw(options):
    """命令行/环境变量 → 参数原始字典（空值留给默认）。"""
    raw = {'source': options.get('source', ''), 'layout': options.get('layout', ''),
           'target': options.get('target', ''), 'rect': options.get('rect', ''),
           'pitch': options.get('pitch', ''), 'min_score': options.get('min_score', ''),
           'max_dev': options.get('max_dev', '')}
    for key, env_name in (('source', 'GENESIS_FILL_SOURCE'),
                          ('layout', 'GENESIS_FILL_LAYOUT'),
                          ('target', 'GENESIS_FILL_TARGET')):
        if not raw[key] and os.environ.get(env_name):
            raw[key] = os.environ[env_name]
    return raw


# ---------------------------------------------------------------------------
# 离线自测（回归闸门）
# ---------------------------------------------------------------------------
def load_json(path):
    with open(path, 'r', encoding='utf-8') as stream:
        return json.load(stream)


def default_features_dir():
    here = os.path.dirname(os.path.abspath(__file__))
    return os.path.dirname(os.path.dirname(here))


def selftest(options):
    """离线重算一遍，和 _fill_plan.json 对账。

    断言（任何一条不满足就返回非 0）：
      1. 收下 16 份；
      2. 每份评分 ≥ 0.99；
      3. 总命令数 1392；
      4. 第一份命令与 _fill_plan.json 的第一份逐字节一致。
    """
    directory = options.get('features_dir') or default_features_dir()
    s1_path = os.path.join(directory, '_features_s1.json')
    s2_path = os.path.join(directory, '_features_s2.json')
    plan_path = os.path.join(directory, '_fill_plan.json')
    problems = []
    for path in (s1_path, s2_path, plan_path):
        if not os.path.exists(path):
            print('[selftest] 缺少文件：%s' % path)
            return 1

    layout_features = load_json(s1_path)
    template_features = load_json(s2_path)
    reference_plan = load_json(plan_path)

    print('[selftest] 参照层 %s：%d 个图形（%d 线 / %d 弧 / %d 面）'
          % (s1_path, len(layout_features),
             layer_counts(layout_features)['line'],
             layer_counts(layout_features)['arc'],
             layer_counts(layout_features)['surface']))
    print('[selftest] 模板层 %s：%d 个图形（%d 线 / %d 弧 / %d 面）'
          % (s2_path, len(template_features),
             layer_counts(template_features)['line'],
             layer_counts(template_features)['arc'],
             layer_counts(template_features)['surface']))

    started = time.time()
    try:
        plan = build_plan(template_features, layout_features)
    except Exception as exc:
        print('[selftest] 构建计划失败：%s' % exc)
        return 1
    copies = plan['copies']
    stats = plan['stats']
    total_commands = sum(len(copy['commands']) for copy in copies)

    print('[selftest] 标记：模板 %d 个 / 参照 %d 个；候选 %d 个，收下 %d 份，刷掉 %d 个'
          % (stats['template_markers'], stats['layout_markers'],
             stats['candidates'], stats['accepted'], stats['rejected']))
    print('[selftest] 命令合计 %d 条（每份 %s 条）'
          % (total_commands, ','.join(str(len(c['commands'])) for c in copies[:1]) or '0'))

    if len(copies) != 16:
        problems.append('份数应为 16，实际 %d' % len(copies))
    low = [(c['index'], c['score']) for c in copies if c['score'] < 0.99]
    if low:
        problems.append('有 %d 份评分 < 0.99：%r' % (len(low), low[:5]))
    if total_commands != 1392:
        problems.append('命令总数应为 1392，实际 %d' % total_commands)

    print('[selftest] 评分最低 %s，最大偏差 %s mm'
          % (fmt7(min(c['score'] for c in copies) if copies else 0.0),
             fmt7(max(c['max_dev'] for c in copies) if copies else 0.0)))

    # 第一份逐字节比对：这是"公式没被改动"的硬证据
    byte_identical = 0
    if not copies:
        problems.append('一份都没收下，无法比对命令')
    else:
        mine = copies[0]['commands']
        theirs = reference_plan[0]['commands'] if reference_plan else []
        if mine == theirs:
            print('[selftest] 首份命令与 _fill_plan.json 逐字节一致（%d 条）' % len(mine))
        else:
            diff = 0
            for index in range(min(len(mine), len(theirs))):
                if mine[index] != theirs[index]:
                    diff += 1
                    if diff <= 3:
                        print('[selftest] 差异 %d：\n  本脚本 %s\n  参照   %s'
                              % (index, mine[index], theirs[index]))
            problems.append('首份命令与参照不一致：%d 条不同（长度 %d vs %d）'
                            % (diff, len(mine), len(theirs)))
    for position, copy in enumerate(copies):
        if position < len(reference_plan) and \
                copy['commands'] == reference_plan[position]['commands']:
            byte_identical += 1
    print('[selftest] 与 _fill_plan.json 完全一致的份数：%d/%d'
          % (byte_identical, len(reference_plan)))

    # 命令自检：坐标字段必须是 7 位定点小数，绝不允许出现科学计数法
    bad = 0
    for copy in copies:
        for command in copy['commands']:
            for value in re.findall(
                    r'(?:^|,)(?:xs|ys|xe|ye|xc|yc|x|y)=([^,]+)', command):
                if not re.match(r'^-?\d+\.\d{7}$', value):
                    bad += 1
    if bad:
        problems.append('%d 个坐标不是 7 位小数（或出现科学计数法）' % bad)

    print('[selftest] 旋转对照（本脚本 vs _fill_plan.json）：')
    print('  %-4s %-16s %-16s %s' % ('份', '本脚本(deg)', '参照(deg)', '差'))
    worst = 0.0
    for position, copy in enumerate(copies):
        reference = reference_plan[position]['rotation_deg'] if position < len(reference_plan) else 0.0
        delta = copy['rotation_deg'] - reference
        worst = max(worst, abs(delta))
        print('  %-4d %-16s %-16s %s'
              % (copy['index'], fmt7(copy['rotation_deg']), fmt7(reference), fmt7(delta)))
    print('[selftest] 旋转最大差：%s deg，用时 %s s'
          % (fmt7(worst), fmt7(time.time() - started)))

    if problems:
        print('[selftest] FAIL')
        for problem in problems:
            print('  - %s' % problem)
        return 1
    print('[selftest] PASS（16 份 / 1392 条命令 / 首份逐字节一致）')
    return 0


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------
def acquire_layers(g, params, work_layer, report):
    """导出参照层和源层；任何一层为空就直接报错，不猜。"""
    layout_lines = export_features(g, report['job'], report['step'], params['layout'],
                                   report['counters'])
    template_lines = export_features(g, report['job'], report['step'], params['source'],
                                     report['counters'])
    layout_features = parse_features(layout_lines, report['counters'])
    template_features = parse_features(template_lines, report['counters'])
    if not layout_features:
        raise RuntimeError('参照层 %s 没有解析出任何图形（FEATURES 为空？）' % params['layout'])
    if not template_features:
        raise RuntimeError('源层 %s 没有解析出任何图形（FEATURES 为空？）' % params['source'])
    return layout_features, template_features


def run_fill(g, report, params, auto):
    """从读图到写完的完整流程（不含会话创建）。"""
    progress = SilentProgress() if auto else Progress(TITLE)
    try:
        work_layer = read_value(g, 'get_work_layer')
        report['work_layer_before'] = work_layer
        report['source'] = params['source']
        report['layout'] = params['layout']
        report['target'] = params['target']
        report['params'] = params_for_report(params)
        write_report(report)

        progress.set('导出 FEATURES…', 1)
        layout_features, template_features = acquire_layers(g, params, work_layer, report)
        report['stats']['layout_counts'] = layer_counts(layout_features)
        report['stats']['template_counts'] = layer_counts(template_features)
        write_report(report)

        try:
            plan = build_plan(template_features, layout_features,
                              rect_mm=params['rect'], pitch=params['pitch'],
                              min_score=params['min_score'], max_dev=params['max_dev'],
                              progress=progress)
        except RuntimeError as exc:
            report['status'] = 'build_failed'
            report['exception'] = str(exc)
            write_report(report)
            return report, str(exc)
        copies = plan['copies']
        stats = plan['stats']
        report['stats'].update(report_number(dict((k, v) for k, v in stats.items()
                                                  if k != 'rejected_detail')))
        report['candidates'] = stats['candidates']
        report['rejected'] = stats['rejected']
        write_report(report)

        if not copies:
            report['status'] = 'no_copies'
            report['exception'] = ('没有一份通过校验（候选 %d 个）。请检查矩形尺寸/间距，'
                                   '或参照层是否真的摆过这个块。' % stats['candidates'])
            write_report(report)
            return report, (report['exception'] + '\n最高分：%s'
                            % fmt7(max([c['coarse_score'] for c in stats['rejected_detail']]
                                       or [0.0])))

        rotations = [copy['rotation_deg'] for copy in copies]
        preview = [
            '将向 %s 写入 %d 份 × %d 个图形（共 %d 条命令）。'
            % (params['target'], len(copies),
               stats['template_counts']['total'],
               sum(len(c['commands']) for c in copies)),
            '',
            'Job / Step：%s / %s' % (report['job'], report['step']),
            '源层（模板块）：%s' % params['source'],
            '参照层：%s（%d 个标记矩形）' % (params['layout'], stats['layout_markers']),
            '目标层：%s' % params['target'],
            '',
            '旋转范围：%s° ~ %s°' % (fmt7(min(rotations)), fmt7(max(rotations))),
            '评分：最低 %s，最大偏差 %s mm'
            % (fmt7(min(c['score'] for c in copies)),
               fmt7(max(c['max_dev'] for c in copies))),
            '',
            '确认后先切到 %s 为工作层，再逐条写入。' % params['target'],
            '请确认目标层正确并已备份 Job。',
        ]
        report['preview'] = '\n'.join(preview)
        if not auto and not ask_yes_no('确认写入 ' + params['target'], '\n'.join(preview)):
            report['status'] = 'aborted_preview'
            write_report(report)
            return report, '已取消；没有写入任何图形。'

        progress.set('切换到目标层…', 92)
        status = setup_target_layer(g, params['target'], report)
        if status:
            report['status'] = 'aborted_' + status
            write_report(report)
            return report, ('切换到目标层 %s 失败（%s）。\n工作层现在是 %r，'
                            '一条图形都没有写。'
                            % (params['target'], status, report['work_layer_after']))

        progress.set('写入图形…', 95)
        execute_plan(g, plan, report, progress, report.get('report_path'))
        progress.set('完成', 100)
        return report, ''
    finally:
        progress.close()


def main(argv=None):
    global UI_ENABLED
    argv = list(sys.argv[1:] if argv is None else argv)
    try:
        options = parse_args(argv)
    except ValueError as exc:
        print('%s\n\n%s' % (exc, USAGE))
        return 2

    if options['help']:
        print(USAGE)
        return 0
    if options['selftest']:
        return selftest(options)

    auto = auto_mode(options)
    UI_ENABLED = not auto
    report = new_report('argv=%r auto=%s' % (argv, auto))
    report['mode'] = 'auto' if auto else 'gui'
    if options.get('report'):
        report['report_path'] = options['report']

    # 界面模式必须真的能弹窗：没有 tkinter 时"确认"这一步会静默通过，
    # 那就等于不做确认就写图了，所以宁可拒绝执行。
    if not auto and tk is None:
        report['status'] = 'no_gui'
        report['exception'] = '没有可用的 tkinter，无法弹窗确认'
        write_report(report)
        print('没有可用的 tkinter，无法弹窗确认参数和预览。\n'
              '请改用 --auto（或设 GENESIS_FILL_AUTO=1）明确表示无界面执行。')
        return 1

    try:
        g, api_name = open_genesis()
    except Exception as exc:
        report['status'] = 'no_genesis'
        report['exception'] = str(exc)
        write_report(report)
        popup(TITLE, '%s\n\n（报告已写到 %s）'
              % (exc, report.get('report_path')), True)
        return 1
    report['genesis_api'] = api_name

    try:
        report['job'] = options.get('job') or read_value(g, 'JOB')
        report['step'] = options.get('step') or read_value(g, 'STEP')
        if not report['job'] or not report['step']:
            report['status'] = 'aborted_context'
            report['exception'] = '无法读取当前 Job / Step'
            write_report(report)
            popup(TITLE, '无法读取当前 Job 或 Step。请在 Genesis 环境中运行本脚本。', True)
            return 1
        work_layer = read_value(g, 'get_work_layer')

        raw = options_to_raw(options)
        if not auto:
            asked = ask_params({'source': raw['source'] or work_layer,
                                'layout': raw['layout'], 'target': raw['target'],
                                'rect': raw['rect'] or '0.6x0.3',
                                'pitch': raw['pitch'] or '1.8',
                                'min_score': raw['min_score'] or '0.99',
                                'max_dev': raw['max_dev'] or '0.01'})
            if asked is None:
                report['status'] = 'aborted_params'
                write_report(report)
                return 0
            raw.update(asked)
        try:
            params = resolve_params(raw, work_layer)
        except ValueError as exc:
            report['status'] = 'aborted_params'
            report['exception'] = str(exc)
            write_report(report)
            popup(TITLE, '%s\n\n（报告已写到 %s）' % (exc, report.get('report_path')), True)
            return 1

        report, error = run_fill(g, report, params, auto)
        report['finished_at'] = time.strftime('%Y-%m-%dT%H:%M:%S')
        write_report(report)
        summary = summarise(report)
        if error:
            popup(TITLE + '：未写入', error + '\n\n' + summary
                  + '\n\n报告：' + str(report.get('report_path')), True)
            print(summary)
            return 1
        failures = report.get('failures') or []
        detail = ''
        if failures:
            rows = ['%s＃%d（STATUS=%s）'
                    % (f['verb'], f['copy'], f['status']) for f in failures[:MAX_FAIL_DETAIL]]
            detail = '\n\n失败明细（前 %d 条）：\n%s' % (len(rows), '\n'.join(rows))
        popup(TITLE + '：完成', summary + detail
              + '\n\n报告：' + str(report.get('report_path')),
              bool(failures))
        print(summary)
        return 0 if not failures else 1
    except SystemExit:
        raise
    except Exception:
        report['status'] = 'script_exception'
        report['exception'] = traceback.format_exc()
        report['finished_at'] = time.strftime('%Y-%m-%dT%H:%M:%S')
        write_report(report)
        popup(TITLE, '脚本异常：\n%s\n\n报告已写到 %s'
              % (report['exception'], report.get('report_path')), True)
        return 1


if __name__ == '__main__':
    sys.exit(main())
