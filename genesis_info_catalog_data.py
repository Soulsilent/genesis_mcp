# -*- coding: utf-8 -*-
"""Genesis INFO 内定变量目录（数据源）。

数据结构手工整理自《第四章 GENESIS2000 内定变量》（作者刘才林，完成于 2008 年 3 月，
共 28 页）第 3–28 页的实体/数据类别说明与"表 4-1"，并补充本机 Genesis 10.05 现场验证差异。

这份模块只放数据，不依赖网络或 Genesis；`genesis_info_catalog.py` 负责查询逻辑，
`genesis_info_catalog.json` 由本模块导出，供 MCP 工具读取。
"""

from __future__ import annotations

from typing import Any

SOURCE = {
    "title": "第四章 GENESIS2000 内定变量",
    "author": "刘才林",
    "year": "2008/3",
    "pages": 28,
    "note": "原书基于 Genesis 2000；Genesis 10.05 现场字段可能更多，本目录只作提示，不作白名单。",
}

# 原书中出现的拼写错误 -> 正确的数据类别名
ERRATA_ALIASES = {
    "CHICKS_LIST": "CHECKS_LIST",
    "LAYER_LIST": "LAYERS_LIST",
    "FROMS_LIST": "FORMS_LIST",
}

USAGE_NOTES = [
    "INFO 输出是 shell 变量赋值语句：set g<类别><参数> = '值' 或 ('值1' '值2')。",
    "变量命名规则：g + 数据类别（大写）+ 参数名（小写，允许下划线），例如 gROWlayer_type、gTOOLdrill_size。",
    "csh 数组下标从 1 开始，长度用 $#变量名；MCP 返回的 JSON 数组从 0 开始。",
    "-o action=n 用于 check，n 是 checklist 中的序号，可先用 -d CHECKS_LIST 取列表。",
    "-o break_sr / select / break_feat 影响 FEATURES 类查询的展开方式。",
    "大层 FEATURES 输出可达数百 KB，建议配合 -o select 或分层读取。",
    "未知的 -d/-p 值在 Genesis 10.05 上可能仍然有效；本目录命中不了时只告警、不阻断。",
]

# ---------------------------------------------------------------------------
# ENTITIES: 实体 -> 数据类别清单
# category = {"name", "params", "options", "description", "kind", "live"}
#   kind: "vars"（输出 set gVAR 变量，默认）或 "text"（自由文本/表格输出）
#   live: True 表示现场 10.05 实测可用但不在原书表 4-1 中
# ---------------------------------------------------------------------------
ENTITIES: list[dict[str, Any]] = [
    {
        "name": "root",
        "description": "根实体（数据库根，无需 -e 路径）",
        "path": "无（root 为最高目录）",
        "example": "-t root",
        "categories": [
            {"name": "EXISTS", "params": [], "options": ["JOBS_LIST"], "description": "根级存在性查询；带 JOBS_LIST 选项时给出料号清单"},
            {"name": "JOBS_LIST", "params": [], "options": [], "description": "料号清单（返回 gJOBS_LIST）", "live": True},
            {"name": "ATTR", "params": ["name", "val"], "options": [], "description": "根级属性"},
        ],
    },
    {
        "name": "job",
        "description": "料号 Job",
        "path": "$JOB",
        "example": "-t job -e <job>",
        "categories": [
            {"name": "STEPS_LIST", "params": [], "options": [], "description": "Step 列表（gSTEPS_LIST）"},
            {"name": "SYMBOLS_LIST", "params": [], "options": ["with_dep"], "description": "Symbol 列表；with_dep 控制是否含依赖项"},
            {"name": "WHEELS_LIST", "params": [], "options": [], "description": "Wheel 列表"},
            {"name": "MATRIX_LIST", "params": [], "options": [], "description": "Matrix 列表"},
            {"name": "STACKUPS_LIST", "params": [], "options": [], "description": "叠板列表"},
            {"name": "TEMPLATES_LIST", "params": [], "options": [], "description": "模板列表"},
            {"name": "ATTR", "params": ["name", "val"], "options": [], "description": "属性名与值（gATTRname / gATTRval）"},
            {"name": "FORMS_LIST", "params": [], "options": [], "description": "Form 列表"},
            {"name": "FLOWS_LIST", "params": [], "options": [], "description": "Flow 列表"},
            {"name": "CHANGES", "params": [], "options": [], "description": "已修改未保存的内容", "kind": "text"},
            {"name": "IS_CHANGED", "params": [], "options": [], "description": "是否有未保存修改（yes/no）"},
            {"name": "EXISTS", "params": [], "options": [], "description": "料号是否存在"},
        ],
    },
    {
        "name": "step",
        "description": "Step",
        "path": "$JOB/<step>",
        "example": "-t step -e <job>/<step>",
        "categories": [
            {"name": "DATUM", "params": ["x", "y"], "options": [], "description": "基准点坐标（gDATUMx / gDATUMy）"},
            {"name": "LIMITS", "params": ["xmin", "ymin", "xmax", "ymax"], "options": [], "description": "Step 内容坐标范围"},
            {"name": "NUM_SR", "params": [], "options": [], "description": "拼版（SR）种类数量"},
            {"name": "SR", "params": ["step", "xa", "ya", "dx", "dy", "nx", "ny", "angle", "mirror", "flip", "xmin", "ymin", "xmax", "ymax"], "options": [], "description": "拼版信息：源 Step、基准点、阵列间距/数量、角度、镜像、范围"},
            {"name": "SR_LIMITS", "params": ["xmin", "ymin", "xmax", "ymax"], "options": [], "description": "拼版整体坐标范围"},
            {"name": "NUM_REPEATS", "params": [], "options": [], "description": "拼版内的重复数量"},
            {"name": "REPEAT", "params": ["step", "xa", "ya", "angle", "mirror", "flip", "xmin", "ymin", "xmax", "ymax"], "options": [], "description": "每个 PCS 的排版信息"},
            {"name": "PROF_LIMITS", "params": ["xmin", "ymin", "xmax", "ymax"], "options": [], "description": "Profile 坐标范围"},
            {"name": "PROF", "params": [], "options": [], "description": "Profile 逐点数据", "kind": "text"},
            {"name": "ACTIVE_AREA", "params": ["xmin", "ymin", "xmax", "ymax"], "options": [], "description": "有效图形区域"},
            {"name": "PROF_LENGTH", "params": [], "options": [], "description": "Profile 总长度"},
            {"name": "LAYERS_LIST", "params": [], "options": [], "description": "层列表（gLAYERS_LIST）"},
            {"name": "CHECKS_LIST", "params": [], "options": [], "description": "分析（Check）列表（gCHECKS_LIST）"},
            {"name": "NETS_LIST", "params": [], "options": [], "description": "网络列表"},
            {"name": "ATTR", "params": ["name", "val"], "options": [], "description": "Step 属性"},
            {"name": "ETSETS_LIST", "params": [], "options": [], "description": "测试点（etset）列表"},
            {"name": "IS_CHANGED", "params": [], "options": [], "description": "是否有未保存修改"},
        ],
    },
    {
        "name": "symbol",
        "description": "Symbol 符号",
        "path": "$JOB/<symbol>",
        "example": "-t symbol -e <job>/<symbol>",
        "categories": [
            {"name": "LIMITS", "params": ["xmin", "ymin", "xmax", "ymax"], "options": [], "description": "Symbol 坐标范围"},
            {"name": "FILL", "params": ["dx", "dy"], "options": [], "description": "填充间距（gFILLdx / gFILLdy）"},
            {"name": "SYMS_HIST", "params": ["symbol", "line", "pad", "arc"], "options": [], "description": "各 Symbol 的线/焊盘/圆弧统计"},
            {"name": "FEAT_HIST", "params": ["line", "pad", "surf", "arc", "text", "total"], "options": ["select"], "description": "部件数量统计"},
            {"name": "ATTR", "params": ["name", "val"], "options": [], "description": "Symbol 属性"},
            {"name": "FEATURES", "params": [], "options": ["break_sr", "select", "break_feat"], "description": "部件原始 FEATURES 明细", "kind": "text"},
        ],
    },
    {
        "name": "eda",
        "description": "设计信息 EDA（元件）",
        "path": "$JOB/<step>",
        "example": "-t eda -e <job>/<step>",
        "categories": [
            {"name": "NCOMPS", "params": [], "options": ["top", "bottom"], "description": "元件数量；top/bottom 指定板面"},
            {"name": "TH", "params": [], "options": ["select", "top", "bottom"], "description": "元件厚度限制"},
            {"name": "COMP", "params": ["part", "refdes", "package", "centroidx", "centroidy", "npins", "pin0x", "pin0y", "side", "rotation", "mirror", "color", "serial", "limitminx", "limitmaxx", "limitminy", "limitmaxy"], "options": ["select", "top", "bottom"], "description": "元件详细信息（分组输出）"},
            {"name": "PART", "params": [], "options": [], "description": "元件料号"},
            {"name": "REFDES", "params": [], "options": [], "description": "元件位号"},
            {"name": "PACKAGE", "params": [], "options": [], "description": "封装"},
            {"name": "X", "params": [], "options": [], "description": "X 坐标"},
            {"name": "Y", "params": [], "options": [], "description": "Y 坐标"},
            {"name": "NPINS", "params": [], "options": [], "description": "引脚数"},
            {"name": "SIDE", "params": [], "options": [], "description": "所在板面"},
            {"name": "ROTATION", "params": [], "options": [], "description": "旋转角度"},
            {"name": "MIRROR", "params": [], "options": [], "description": "是否镜像"},
            {"name": "COLOR", "params": [], "options": [], "description": "颜色"},
            {"name": "SERIAL", "params": [], "options": [], "description": "序号"},
            {"name": "PIN0X", "params": [], "options": [], "description": "1 号引脚 X"},
            {"name": "PIN0Y", "params": [], "options": [], "description": "1 号引脚 Y"},
            {"name": "LIMITMINX", "params": [], "options": [], "description": "元件 X 最小限制"},
            {"name": "LIMITMAXX", "params": [], "options": [], "description": "元件 X 最大限制"},
            {"name": "LIMITMINY", "params": [], "options": [], "description": "元件 Y 最小限制"},
            {"name": "LIMITMAXY", "params": [], "options": [], "description": "元件 Y 最大限制"},
        ],
    },
    {
        "name": "comp",
        "description": "元件层 Comp",
        "path": "$JOB/<step>/<layer>/<num>",
        "example": "-t comp -e <job>/<step>/<layer>/<num>",
        "categories": [
            {"name": "PIN", "params": ["num", "x", "y"], "options": [], "description": "引脚编号与坐标"},
            {"name": "ATTRIBUTE", "params": ["name", "val"], "options": [], "description": "元件属性"},
            {"name": "PROPERTIES", "params": ["name", "val"], "options": [], "description": "元件属性（Properties）"},
        ],
    },
    {
        "name": "layer",
        "description": "层 Layer",
        "path": "$JOB/<step>/<layer>",
        "example": "-t layer -e <job>/<step>/<layer>",
        "categories": [
            {"name": "CONTEXT", "params": [], "options": [], "description": "层上下文：board / misc"},
            {"name": "TYPE", "params": [], "options": [], "description": "层类型：signal / power_ground / drill / solder_mask / silk_screen 等"},
            {"name": "POLARITY", "params": [], "options": [], "description": "层极性：positive / negative"},
            {"name": "SIDE", "params": [], "options": [], "description": "所在板面：top / bottom / inner / none"},
            {"name": "DRL_START", "params": [], "options": [], "description": "钻孔起始层"},
            {"name": "DRL_END", "params": [], "options": [], "description": "钻孔结束层"},
            {"name": "FOIL_SIDE", "params": [], "options": [], "description": "按芯板计算所在面（不含 comp / sold）"},
            {"name": "SHEET_SIDE", "params": [], "options": [], "description": "含 comp / sold 后的所在面"},
            {"name": "ROW", "params": [], "options": [], "description": "层在 Matrix 中的行号"},
            {"name": "LIMITS", "params": ["xmin", "ymin", "xmax", "ymax"], "options": [], "description": "层内容坐标范围"},
            {"name": "SLOT_HIST", "params": [], "options": [], "description": "槽孔统计"},
            {"name": "SYMS_HIST", "params": ["symbol", "line", "pad", "arc"], "options": ["break_sr"], "description": "层内各 Symbol 的部件数量"},
            {"name": "FEAT_HIST", "params": ["line", "pad", "arc", "text", "surf", "total"], "options": ["select", "break_sr"], "description": "层内部件数量统计"},
            {"name": "NUM_TOOL", "params": [], "options": [], "description": "刀具数量"},
            {"name": "TOOL", "params": ["num", "count", "shape", "type", "type2", "min_tol", "max_tol", "finish_size", "drill_size", "bit", "slot_len"], "options": [], "description": "钻孔/刀具信息：编号、数量、形状、镀通属性、公差、成品/钻孔尺寸、钻嘴、槽长"},
            {"name": "TOOL_SLOTS", "params": [], "options": [], "description": "钻孔管理器中的槽孔设计信息"},
            {"name": "TOOL_THICK", "params": [], "options": [], "description": "钻孔管理器中的板厚信息"},
            {"name": "TOOL_USER", "params": [], "options": [], "description": "钻孔管理器的用户参数"},
            {"name": "ATTR", "params": ["name", "val"], "options": [], "description": "层属性（.comment、.copper_thickness、.layer_class 等）"},
            {"name": "FEATURES", "params": [], "options": ["break_sr", "break_feat", "select"], "description": "层内所有部件原始记录", "kind": "text"},
            {"name": "NCSETS_LIST", "params": [], "options": [], "description": "钻孔输出（ncset）列表"},
            {"name": "AOISETS_LIST", "params": [], "options": [], "description": "AOI（aoiset）列表"},
            {"name": "NCRSETS_LIST", "params": [], "options": [], "description": "铣输出（ncrset）列表"},
            {"name": "IS_CHANGED", "params": [], "options": [], "description": "层是否有未保存修改"},
            {"name": "LPD", "params": ["was_input", "is_defined", "polarity", "speed", "xstretch", "ystretch", "xshift", "yshift", "xmirror", "ymirror", "copper_area", "xcenter", "ycenter", "xcenter_inch", "ycenter_inch", "plot_kind1", "plot_kind2", "minvec", "advec", "minflash", "adflash", "conductors1", "conductors2", "conductors3", "conductors4", "conductors5", "media", "resolution", "smoothing", "swap_axes", "def_ext_lpd", "res_value", "res_units", "enl_pol", "enl_other", "enl_panel", "overlap", "enl_img_sym", "enl_0_vecs", "enl_sym", "enl_sym_by", "sym_name1", "enl_by1", "sym_name2", "enl_by2", "sym_name3", "enl_by3", "sym_name4", "enl_by4", "sym_name5", "enl_by5", "sym_name6", "enl_by6", "sym_name7", "enl_by7", "sym_name8", "enl_by8", "sym_name9", "enl_by9", "sym_name10", "enl_by10", "enl_ctr_by", "device_type", "quality"], "options": [], "description": "输出 Gerber（LPD）参数"},
            {"name": "LPM", "params": [], "options": [], "description": "输出光绘（LPM）参数，参数与 LPD 相同"},
        ],
    },
    {
        "name": "stackup",
        "description": "叠板 Stackup",
        "path": "$JOB/<stackup>",
        "example": "-t stackup -e <job>/<stackup>",
        "categories": [
            {"name": "WIDTH", "params": [], "options": [], "description": "叠板宽度"},
            {"name": "HEIGHT", "params": [], "options": [], "description": "叠板高度"},
            {"name": "TARGET_THICK", "params": [], "options": [], "description": "目标总厚"},
            {"name": "TARGET_POS_TOL", "params": [], "options": [], "description": "厚度正公差"},
            {"name": "TARGET_NEG_TOL", "params": [], "options": [], "description": "厚度负公差"},
            {"name": "VENDOR", "params": [], "options": [], "description": "供应商"},
            {"name": "COST", "params": [], "options": [], "description": "成本"},
            {"name": "THICK", "params": [], "options": [], "description": "总厚度"},
            {"name": "LAM_THICK", "params": [], "options": [], "description": "压合厚度"},
            {"name": "MASK_LAM_THICK", "params": [], "options": [], "description": "阻焊压合厚度"},
            {"name": "PLATED_THICK", "params": [], "options": [], "description": "镀层厚度"},
            {"name": "MASKPLATE_THICK", "params": [], "options": [], "description": "阻焊镀层厚度"},
            {"name": "IS_MIRROR", "params": [], "options": [], "description": "是否镜像"},
            {"name": "CONSTRUCT", "params": [], "options": [], "description": "叠板构造"},
            {"name": "PLATE_THICK", "params": [], "options": [], "description": "板厚"},
            {"name": "MASK_THICK", "params": [], "options": [], "description": "阻焊厚度"},
            {"name": "THICK_TYPE", "params": [], "options": [], "description": "厚度类型"},
            {"name": "PILE", "params": ["cost", "material", "weave", "thick", "pos_tol", "neg_tol", "name", "cat_num", "vendor", "upsidedown"], "options": [], "description": "叠板料层明细"},
            {"name": "PRESSED", "params": ["material", "thick", "known", "side"], "options": [], "description": "压合层信息"},
            {"name": "LAYER", "params": ["serial", "name", "oz"], "options": [], "description": "叠板中的层：序号、名称、铜厚（oz）"},
            {"name": "VALID", "params": [], "options": [], "description": "叠板是否有效"},
            {"name": "IMP", "params": ["model", "ref1", "ref2", "lyr", "dual_lyr", "imp", "imp_pos_tol", "imp_neg_tol", "target", "target_tol", "orig_width", "curr_width", "orig_space", "curr_space", "width_plus", "width_minus"], "options": [], "description": "阻抗模型参数"},
            {"name": "ALLOW_CHANGE", "params": [], "options": [], "description": "是否允许更改"},
            {"name": "WIDTH_VAR", "params": [], "options": [], "description": "线宽变化量"},
            {"name": "ETCH_FACTOR", "params": [], "options": [], "description": "蚀刻因子"},
            {"name": "MASK_ER", "params": [], "options": [], "description": "阻焊介电常数"},
            {"name": "FREQ", "params": [], "options": [], "description": "频率"},
            {"name": "RESIN_ER", "params": [], "options": [], "description": "树脂介电常数"},
            {"name": "COPPER_LOSS", "params": [], "options": [], "description": "铜损"},
            {"name": "VIA_PLATE_THICK", "params": [], "options": [], "description": "过孔镀层厚度"},
            {"name": "SEQ_LAM", "params": ["layer", "num"], "options": [], "description": "顺序压合"},
        ],
    },
    {
        "name": "wheel",
        "description": "Wheel 文件",
        "path": "$JOB/<wheel>",
        "example": "-t wheel -e <job>/<wheel>",
        "categories": [
            {"name": "DCODE", "params": ["symbol", "angle", "mirror"], "options": [], "description": "各 D 码参数"},
        ],
    },
    {
        "name": "matrix",
        "description": "Matrix 矩阵",
        "path": "$JOB/matrix",
        "example": "-t matrix -e <job>/matrix",
        "categories": [
            {"name": "NUM_ROWS", "params": [], "options": [], "description": "行数"},
            {"name": "NUM_COLS", "params": [], "options": [], "description": "列数（Step 组数量）"},
            {"name": "NUM_LAYERS", "params": [], "options": [], "description": "非空层数"},
            {"name": "NUM_STEPS", "params": [], "options": [], "description": "非空 Step 数"},
            {"name": "ROW", "params": ["row", "type", "name", "context", "layer_type", "polarity", "side", "drl_start", "drl_end", "foil_side", "sheet_side"], "options": [], "description": "层详细信息（逐行）"},
            {"name": "COL", "params": ["col", "type", "step_name"], "options": [], "description": "组详细信息（逐列）"},
            {"name": "ATTR", "params": ["name", "val"], "options": [], "description": "Matrix 属性"},
        ],
    },
    {
        "name": "check",
        "description": "分析报告 Check",
        "path": "$JOB/<step>/<check>",
        "example": "-t check -e <job>/<step>/<check> -o action=<n>",
        "categories": [
            {"name": "CHK_ATTR", "params": ["name", "val", "exists"], "options": ["action"], "description": "Check 属性列表（name/val/exists 三列）", "kind": "text"},
            {"name": "LAST_TIME", "params": [], "options": ["action"], "description": "最后运行时间"},
            {"name": "DURATION", "params": [], "options": ["action"], "description": "运行耗时（gDURATION）"},
            {"name": "NUM_ACT", "params": [], "options": ["action"], "description": "分析项目总数"},
            {"name": "TITLE", "params": [], "options": ["action"], "description": "Check 标题"},
            {"name": "STATUS", "params": [], "options": ["action"], "description": "是否已运行"},
            {"name": "ERF", "params": [], "options": ["action"], "description": "ERF 参数内容", "kind": "text"},
            {"name": "MEAS", "params": [], "options": ["action", "category", "severity", "index"], "description": "详细测量/问题报告", "kind": "text"},
            {"name": "REPORT", "params": [], "options": ["action", "category"], "description": "按类别与范围分类统计的报告", "kind": "text"},
            {"name": "MEAS_DISP_ID", "params": [], "options": ["action", "category", "layer"], "description": "报告问题点对应的层", "kind": "text"},
            {"name": "FORCE_LIB", "params": [], "options": [], "description": "用户属性/强制库信息", "kind": "text"},
        ],
    },
    {
        "name": "attributes",
        "description": "属性 Attributes",
        "path": "$JOB",
        "example": "-t attributes -e <job>",
        "categories": [
            {"name": "NUM_ATR", "params": [], "options": ["deleted"], "description": "属性总数"},
            {"name": "ATR", "params": ["name", "changed", "context", "type", "entity", "def", "min_txt_len", "max_txt_len", "options", "options_del", "min_int_val", "max_int_val", "min_flt_val", "max_flt_val"], "options": ["deleted"], "description": "属性定义明细"},
        ],
    },
    {
        "name": "panel_classes",
        "description": "拼版精灵 Panel Class",
        "path": "$JOB",
        "example": "-t panel_classes -e <job>",
        "categories": [
            {"name": "NUM_CLS", "params": [], "options": [], "description": "面板类别数量"},
            {"name": "CLS", "params": ["name", "width", "height", "t_active", "b_active", "l_active", "r_active", "sr_margin", "sr_orient"], "options": [], "description": "面板类别尺寸、四边有效范围、拼版间距与方向"},
        ],
    },
    {
        "name": "netlist",
        "description": "网络对比 Netlist",
        "path": "$JOB/<step>/<netlist>",
        "example": "-t netlist -e <job>/<step>/<netlist>",
        "categories": [
            {"name": "NUM_NETS", "params": [], "options": [], "description": "网络数量"},
            {"name": "END_PT_TOP", "params": [], "options": [], "description": "Top 端点"},
            {"name": "END_PT_BOT", "params": [], "options": [], "description": "Bottom 端点"},
            {"name": "END_PT_TH", "params": [], "options": [], "description": "通孔端点"},
            {"name": "NET_PT_TOP", "params": [], "options": [], "description": "Top 网络点"},
            {"name": "NET_PT_BOT", "params": [], "options": [], "description": "Bottom 网络点"},
            {"name": "NET_PT_TH", "params": [], "options": [], "description": "通孔网络点"},
            {"name": "MACHINE", "params": [], "options": [], "description": "测试机台"},
            {"name": "NUM_SPLITS", "params": [], "options": [], "description": "分割数"},
            {"name": "NUM_STAGES", "params": [], "options": [], "description": "阶段数"},
        ],
    },
    {
        "name": "ncset",
        "description": "钻孔输出 NC Set",
        "path": "$JOB/<step>/<layer>/<ncset>",
        "example": "-t ncset -e <job>/<step>/<layer>/<ncset>",
        "categories": [
            {"name": "REG", "params": ["xoff", "yoff", "mirror", "angle", "xscale", "yscale", "scale_x_orig", "scale_y_orig", "xorigin", "yorigin", "version"], "options": [], "description": "涨缩/偏移/镜像设置"},
            {"name": "FORMAT", "params": ["name", "zeroes", "units", "tool_unit", "nf1", "nf2", "decimal", "incr", "rep"], "options": [], "description": "输出格式：Excellon 版本、补零、单位、整数/小数位等"},
            {"name": "MACHINE", "params": [], "options": [], "description": "机台信息"},
        ],
    },
    {
        "name": "ncrset",
        "description": "铣输出 NCR Set",
        "path": "$JOB/<step>/<layer>/<ncrset>",
        "example": "-t ncrset -e <job>/<step>/<layer>/<ncrset>",
        "categories": [
            {"name": "MACHINE", "params": [], "options": [], "description": "铣机台信息"},
            {"name": "REG", "params": ["xoff", "yoff", "mirror", "angle", "xscale", "yscale", "scale_x_orig", "scale_y_orig", "xorigin", "yorigin", "version"], "options": [], "description": "涨缩/偏移设置"},
            {"name": "FORMAT", "params": ["name", "zeroes", "units", "tool_unit", "nf1", "nf2", "decimal"], "options": [], "description": "铣输出格式"},
        ],
    },
    {
        "name": "etset",
        "description": "测试点 ET Set",
        "path": "$JOB/<step>/<etset>",
        "example": "-t etset -e <job>/<step>/<etset>",
        "categories": [
            {"name": "SPLITS_LIST", "params": [], "options": [], "description": "分割列表"},
            {"name": "ADAPTER_NAME", "params": ["split"], "options": [], "description": "测试架名称"},
            {"name": "ADAPTER_LIM", "params": ["xmin", "ymin", "xmax", "ymax"], "options": ["split", "side"], "description": "测试架范围"},
            {"name": "GRID_LIM", "params": ["xmin", "ymin", "xmax", "ymax"], "options": ["split", "side"], "description": "网格范围"},
            {"name": "TESTER_TYPE", "params": ["split"], "options": [], "description": "测试机类型"},
        ],
    },
    {
        "name": "notes",
        "description": "注记 Notes",
        "path": "$JOB/<step>/<layer>/notes",
        "example": "-t notes -e <job>/<step>/<layer>/notes",
        "categories": [
            {"name": "NOTE", "params": ["date", "time", "user", "x", "y", "text"], "options": [], "description": "注记：日期、时间、用户、坐标、文字"},
        ],
    },
    {
        "name": "camtek-aoiset",
        "description": "Camtek AOI 设置",
        "path": "$JOB/<step>/<layer>/<aoiset>",
        "example": "-t camtek-aoiset -e <job>/<step>/<layer>/<aoiset>",
        "categories": [
            {"name": "NUM_X_FRAMES", "params": [], "options": [], "description": "X 方向 Frame 数"},
            {"name": "NUM_Y_FRAMES", "params": [], "options": [], "description": "Y 方向 Frame 数"},
            {"name": "SCAN_AREA", "params": ["xmin", "ymin", "xmax", "ymax"], "options": [], "description": "扫描区域"},
            {"name": "ANGLE", "params": [], "options": [], "description": "角度"},
            {"name": "MIRROR", "params": [], "options": [], "description": "是否镜像"},
        ],
    },
    {
        "name": "mania_aoiset",
        "description": "Mania AOI 设置",
        "path": "$JOB/<step>/<layer>/<aoiset>",
        "example": "-t mania_aoiset -e <job>/<step>/<layer>/<aoiset>",
        "categories": [
            {"name": "X_OFFSET", "params": [], "options": [], "description": "X 偏移"},
            {"name": "Y_OFFSET", "params": [], "options": [], "description": "Y 偏移"},
            {"name": "RESOLUTION", "params": [], "options": [], "description": "分辨率"},
        ],
    },
]


def iter_categories():
    for entity in ENTITIES:
        for category in entity["categories"]:
            yield entity, category
